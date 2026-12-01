"""运行配置。密钥只从环境变量读取，调用方负责不要写进仓库。"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    raw = os.environ.get("DATA_DIR", "").strip()
    if raw:
        return Path(raw)
    return ROOT / ".data"


def agent_mode() -> str:
    return os.environ.get("AGENT_MODE", "claude").strip().lower() or "claude"


def api_style() -> str:
    style = os.environ.get("API_STYLE", "anthropic").strip().lower()
    return style if style in {"anthropic", "openai"} else "anthropic"


def model_name() -> str:
    return (
        os.environ.get("OPENAI_MODEL")
        or os.environ.get("ANTHROPIC_MODEL")
        or ""
    ).strip()


def anthropic_key() -> str:
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def anthropic_base_url() -> str:
    return os.environ.get("ANTHROPIC_BASE_URL", "").strip()


def openai_key() -> str:
    return (os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or "").strip()


def openai_base_url() -> str:
    return (os.environ.get("OPENAI_BASE_URL") or os.environ.get("ANTHROPIC_BASE_URL") or "").strip()


def timeout_seconds() -> int:
    try:
        value = int(os.environ.get("AGENT_TIMEOUT_SECONDS", "600"))
    except ValueError:
        return 600
    return min(max(value, 30), 3600)


def port() -> int:
    try:
        return int(os.environ.get("PORT", "8080"))
    except ValueError:
        return 8080


def credentials_ready() -> bool:
    if agent_mode() == "fake":
        return True
    if api_style() == "openai":
        return bool(openai_key() and openai_base_url() and model_name())
    return bool(anthropic_key() and anthropic_base_url() and model_name())


def normalize_anthropic_base(raw: str) -> str:
    """Claude Code 会自己拼接 /v1/messages，地址里不能再带一层 /v1。"""
    url = raw.strip().rstrip("/")
    for suffix in ("/v1/messages", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url


def openai_chat_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return url + "/chat/completions"
    return url + "/v1/chat/completions"


def known_secrets() -> list[str]:
    values = [anthropic_key(), openai_key(), os.environ.get("ANTHROPIC_AUTH_TOKEN", "").strip()]
    return [item for item in values if item]


def redact(text: str) -> str:
    if not text:
        return ""
    cleaned = text
    for secret in known_secrets():
        cleaned = cleaned.replace(secret, "***")
    return cleaned
