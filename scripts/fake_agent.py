#!/usr/bin/env python3
"""测试用的 Claude Code 替身。

它按 stream-json 往 stdout 写事件，并认两种指令：

    /sleep N
    /write relative/path
    文件内容
    /end

续聊时如果收到 --resume，回复里会带上那个会话 id。
"""

from __future__ import annotations

import json
import re
import sys
import time
import uuid
from pathlib import Path


def extract(argv: list[str]) -> tuple[str, str | None]:
    prompt = ""
    resume = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in {"-p", "--print"} and index + 1 < len(argv):
            prompt = argv[index + 1]
            index += 2
            continue
        if token == "--resume" and index + 1 < len(argv):
            resume = argv[index + 1]
            index += 2
            continue
        if token.startswith("--resume="):
            resume = token.split("=", 1)[1]
        index += 1
    return prompt, resume


def emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def apply_writes(prompt: str, cwd: Path) -> list[str]:
    written: list[str] = []
    lines = prompt.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("/write "):
            relative = line[len("/write ") :].strip()
            index += 1
            body: list[str] = []
            while index < len(lines) and lines[index] != "/end":
                body.append(lines[index])
                index += 1
            target = cwd / relative
            if any(part == ".." for part in target.parts):
                index += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            text = "\n".join(body)
            if body:
                text += "\n"
            target.write_text(text, encoding="utf-8")
            written.append(relative)
            emit(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": f"tool_{len(written)}",
                                "name": "Write",
                                "input": {"file_path": relative},
                            }
                        ],
                    },
                }
            )
        index += 1
    return written


def main() -> int:
    prompt, resume = extract(sys.argv[1:])
    cwd = Path.cwd()
    marker = cwd / ".agent_session"
    if resume:
        session_id = resume
    elif marker.exists():
        session_id = marker.read_text(encoding="utf-8").strip() or str(uuid.uuid4())
    else:
        session_id = str(uuid.uuid4())
    marker.write_text(session_id, encoding="utf-8")

    sleep_match = re.search(r"/sleep\s+(\d+)", prompt)
    if sleep_match:
        time.sleep(min(int(sleep_match.group(1)), 10))

    emit({"type": "system", "subtype": "init", "session_id": session_id})
    written = apply_writes(prompt, cwd)

    if "/fail" in prompt:
        emit(
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "result": "模拟失败",
                "session_id": session_id,
            }
        )
        return 1

    if resume:
        reply = f"续聊 {resume}"
        if written:
            reply += "。已写好：" + "、".join(written)
    elif written:
        reply = "已写好：" + "、".join(written)
    else:
        first = prompt.strip().splitlines()[0][:80] if prompt.strip() else ""
        reply = f"收到。{first}"

    for char in reply:
        emit(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": char},
                },
                "session_id": session_id,
            }
        )
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": reply,
            "session_id": session_id,
        }
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
