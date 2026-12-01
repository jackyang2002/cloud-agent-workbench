import json
import time

import pytest
from fastapi.testclient import TestClient

from app import agent, bridge, config, db
from app.agent import ParseState, parse_line
from app.main import app
from app.sandbox import PathRejected, resolve


@pytest.fixture(autouse=True)
def _reset_runner():
    agent.force_reset()
    yield
    agent.force_reset()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AGENT_MODE", "fake")
    monkeypatch.setenv("API_STYLE", "anthropic")
    monkeypatch.setenv("ANTHROPIC_MODEL", "fake-model")
    with TestClient(app) as test_client:
        yield test_client


def read_until_terminal(test_client: TestClient, session_id: str, run_id: str, timeout: float = 8):
    events = []
    started = time.monotonic()
    with test_client.stream(
        "GET",
        f"/api/sessions/{session_id}/runs/{run_id}/events",
        timeout=timeout,
    ) as response:
        assert response.status_code == 200
        buffer = ""
        for chunk in response.iter_text():
            buffer += chunk
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                event = {}
                for line in block.splitlines():
                    if line.startswith("event:"):
                        event["event"] = line.split(":", 1)[1].strip()
                    elif line.startswith("data:"):
                        event["data"] = json.loads(line.split(":", 1)[1].strip())
                if event.get("event"):
                    events.append(event)
                    if event["event"] in {"done", "error"}:
                        return events
            if time.monotonic() - started > timeout:
                break
    return events


def test_health(client):
    payload = client.get("/api/health").json()
    assert payload["cli"] == "fake"
    assert payload["cli_available"] is True
    assert payload["credentials_configured"] is True
    assert payload["model"] == "fake-model"
    assert "api_key" not in payload


def test_develop_and_continue(client):
    session = client.post("/api/sessions", json={}).json()
    first = client.post(
        f"/api/sessions/{session['id']}/messages",
        json={"content": "/write todo.py\nprint('todo')\n/end"},
    )
    assert first.status_code == 200
    events = read_until_terminal(client, session["id"], first.json()["run_id"])
    assert events[-1]["event"] == "done"
    assert any(item["event"] == "tool" for item in events)

    detail = client.get(f"/api/sessions/{session['id']}").json()
    assert detail["session"]["status"] == "completed"
    assert detail["session"]["agent_session_id"]
    assert detail["messages"][1]["content"].startswith("已写好：todo.py")
    listed = client.get(f"/api/sessions/{session['id']}/files").json()["files"]
    assert any(item["path"] == "todo.py" and item["kind"] == "artifact" for item in listed)
    preview = client.get(
        f"/api/sessions/{session['id']}/files/content",
        params={"path": "todo.py"},
    ).json()
    assert "print('todo')" in preview["content"]

    second = client.post(
        f"/api/sessions/{session['id']}/messages",
        json={"content": "请加上 delete"},
    )
    assert second.status_code == 200
    follow = read_until_terminal(client, session["id"], second.json()["run_id"])
    assert follow[-1]["event"] == "done"
    resumed = client.get(f"/api/sessions/{session['id']}").json()
    assert resumed["messages"][-1]["content"].startswith("续聊 ")
    assert detail["session"]["agent_session_id"] in resumed["messages"][-1]["content"]


def test_materials_stay_in_their_session(client):
    code = client.post("/api/sessions", json={"title": "代码"}).json()
    report = client.post("/api/sessions", json={"title": "周报"}).json()
    uploaded = client.post(
        f"/api/sessions/{report['id']}/files",
        files={"file": ("notes.md", b"hello meeting", "text/markdown")},
    )
    assert uploaded.status_code == 200
    report_files = client.get(f"/api/sessions/{report['id']}/files").json()["files"]
    code_files = client.get(f"/api/sessions/{code['id']}/files").json()["files"]
    assert report_files[0]["kind"] == "material"
    assert code_files == []

    examples = client.post(f"/api/sessions/{report['id']}/examples")
    assert examples.status_code == 200
    names = {item["path"] for item in client.get(f"/api/sessions/{report['id']}/files").json()["files"]}
    assert "meeting-notes.md" in names
    assert "sales.csv" in names
    assert client.get(f"/api/sessions/{code['id']}/files").json()["files"] == []


def test_rejects_paths_outside_the_workspace(client, tmp_path):
    session = client.post("/api/sessions", json={}).json()
    escaped = client.post(
        f"/api/sessions/{session['id']}/files",
        files={"file": ("../secret.txt", b"nope", "text/plain")},
    )
    assert escaped.status_code == 400
    outside = client.get(
        f"/api/sessions/{session['id']}/files/content",
        params={"path": "../secret.txt"},
    )
    assert outside.status_code == 400
    absolute = client.get(
        f"/api/sessions/{session['id']}/files/content",
        params={"path": "/etc/passwd"},
    )
    assert absolute.status_code == 400
    with pytest.raises(PathRejected):
        resolve(tmp_path, "nested/../../outside.txt")


