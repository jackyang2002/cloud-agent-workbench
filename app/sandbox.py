"""会话工作目录的路径沙箱。上传和下载都不能走出这个目录。"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_PREVIEW_CHARS = 200_000

TEXT_SUFFIXES = {
    ".md",
    ".txt",
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".csv",
    ".html",
    ".css",
    ".yml",
    ".yaml",
    ".toml",
    ".ini",
    ".log",
    ".sh",
    ".xml",
    ".svg",
}


class PathRejected(ValueError):
    pass


def resolve(root: Path, relative: str) -> Path:
    if relative is None:
        raise PathRejected("路径是空的")
    raw = relative.replace("\\", "/").strip()
    if not raw:
        raise PathRejected("路径是空的")
    if raw.startswith("/") or raw.startswith("~"):
        raise PathRejected("不允许绝对路径")
    parts = Path(raw).parts
    if any(part in {"", ".", ".."} for part in parts):
        raise PathRejected("路径不能包含 ..")
    base = root.resolve()
    target = (base / raw).resolve()
    if target != base and base not in target.parents:
        raise PathRejected("路径超出工作目录")
    return target


def safe_filename(name: str) -> str:
    if not name or name != name.strip():
        raise PathRejected("文件名不合法")
    if "/" in name or "\\" in name or ".." in name:
        raise PathRejected("文件名不合法")
    if name in {".", ".."} or name.startswith("."):
        raise PathRejected("文件名不合法")
    return name


def is_text(path: Path, data: bytes) -> bool:
    sample = data[:4096]
    if b"\x00" in sample:
        return False
    if path.suffix.lower() in TEXT_SUFFIXES:
        return True
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def list_files(root: Path, materials: set[str]) -> list[dict]:
    base = root.resolve()
    found: list[dict] = []
    if not base.exists():
        return found
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith("."))
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            full = Path(dirpath) / name
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(base).as_posix()
            stat = full.stat()
            found.append(
                {
                    "path": rel,
                    "size": stat.st_size,
                    "mtime": datetime.fromtimestamp(stat.st_mtime, timezone.utc)
                    .replace(microsecond=0)
                    .isoformat(),
                    "kind": "material" if rel in materials else "artifact",
                }
            )
            if len(found) >= 500:
                return sorted(found, key=lambda item: item["mtime"], reverse=True)
    found.sort(key=lambda item: item["mtime"], reverse=True)
    return found
