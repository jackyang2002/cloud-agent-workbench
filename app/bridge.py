"""把 Claude Code 的 Anthropic Messages 请求转成 OpenAI Chat Completions。

只在 API_STYLE=openai 时启用。Claude Code 访问本机，真实密钥留在这个进程里。
"""

from __future__ import annotations

import json
import secrets
import uuid
from typing import Any

_internal_key = ""


def internal_key() -> str:
    global _internal_key
    if not _internal_key:
        _internal_key = secrets.token_urlsafe(24)
    return _internal_key


def _text_from_blocks(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in {None, "text"}:
                parts.append(str(block.get("text") or ""))
        return "\n".join(part for part in parts if part)
    return str(content)


def _system_text(system: Any) -> str:
    return _text_from_blocks(system).strip()


def anthropic_to_openai(body: dict) -> dict:
    messages: list[dict] = []
    system = _system_text(body.get("system"))
    if system:
        messages.append({"role": "system", "content": system})

    for message in body.get("messages") or []:
        role = message.get("role")
        content = message.get("content")
        if role == "user":
            messages.extend(_user_message(content))
        elif role == "assistant":
            messages.append(_assistant_message(content))

    payload: dict[str, Any] = {
        "model": body.get("model") or "",
        "messages": messages,
        "stream": bool(body.get("stream")),
    }
    if body.get("max_tokens"):
        payload["max_tokens"] = body["max_tokens"]
    if isinstance(body.get("temperature"), (int, float)):
        payload["temperature"] = body["temperature"]
    if isinstance(body.get("top_p"), (int, float)):
        payload["top_p"] = body["top_p"]
    if body.get("stop_sequences"):
        payload["stop"] = body["stop_sequences"]

    tools = []
    for tool in body.get("tools") or []:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description") or "",
                    "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
        )
    if tools:
        payload["tools"] = tools
        choice = body.get("tool_choice") or {}
        if isinstance(choice, dict):
            kind = choice.get("type")
            if kind == "any":
                payload["tool_choice"] = "required"
            elif kind == "tool" and choice.get("name"):
                payload["tool_choice"] = {
                    "type": "function",
                    "function": {"name": choice["name"]},
                }
            elif kind == "auto":
                payload["tool_choice"] = "auto"
    return payload


def _user_message(content: Any) -> list[dict]:
    if isinstance(content, str):
        return [{"role": "user", "content": content}]
    if not isinstance(content, list):
        text = _text_from_blocks(content)
        return [{"role": "user", "content": text}] if text else []

    tool_messages: list[dict] = []
    texts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_result":
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": block.get("tool_use_id") or "",
                    "content": _text_from_blocks(block.get("content")) or "",
                }
            )
        elif block.get("type") == "text":
            if block.get("text"):
                texts.append(block["text"])
        elif block.get("type") == "image":
            texts.append("[图片已省略]")
    out = tool_messages
    if texts:
        out.append({"role": "user", "content": "\n".join(texts)})
    return out


def _assistant_message(content: Any) -> dict:
    if isinstance(content, str):
        return {"role": "assistant", "content": content}
    texts: list[str] = []
    tool_calls: list[dict] = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and block.get("text"):
            texts.append(block["text"])
        elif block.get("type") == "tool_use":
            tool_calls.append(
                {
                    "id": block.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    "type": "function",
                    "function": {
                        "name": block.get("name") or "tool",
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    },
                }
            )
    message: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts) if texts else None}
    if tool_calls:
        message["tool_calls"] = tool_calls
        if not texts:
            message["content"] = None
    return message


def sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


