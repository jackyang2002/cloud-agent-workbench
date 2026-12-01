"""调度 Claude Code。浏览器只看到我们整理过的进展，不接触模型密钥。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

from app import bridge, config, db

log = logging.getLogger("workbench.agent")

SYSTEM_PROMPT = (
    "你是云端工作台里的执行助手。当前工作目录就是这次会话的工作区。"
    "请直接在该目录中创建和修改文件来交付结果，并在回复里说明产生了哪些文件。"
    "不要访问工作区以外的路径，不要读取环境变量或密钥。"
    "用中文回复。"
)

PROMPT_FILE = "_prompt.md"
PROMPT_LIMIT = 32_000

_lock = threading.Lock()
_busy: dict | None = None
_procs: dict[str, asyncio.subprocess.Process] = {}
_cancelled: set[str] = set()
_cli_version: str | None = None
_log_lock = threading.Lock()


class ParseState:
    def __init__(self) -> None:
        self.session_id: str | None = None
        self.parts: list[str] = []
        self.saw_delta = False
        self.final_text: str | None = None
        self.error: str | None = None
        self.announced = False
        self.tools: set[str] = set()


def cli_info() -> dict:
    global _cli_version
    if config.agent_mode() == "fake":
        path = config.ROOT / "scripts" / "fake_agent.py"
        return {"name": "fake", "available": path.is_file(), "version": "fake"}
    binary = shutil.which(os.environ.get("AGENT_BIN", "claude"))
    available = binary is not None
    if _cli_version is None and binary:
        try:
            completed = subprocess.run(
                [binary, "--version"],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            line = (completed.stdout or completed.stderr or "").strip().splitlines()
            _cli_version = (line[0] if line else "")[:160]
        except (OSError, subprocess.TimeoutExpired) as exc:
            _cli_version = str(exc)[:160]
    return {"name": "claude", "available": available, "version": _cli_version or ""}


def is_busy() -> bool:
    with _lock:
        return _busy is not None


def current_session() -> str | None:
    with _lock:
        return None if _busy is None else _busy.get("session_id")


def try_acquire(session_id: str, run_id: str) -> bool:
    global _busy
    with _lock:
        if _busy is not None:
            return False
        _busy = {"session_id": session_id, "run_id": run_id}
        _cancelled.discard(session_id)
        return True


def release() -> None:
    global _busy
    with _lock:
        _busy = None


def force_reset() -> None:
    with _lock:
        procs = list(_procs.items())
    for _session_id, proc in procs:
        _kill(proc)
    release()
    with _lock:
        _cancelled.clear()


def run_log_path(run_id: str) -> Path:
    return config.data_dir() / "runs" / f"{run_id}.jsonl"


def append_event(run_id: str, event: str, data: dict) -> None:
    path = run_log_path(run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"event": event, "data": data}, ensure_ascii=False) + "\n"
    with _log_lock:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()


def read_events(run_id: str) -> list[dict]:
    path = run_log_path(run_id)
    if not path.exists():
        return []
    with _log_lock:
        text = path.read_text(encoding="utf-8")
    events = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def brief_input(value) -> str:
    if isinstance(value, dict):
        for key in ("command", "file_path", "path", "pattern", "query", "description"):
            if value.get(key):
                return f"{key}: {str(value[key])[:160]}"
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    return text[:180]


def parse_line(state: ParseState, line: str) -> list[dict]:
    raw = line.strip()
    if not raw:
        return []
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(obj, dict):
        return []

    kind = obj.get("type")
    if kind == "system" and obj.get("subtype") == "init":
        state.session_id = obj.get("session_id") or state.session_id
        if state.announced:
            return []
        state.announced = True
        return [{"event": "status", "data": {"state": "started", "session_id": state.session_id}}]

    if kind == "stream_event":
        inner = obj.get("event") or {}
        delta = inner.get("delta") or {}
        if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
            text = delta.get("text") or ""
            if text:
                state.parts.append(text)
                state.saw_delta = True
                return [{"event": "delta", "data": {"text": text}}]
        return []

    if kind == "content_block_delta":
        delta = obj.get("delta") or {}
        if delta.get("type") == "text_delta" and delta.get("text"):
            state.parts.append(delta["text"])
            state.saw_delta = True
            return [{"event": "delta", "data": {"text": delta["text"]}}]
        return []

    if kind == "assistant":
        content = (obj.get("message") or {}).get("content") or []
        events = []
        texts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                marker = block.get("id") or brief_input(block.get("input"))
                if marker not in state.tools:
                    state.tools.add(marker)
                    events.append(
                        {
                            "event": "tool",
                            "data": {
                                "name": block.get("name") or "tool",
                                "input": brief_input(block.get("input")),
                            },
                        }
                    )
            elif block.get("type") == "text" and block.get("text"):
                texts.append(block["text"])
        if texts and not state.saw_delta:
            state.parts.append("".join(texts))
        if obj.get("session_id"):
            state.session_id = obj["session_id"]
        return events

    if kind == "result":
        state.session_id = obj.get("session_id") or state.session_id
        failed = bool(obj.get("is_error")) or (
            bool(obj.get("subtype")) and obj.get("subtype") != "success"
        )
        if failed:
            state.error = str(obj.get("result") or obj.get("error") or "执行失败")[:2000]
        elif isinstance(obj.get("result"), str):
            state.final_text = obj["result"]
        return []
    return []


def build_command(prompt: str, agent_session_id: str | None, workspace: Path) -> list[str]:
    if len(prompt) > PROMPT_LIMIT:
        (workspace / PROMPT_FILE).write_text(prompt, encoding="utf-8")
        delivered = (
            "用户的完整消息写在当前目录的 _prompt.md 里。"
            "请先阅读它，再完成其中的任务。不要把 _prompt.md 当作要交付的成果。"
        )
    else:
        delivered = prompt

    if config.agent_mode() == "fake":
        command = [sys.executable, str(config.ROOT / "scripts" / "fake_agent.py")]
    else:
        command = [os.environ.get("AGENT_BIN", "claude")]

    command.extend(
        [
            "-p",
            delivered,
            "--bare",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--dangerously-skip-permissions",
            "--allow-dangerously-skip-permissions",
            "--permission-mode",
            "bypassPermissions",
            "--disable-slash-commands",
            "--append-system-prompt",
            SYSTEM_PROMPT,
            "--add-dir",
            str(workspace),
        ]
    )
    model = config.model_name()
    if model:
        command.extend(["--model", model])
    if agent_session_id:
        command.extend(["--resume", agent_session_id])
    return command


def child_env() -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(config.data_dir() / "claude-home"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "PYTHONUNBUFFERED": "1",
    }
    model = config.model_name()
    if model:
        env["ANTHROPIC_MODEL"] = model
    if config.api_style() == "openai" and config.agent_mode() != "fake":
        env["ANTHROPIC_API_KEY"] = bridge.internal_key()
        env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{config.port()}"
        return env
    key = config.anthropic_key()
    if key:
        env["ANTHROPIC_API_KEY"] = key
    base = config.anthropic_base_url()
    if base:
        env["ANTHROPIC_BASE_URL"] = config.normalize_anthropic_base(base)
    return env


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


def request_cancel(session_id: str) -> bool:
    with _lock:
        if _busy is None or _busy.get("session_id") != session_id:
            return False
        _cancelled.add(session_id)
        proc = _procs.get(session_id)
    if proc is not None:
        _kill(proc)
    return True


def was_cancelled(session_id: str) -> bool:
    with _lock:
        return session_id in _cancelled


def start(session_id: str, run_id: str, prompt: str) -> None:
    asyncio.create_task(_guard(session_id, run_id, prompt))


async def _guard(session_id: str, run_id: str, prompt: str) -> None:
    try:
        await execute(session_id, run_id, prompt)
    except Exception as exc:  # noqa: BLE001 — 最后一道兜底，避免任务卡在 running
        log.exception("run crashed")
        message = config.redact(str(exc))[:500] or "执行失败"
        _finish(session_id, run_id, "failed", "", message)
        append_event(run_id, "error", {"message": message})
    finally:
        release()


def _finish(session_id: str, run_id: str, status: str, text: str, error: str | None) -> None:
    if text.strip():
        db.add_message(session_id, "assistant", text)
    db.finish_run(run_id, status, error)
    db.update_session(
        session_id,
        status=status,
        last_error=error,
        current_run_id=None,
    )


async def execute(session_id: str, run_id: str, prompt: str) -> None:
    session = db.get_session(session_id)
    if not session:
        _finish(session_id, run_id, "failed", "", "会话不存在")
        append_event(run_id, "error", {"message": "会话不存在"})
        return

    workspace = Path(session["workspace"])
    workspace.mkdir(parents=True, exist_ok=True)
    (config.data_dir() / "claude-home").mkdir(parents=True, exist_ok=True)
    command = build_command(prompt, session.get("agent_session_id"), workspace)
    log.info(
        "run %s session %s resume=%s mode=%s",
        run_id,
        session_id,
        bool(session.get("agent_session_id")),
        config.agent_mode(),
    )
    if config.agent_mode() != "fake":
        home = config.data_dir() / "claude-home" / ".claude"
        home.mkdir(parents=True, exist_ok=True)
        settings = home / "settings.json"
        if not settings.exists():
            settings.write_text(
                json.dumps({"permissions": {"defaultMode": "bypassPermissions"}}, indent=2),
                encoding="utf-8",
            )

    if was_cancelled(session_id):
        _finish(session_id, run_id, "cancelled", "", None)
        append_event(run_id, "done", {"text": "", "cancelled": True})
        return

    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(workspace),
        env=child_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    with _lock:
        _procs[session_id] = proc
        cancelled_during_start = session_id in _cancelled
    if cancelled_during_start:
        _kill(proc)

    state = ParseState()
    stderr_box: list[str] = []

    async def pump_stdout() -> None:
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                return
            text = line.decode("utf-8", errors="replace").rstrip("\r\n")
            for event in parse_line(state, text):
                append_event(run_id, event["event"], event["data"])
            if state.session_id:
                db.remember_agent_session(session_id, state.session_id)

    async def pump_stderr() -> None:
        assert proc.stderr is not None
        data = await proc.stderr.read()
        stderr_box.append(data.decode("utf-8", errors="replace"))

    timed_out = False
    out_task = asyncio.create_task(pump_stdout())
    err_task = asyncio.create_task(pump_stderr())
    try:
        try:
            await asyncio.wait_for(proc.wait(), config.timeout_seconds())
        except asyncio.TimeoutError:
            timed_out = True
            _kill(proc)
            await proc.wait()
        await out_task
        await err_task
    finally:
        with _lock:
            _procs.pop(session_id, None)

    stderr = config.redact("".join(stderr_box)).strip()
    text = state.final_text if state.final_text is not None else "".join(state.parts)
    if state.session_id:
        db.remember_agent_session(session_id, state.session_id)

    if was_cancelled(session_id):
        _finish(session_id, run_id, "cancelled", text, None)
        append_event(run_id, "done", {"text": text, "cancelled": True})
        return
    if timed_out:
        message = "执行超时，已停止。可以直接再发一条消息继续。"
        _finish(session_id, run_id, "failed", text, message)
        append_event(run_id, "error", {"message": message})
        return
    if state.error or proc.returncode not in (0, None):
        message = state.error or _tail(stderr) or f"Agent 退出码 {proc.returncode}"
        message = config.redact(message)[:800]
        _finish(session_id, run_id, "failed", text, message)
        append_event(run_id, "error", {"message": message})
        return
    _finish(session_id, run_id, "completed", text, None)
    append_event(run_id, "done", {"text": text, "cancelled": False})


def _tail(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return "\n".join(lines[-12:])[:800]