def test_second_message_waits(client):
    session = client.post("/api/sessions", json={}).json()
    other = client.post("/api/sessions", json={}).json()
    started = client.post(
        f"/api/sessions/{session['id']}/messages",
        json={"content": "/sleep 2\n先等一下"},
    )
    assert started.status_code == 200
    conflict = client.post(
        f"/api/sessions/{other['id']}/messages",
        json={"content": "现在不要"},
    )
    assert conflict.status_code == 409
    events = read_until_terminal(client, session["id"], started.json()["run_id"], timeout=8)
    assert events[-1]["event"] == "done"


def test_delete_removes_files(client):
    session = client.post("/api/sessions", json={}).json()
    client.post(
        f"/api/sessions/{session['id']}/files",
        files={"file": ("keep.txt", b"data", "text/plain")},
    )
    assert client.delete(f"/api/sessions/{session['id']}").status_code == 200
    assert client.get(f"/api/sessions/{session['id']}").status_code == 404
    assert client.get("/api/sessions").json()["sessions"] == []


def test_restart_marks_running_session_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init()
    session = db.create_session("中断")
    db.update_session(session["id"], status="running", current_run_id="run-1")
    db.fail_interrupted()
    restored = db.get_session(session["id"])
    assert restored["status"] == "failed"
    assert "重启" in restored["last_error"]
    assert restored["current_run_id"] is None


def test_parser_collects_progress_and_result():
    state = ParseState()
    events = []
    lines = [
        {"type": "system", "subtype": "init", "session_id": "sess-1"},
        {
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "你"}},
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "python todo.py list"}}
                ]
            },
        },
        {"type": "result", "subtype": "success", "is_error": False, "result": "你好", "session_id": "sess-1"},
        "not json",
    ]
    for line in lines:
        events.extend(parse_line(state, line if isinstance(line, str) else json.dumps(line)))
    assert state.session_id == "sess-1"
    assert state.final_text == "你好"
    assert [item["event"] for item in events] == ["status", "delta", "tool"]
    assert events[2]["data"]["name"] == "Bash"


def test_openai_bridge_keeps_tool_roundtrip():
    body = {
        "model": "m",
        "max_tokens": 128,
        "system": "你是助手",
        "stream": True,
        "tools": [{"name": "Bash", "description": "run", "input_schema": {"type": "object"}}],
        "messages": [
            {"role": "user", "content": "看一下目录"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "好"},
                    {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "ls"}},
                ],
            },
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "todo.py"}],
            },
        ],
    }
    converted = bridge.anthropic_to_openai(body)
    assert converted["messages"][0] == {"role": "system", "content": "你是助手"}
    assert converted["messages"][2]["tool_calls"][0]["function"]["name"] == "Bash"
    assert converted["messages"][3]["role"] == "tool"
    assert converted["tools"][0]["function"]["name"] == "Bash"

    stream = bridge.AnthropicStream("m")
    emitted = []
    for chunk in (
        {"choices": [{"index": 0, "delta": {"content": "好"}}]},
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "id": "call_1", "function": {"name": "Bash", "arguments": ""}}
                        ]
                    },
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{\"command\": \"ls\"}"}}]},
                }
            ]
        },
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ):
        emitted.extend(stream.feed_chunk(chunk))
    text = "".join(emitted)
    assert "好" in text
    assert "input_json_delta" in text
    assert '"stop_reason": "tool_use"' in text


def test_command_and_child_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_MODE", "fake")
    monkeypatch.setenv("ANTHROPIC_MODEL", "demo-model")
    command = agent.build_command("hello", "sess-9", tmp_path)
    assert "--resume" in command
    assert command[command.index("--resume") + 1] == "sess-9"
    assert "stream-json" in command

    long_prompt = "长" * 40_000
    long_command = agent.build_command(long_prompt, None, tmp_path)
    delivered = long_command[long_command.index("-p") + 1]
    assert "_prompt.md" in delivered
    assert (tmp_path / "_prompt.md").read_text(encoding="utf-8").startswith("长")

    monkeypatch.setenv("AGENT_MODE", "claude")
    monkeypatch.setenv("API_STYLE", "openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-real-secret")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("PORT", "8080")
    hidden = agent.child_env()
    assert hidden["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8080"
    assert "sk-real-secret" not in hidden.values()

    monkeypatch.setenv("API_STYLE", "anthropic")
    direct = agent.child_env()
    assert direct["ANTHROPIC_BASE_URL"] == "https://example.test"
    assert direct["ANTHROPIC_API_KEY"] == "sk-real-secret"
    assert "DASHSCOPE_API_KEY" not in direct


def test_missing_credentials_block_send(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AGENT_MODE", "claude")
    monkeypatch.setenv("API_STYLE", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    assert config.credentials_ready() is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("ANTHROPIC_MODEL", "demo-model")
    assert config.credentials_ready() is False
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    with TestClient(app) as test_client:
        session = test_client.post("/api/sessions", json={}).json()
        refused = test_client.post(
            f"/api/sessions/{session['id']}/messages",
            json={"content": "你好"},
        )
        assert refused.status_code == 400
