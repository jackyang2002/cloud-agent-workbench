#!/usr/bin/env python3
"""单文件命令行待办工具，仅使用 Python 标准库。

用法:
    python todo.py add "买牛奶"
    python todo.py list
    python todo.py done 1
    python todo.py delete 1

数据保存在脚本所在目录的 todo.json。
"""

import json
import sys
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / "todo.json"


def load_todos():
    """读取 todo.json，返回事项列表；文件不存在或损坏时返回空列表。"""
    if not DATA_FILE.exists():
        return []
    try:
        with DATA_FILE.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        print(f"读取 {DATA_FILE.name} 失败: {exc}", file=sys.stderr)
        return []
    if not isinstance(data, list):
        print(f"{DATA_FILE.name} 格式不正确，预期为列表", file=sys.stderr)
        return []
    return data


def save_todos(todos):
    """把事项列表写回 todo.json。"""
    with DATA_FILE.open("w", encoding="utf-8") as f:
        json.dump(todos, f, ensure_ascii=False, indent=2)
        f.write("\n")


def cmd_add(todos, args):
    """追加一条未完成事项。"""
    if not args:
        print('用法: python todo.py add "任务内容"', file=sys.stderr)
        return 1
    text = " ".join(args).strip()
    if not text:
        print("任务内容不能为空", file=sys.stderr)
        return 1
    todos.append({"text": text, "done": False})
    save_todos(todos)
    print(f"已添加 [{len(todos)}] {text}")
    return 0


def cmd_list(todos):
    """列出全部事项，带编号和状态。"""
    if not todos:
        print("暂无事项")
        return 0
    for i, item in enumerate(todos, start=1):
        mark = "[x]" if item.get("done") else "[ ]"
        print(f"{i}. {mark} {item.get('text', '')}")
    total = len(todos)
    pending = sum(1 for t in todos if not t.get("done"))
    print(f"\n共 {total} 条，未完成 {pending} 条")
    return 0


def parse_index(args, todos):
    """解析并校验事项编号，返回 1 起的下标；出错时返回 None。"""
    if len(args) != 1:
        print("用法: python todo.py <命令> <编号>", file=sys.stderr)
        return None
    try:
        index = int(args[0])
    except ValueError:
        print("编号必须是整数", file=sys.stderr)
        return None
    if not (1 <= index <= len(todos)):
        print(f"编号超出范围 (1-{len(todos)})", file=sys.stderr)
        return None
    return index


def cmd_done(todos, args):
    """按编号把事项标成完成。"""
    index = parse_index(args, todos)
    if index is None:
        return 1
    todos[index - 1]["done"] = True
    save_todos(todos)
    print(f"已完成 [{index}] {todos[index - 1].get('text', '')}")
    return 0


def cmd_delete(todos, args):
    """按编号删除事项。"""
    index = parse_index(args, todos)
    if index is None:
        return 1
    removed = todos.pop(index - 1)
    save_todos(todos)
    print(f"已删除 [{index}] {removed.get('text', '')}")
    return 0


def main(argv):
    if not argv:
        print(__doc__.strip(), file=sys.stderr)
        return 1
    command, args = argv[0], argv[1:]
    todos = load_todos()
    if command == "add":
        return cmd_add(todos, args)
    if command == "list":
        return cmd_list(todos)
    if command == "done":
        return cmd_done(todos, args)
    if command == "delete":
        return cmd_delete(todos, args)
    print(f"未知命令: {command}", file=sys.stderr)
    print(__doc__.strip(), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