class AnthropicStream:
    """把 OpenAI 的流式块拼成 Claude Code 认得的 Anthropic SSE。"""

    def __init__(self, model: str):
        self.model = model or "unknown"
        self.started = False
        self.finished = False
        self.next_index = 0
        self.text_open = False
        self.text_index = -1
        self.tools: dict[int, dict] = {}
        self.output_tokens = 0
        self.message_id = "msg_" + uuid.uuid4().hex[:24]

    def feed_chunk(self, chunk: dict) -> list[str]:
        if self.finished or not isinstance(chunk, dict):
            return []
        events: list[str] = []
        if not self.started:
            events.append(self._start())
        usage = chunk.get("usage") or {}
        if usage.get("completion_tokens") is not None:
            self.output_tokens = int(usage["completion_tokens"])
        choice = (chunk.get("choices") or [{}])[0] or {}
        delta = choice.get("delta") or {}
        content = delta.get("content")
        if isinstance(content, str) and content:
            events.extend(self._text(content))
        for call in delta.get("tool_calls") or []:
            events.extend(self._tool(call))
        reason = choice.get("finish_reason")
        if reason:
            events.extend(self._close(reason))
        return events

    def finish(self) -> list[str]:
        if self.finished:
            return []
        events: list[str] = []
        if not self.started:
            events.append(self._start())
        events.extend(self._close("stop"))
        return events

    def _start(self) -> str:
        self.started = True
        return sse(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": self.message_id,
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": self.model,
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                },
            },
        )

    def _text(self, text: str) -> list[str]:
        events: list[str] = []
        if not self.text_open:
            self.text_index = self.next_index
            self.next_index += 1
            self.text_open = True
            events.append(
                sse(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": self.text_index,
                        "content_block": {"type": "text", "text": ""},
                    },
                )
            )
        events.append(
            sse(
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": self.text_index,
                    "delta": {"type": "text_delta", "text": text},
                },
            )
        )
        return events

    def _close_text(self) -> list[str]:
        if not self.text_open:
            return []
        self.text_open = False
        return [
            sse(
                "content_block_stop",
                {"type": "content_block_stop", "index": self.text_index},
            )
        ]

    def _tool(self, call: dict) -> list[str]:
        index = int(call.get("index") or 0)
        entry = self.tools.setdefault(
            index,
            {"id": None, "name": None, "opened": False, "block": None, "pending": ""},
        )
        if call.get("id"):
            entry["id"] = call["id"]
        function = call.get("function") or {}
        if function.get("name"):
            entry["name"] = function["name"]
        arguments = function.get("arguments") or ""
        events: list[str] = []
        if entry["name"] and not entry["opened"]:
            events.extend(self._close_text())
            entry["block"] = self.next_index
            self.next_index += 1
            entry["opened"] = True
            events.append(
                sse(
                    "content_block_start",
                    {
                        "type": "content_block_start",
                        "index": entry["block"],
                        "content_block": {
                            "type": "tool_use",
                            "id": entry["id"] or f"call_{index}",
                            "name": entry["name"],
                            "input": {},
                        },
                    },
                )
            )
            arguments = entry["pending"] + arguments
            entry["pending"] = ""
        elif not entry["opened"]:
            entry["pending"] += arguments
            return events
        if arguments:
            events.append(
                sse(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": entry["block"],
                        "delta": {"type": "input_json_delta", "partial_json": arguments},
                    },
                )
            )
        return events

    def _close(self, reason: str) -> list[str]:
        if self.finished:
            return []
        self.finished = True
        events = self._close_text()
        for entry in self.tools.values():
            if entry["opened"]:
                events.append(
                    sse(
                        "content_block_stop",
                        {"type": "content_block_stop", "index": entry["block"]},
                    )
                )
                entry["opened"] = False
        stop_reason = {
            "stop": "end_turn",
            "tool_calls": "tool_use",
            "length": "max_tokens",
        }.get(reason, "end_turn")
        events.append(
            sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                    "usage": {"output_tokens": self.output_tokens},
                },
            )
        )
        events.append(sse("message_stop", {"type": "message_stop"}))
        return events


def openai_message_to_anthropic(message: dict, model: str, usage: dict | None = None) -> dict:
    content: list[dict] = []
    text = message.get("content")
    if isinstance(text, str) and text:
        content.append({"type": "text", "text": text})
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        raw_args = function.get("arguments") or "{}"
        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except json.JSONDecodeError:
            parsed = {"raw": raw_args}
        content.append(
            {
                "type": "tool_use",
                "id": call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                "name": function.get("name") or "tool",
                "input": parsed if isinstance(parsed, dict) else {"value": parsed},
            }
        )
    if not content:
        content = [{"type": "text", "text": ""}]
    stop = "tool_use" if message.get("tool_calls") else "end_turn"
    return {
        "id": "msg_" + uuid.uuid4().hex[:24],
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": int((usage or {}).get("prompt_tokens") or 0),
            "output_tokens": int((usage or {}).get("completion_tokens") or 0),
        },
    }


def feed_openai_line(stream: AnthropicStream, line: str) -> list[str]:
    raw = line.strip()
    if not raw or raw.startswith(":"):
        return []
    if raw.startswith("data:"):
        raw = raw[5:].strip()
    if raw == "[DONE]":
        return stream.finish()
    try:
        chunk = json.loads(raw)
    except json.JSONDecodeError:
        return []
    return stream.feed_chunk(chunk)
