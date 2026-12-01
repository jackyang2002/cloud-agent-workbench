# 演示证据

这些文件来自本机 `docker compose up --build` 之后的一次真实运行。模型是考试页面给出的 `linext-5.3-luna`，接口形态是 OpenAI Chat Completions。密钥和调用地址只在本地 `.env` 里。

| 文件 | 内容 |
| --- | --- |
| `health.json` | 重启后的 `GET /api/health` |
| `sessions-after-restart.json` | `docker compose restart` 之后的会话列表，两条都还在 |
| `todo-session.json` | 代码会话的消息：先实现待办，再在同一会话里加上 delete |
| `report-session.json` | 周报会话的消息 |
| `todo.py` `README-todo.md` `todo-demo.txt` | 代码任务和后续修改的产物 |
| `weekly-report.md` | 根据周会纪要和销售表整理的报告 |
| `progress.png` | 执行过程中页面上的工具进展 |
| `follow-up.png` | 同一会话继续修改后的回复 |

材料原件在 `demo/materials/`。
