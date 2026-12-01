"""工作台 HTTP 服务。页面、会话、文件和执行进展都从这里出去。"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import agent, bridge, config, db, sandbox

log = logging.getLogger("workbench")
STATIC = Path(__file__).resolve().parent / "static"
EXAMPLES = config.ROOT / "demo" / "materials"
PROMPTS = config.ROOT / "demo" / "prompts.json"


def title_from(text: str) -> str:
    line = ""
    for item in text.splitlines():
        if item.strip():
            line = item.strip()
            break
    return (line or "未命名工作")[:24]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    db.init()
    yield
    agent.force_reset()


app = FastAPI(title="云端 Agent 助手工作台", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


class CreateSession(BaseModel):
    title: str = ""


class UserMessage(BaseModel):
    content: str


def require_session(session_id: str) -> dict:
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(404, "会话不存在")
    return session


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    cli = agent.cli_info()
    return {
        "ok": bool(cli["available"]),
        "cli": cli["name"],
        "cli_available": bool(cli["available"]),
        "cli_version": cli["version"],
        "credentials_configured": config.credentials_ready(),
        "model": config.model_name(),
        "api_style": config.api_style(),
        "timeout_seconds": config.timeout_seconds(),
        "running_session_id": agent.current_session(),
    }


@app.get("/api/examples")
def examples():
    if not PROMPTS.is_file():
        return {"tasks": []}
    return json.loads(PROMPTS.read_text(encoding="utf-8"))


@app.get("/api/sessions")
def sessions():
    return {"sessions": db.list_sessions(), "running_session_id": agent.current_session()}


@app.post("/api/sessions")
def create_session(body: CreateSession | None = None):
    title = (body.title if body else "").strip()[:24]
    return db.public_session(db.create_session(title))


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: str):
    session = require_session(session_id)
    return {"session": db.public_session(session), "messages": db.list_messages(session_id)}


@app.delete("/api/sessions/{session_id}")
async def remove_session(session_id: str):
    session = require_session(session_id)
    if agent.current_session() == session_id:
        agent.request_cancel(session_id)
        for _ in range(20):
            if agent.current_session() != session_id:
                break
            await asyncio.sleep(0.1)
    workspace = Path(session["workspace"])
    run_logs = [agent.run_log_path(run_id) for run_id in db.list_run_ids(session_id)]
    db.delete_session(session_id)
    for path in run_logs:
        path.unlink(missing_ok=True)
    if workspace.exists():
        shutil.rmtree(workspace, ignore_errors=True)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/messages")
async def send_message(session_id: str, body: UserMessage):
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "消息是空的")
    if len(content) > 100_000:
        raise HTTPException(400, "消息超过 100 KB")
    cli = agent.cli_info()
    if not cli["available"]:
        raise HTTPException(400, "找不到 Agent CLI")
    if not config.credentials_ready():
        raise HTTPException(400, "还没有配置模型凭据")
    session = require_session(session_id)
    if not agent.try_acquire(session_id, "pending"):
        raise HTTPException(409, "已有任务正在执行，请等待结束或取消后再发送。")
    try:
        run_id = db.create_run(session_id)
        db.add_message(session_id, "user", content)
        db.update_session(
            session_id,
            status="running",
            title=session["title"] or title_from(content),
            current_run_id=run_id,
            last_error=None,
        )
    except Exception:
        agent.release()
        raise
    agent.start(session_id, run_id, content)
    return {"run_id": run_id, "session_id": session_id}


@app.get("/api/sessions/{session_id}/runs/{run_id}/events")
async def run_events(session_id: str, run_id: str):
    require_session(session_id)
    run = db.get_run(run_id)
    if not run or run["session_id"] != session_id:
        raise HTTPException(404, "这次执行不存在")

    async def generate():
        cursor = 0
        deadline = time.monotonic() + config.timeout_seconds() + 30
        yield sse("reset", {})
        while time.monotonic() < deadline:
            events = agent.read_events(run_id)
            while cursor < len(events):
                item = events[cursor]
                cursor += 1
                yield sse(item.get("event") or "status", item.get("data") or {})
                if item.get("event") in {"done", "error"}:
                    return
            current = db.get_run(run_id)
            if current and current["status"] in {"completed", "failed", "cancelled"}:
                if current["status"] == "failed":
                    yield sse("error", {"message": current.get("error") or "执行失败"})
                else:
                    yield sse(
                        "done",
                        {"text": "", "cancelled": current["status"] == "cancelled"},
                    )
                return
            await asyncio.sleep(0.12)
        yield sse("error", {"message": "等待执行结果超时"})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/sessions/{session_id}/cancel")
def cancel(session_id: str):
    require_session(session_id)
    stopped = agent.request_cancel(session_id)
    if not stopped and agent.current_session() != session_id:
        raise HTTPException(409, "这个会话现在没有在执行")
    return {"ok": True}


@app.get("/api/sessions/{session_id}/files")
def files(session_id: str):
    session = require_session(session_id)
    materials = db.upload_paths(session_id)
    return {"files": sandbox.list_files(Path(session["workspace"]), materials)}


@app.post("/api/sessions/{session_id}/files")
async def upload_file(session_id: str, file: UploadFile = File(...)):
    session = require_session(session_id)
    try:
        name = sandbox.safe_filename(file.filename or "")
    except sandbox.PathRejected as exc:
        raise HTTPException(400, str(exc)) from exc
    data = await file.read()
    if not data:
        raise HTTPException(400, "文件是空的")
    if len(data) > sandbox.MAX_UPLOAD_BYTES:
        raise HTTPException(400, "文件超过 20 MB")
    try:
        target = sandbox.resolve(Path(session["workspace"]), name)
    except sandbox.PathRejected as exc:
        raise HTTPException(400, str(exc)) from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    db.add_upload(session_id, name)
    db.update_session(session_id)
    return {"path": name, "size": len(data), "kind": "material"}


@app.post("/api/sessions/{session_id}/examples")
def load_examples(session_id: str):
    session = require_session(session_id)
    if not EXAMPLES.is_dir():
        raise HTTPException(404, "示例材料不存在")
    copied = []
    for source in sorted(EXAMPLES.iterdir()):
        if not source.is_file() or source.name.startswith("."):
            continue
        target = sandbox.resolve(Path(session["workspace"]), source.name)
        target.write_bytes(source.read_bytes())
        db.add_upload(session_id, source.name)
        copied.append(source.name)
    db.update_session(session_id)
    return {"files": copied}


@app.get("/api/sessions/{session_id}/files/content")
def file_content(session_id: str, path: str, download: int = 0):
    session = require_session(session_id)
    try:
        target = sandbox.resolve(Path(session["workspace"]), path)
    except sandbox.PathRejected as exc:
        raise HTTPException(400, str(exc)) from exc
    if not target.is_file() or target.is_symlink():
        raise HTTPException(404, "文件不存在")
    if download:
        return FileResponse(target, filename=target.name)
    data = target.read_bytes()
    if not sandbox.is_text(target, data):
        return {"path": path, "binary": True, "size": len(data)}
    text = data.decode("utf-8", errors="replace")
    truncated = len(text) > sandbox.MAX_PREVIEW_CHARS
    if truncated:
        text = text[: sandbox.MAX_PREVIEW_CHARS]
    return {
        "path": path,
        "binary": False,
        "content": text,
        "truncated": truncated,
        "size": len(data),
    }


@app.get("/api/sessions/{session_id}/archive")
def archive(session_id: str):
    session = require_session(session_id)
    root = Path(session["workspace"]).resolve()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive_file:
        if root.exists():
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = [name for name in dirnames if not name.startswith(".")]
                for name in filenames:
                    if name.startswith("."):
                        continue
                    full = Path(dirpath) / name
                    if full.is_symlink() or not full.is_file():
                        continue
                    archive_file.write(full, full.relative_to(root).as_posix())
    payload = buffer.getvalue()
    filename = f"workspace-{session_id[:8]}.zip"
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _authorized(request: Request) -> bool:
    supplied = request.headers.get("x-api-key", "")
    header = request.headers.get("authorization", "")
    expected = bridge.internal_key()
    return supplied == expected or header == f"Bearer {expected}"


@app.post("/v1/messages/count_tokens")
async def count_tokens(request: Request):
    if config.api_style() != "openai":
        raise HTTPException(404)
    if not _authorized(request):
        raise HTTPException(401, "unauthorized")
    return {"input_tokens": 1}


@app.post("/v1/messages")
async def anthropic_messages(request: Request):
    if config.api_style() != "openai":
        raise HTTPException(404)
    if not _authorized(request):
        raise HTTPException(401, "unauthorized")
    try:
        body = await request.json()
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "请求不是 JSON") from exc
    payload = bridge.anthropic_to_openai(body)
    if config.model_name():
        payload["model"] = config.model_name()
    url = config.openai_chat_url(config.openai_base_url())
    headers = {
        "Authorization": f"Bearer {config.openai_key()}",
        "Content-Type": "application/json",
    }
    timeout = httpx.Timeout(config.timeout_seconds(), connect=30.0)
    client = httpx.AsyncClient(timeout=timeout)
    try:
        if not body.get("stream"):
            upstream = await client.post(url, headers=headers, json=payload)
            raw = upstream.content
            if upstream.status_code >= 400:
                await client.aclose()
                return JSONResponse(
                    status_code=upstream.status_code,
                    content={
                        "type": "error",
                        "error": {
                            "type": "api_error",
                            "message": config.redact(raw.decode("utf-8", errors="replace"))[:2000],
                        },
                    },
                )
            data = upstream.json()
            message = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
            await client.aclose()
            return bridge.openai_message_to_anthropic(message, payload["model"], data.get("usage"))

        sent = client.build_request("POST", url, headers=headers, json=payload)
        upstream = await client.send(sent, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        log.warning("upstream connection failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=502,
            content={
                "type": "error",
                "error": {"type": "api_error", "message": "连接模型服务失败"},
            },
        )

    if upstream.status_code >= 400:
        raw = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        return JSONResponse(
            status_code=upstream.status_code,
            content={
                "type": "error",
                "error": {
                    "type": "api_error",
                    "message": config.redact(raw.decode("utf-8", errors="replace"))[:2000],
                },
            },
        )

    async def generate():
        converter = bridge.AnthropicStream(payload.get("model") or "")
        try:
            async for line in upstream.aiter_lines():
                for piece in bridge.feed_openai_line(converter, line):
                    yield piece
            for piece in converter.finish():
                yield piece
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(generate(), media_type="text/event-stream")
