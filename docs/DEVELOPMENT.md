# 云端 Agent 助手工作台 — 开发文档

状态：应用已在 Docker 中跑通。代码会话完成了待办工具和后续修改，另一个会话整理了周报。证据在 `demo/evidence/`。  
考试账号：`jackyang2002`。  
仓库：`https://github.com/jackyang2002/cloud-agent-workbench`。

## 1. 要交付什么

一个单用户、本机 Docker 运行的浏览器工作台。用户用它把工作交给真实的 Agent CLI，看见执行过程，取走产出的文件，关掉页面后还能回到原来的会话继续说。

必须同时撑住两类工作：

1. 代码开发：新建会话，让助手做一个小工具；中途能看到进展；完成后能查看和下载成果；用户再提修改，助手接着做。
2. 日常工作：另一个会话里上传材料，让助手分析和整理；与代码会话互不覆盖。

交付物：

- 公开仓库中的完整源码和 README（配置、启动、使用、已知限制）。
- `docker compose up --build` 之后，浏览器能打开工作台。
- 演示材料，加上一次真实运行的证据：代码任务、后续修改、材料整理、多会话来回切换、页面重开后工作还在。
- 模型凭据只出现在环境变量或未提交的服务端配置里。

明确不做：公网部署、多用户账号、权限系统、把考试模型 API 用于编写本应用。

## 2. 需求怎么理解

题目给的是使用场景，不是页面线框。评分看的是这些能力是否真的能串起来：

| 场景里的动作 | 工作台要落到的能力 |
| --- | --- |
| 打开工作台，新建会话 | 会话列表和创建入口，数据落在服务端 |
| 请助手开发小工具 | 把该会话的工作目录交给 Agent CLI，允许它写文件、跑命令 |
| 执行时了解进展 | 把 CLI 的流式事件推到浏览器 |
| 查看和获取成果 | 工作目录可浏览、可下载 |
| 提出修改，继续完成 | 同一会话恢复 CLI 的原会话，并保留聊天记录 |
| 另一个会话上传材料并整理 | 会话之间工作目录隔离，支持上传 |
| 切换工作、关页后再回来 | 会话、消息、文件在服务端，刷新后按 id 读回 |

会话怎么划分、异常怎么提示，题目留给实现。下面的取舍按「120 分钟内能跑完，并且讲得清」来定。

## 3. 关键取舍

### 3.1 Agent CLI 只用 Claude Code

本机已经装有 Claude Code `2.1.331`（`~/.npm-global/bin/claude`）。它的无交互模式够用：

- `-p`：不进入交互终端
- `--output-format stream-json --verbose --include-partial-messages`：按行输出 JSON 事件，能看到文本增量
- `--resume <session_id>`：按 CLI 自己的会话 id 接着做
- `--dangerously-skip-permissions`：无交互时自动落文件、跑命令
- `--bare`：不加载宿主机的 hooks、插件和 `CLAUDE.md`

Codex 本机没有安装。时间内只接一套 CLI，避免两套协议一起漂。

Claude Code 跑在容器里，权限绕过只在这个容器内生效。容器就是这道题的沙箱。

### 3.2 浏览器不接触模型 API

浏览器只和我们的 HTTP 服务说话。模型地址、密钥、模型名由服务进程放进 Claude Code 的环境变量。接口响应里可以出现「已配置 / 未配置」和模型名，不回传密钥。

### 3.3 一个服务进程，带上静态页面

- 后端：Python + FastAPI
- 数据：SQLite
- 前端：不经构建的 HTML / CSS / JS
- 容器里再装 Node，只为了安装并运行 Claude Code

这样镜像只有一个服务，`docker compose` 一条命令就能起来。前端构建链不进入关键路径。

### 3.4 会话隔离靠目录，不靠多容器

每个工作台会话对应一个工作目录。同时只允许一个会话在跑 Agent。单用户演示足够，也避免笔记本上并行多个 Claude 进程。

### 3.5 协议适配留一个口，先按考试页面的真实 API 接

Claude Code 认 Anthropic Messages API，靠这些环境变量：

- `ANTHROPIC_API_KEY`
- `ANTHROPIC_BASE_URL`
- `ANTHROPIC_MODEL`（同时用 `--model` 传给 CLI）

考试页面若给出的就是这套，CLI 直连。

若给出的是 OpenAI 兼容的 Chat Completions，同一进程里的转译层会启用：Claude Code 的 `ANTHROPIC_BASE_URL` 指向 `127.0.0.1` 上的服务端口，转译层再去调用考试平台。工具调用在这一层把 Anthropic `tool_use` 和 OpenAI `tool_calls` 互转。`API_STYLE=openai` 时走这条路径，真实密钥不进入 CLI 环境。

工作台其余部分（会话、文件、流式日志、Docker）不依赖这条协议。

## 4. 总体结构

```text
浏览器
  会话列表 / 对话 / 进展 / 文件
        |
        | HTTP + SSE
        v
FastAPI（容器内唯一服务，端口 8080）
  会话与消息  -> SQLite /data/workbench.db
  文件读写    -> /data/workspaces/<session_id>/
  运行日志    -> /data/runs/<run_id>.jsonl
  Agent 调度  -> 子进程 Claude Code，工作目录=该会话目录
        |
        | Anthropic Messages，或经本地转译
        v
考试平台临时模型 API
```

容器内环境：

- 运行用户不是 root
- `HOME` 与 Claude 配置指向 `/data/claude-home`，不读开发者自己的登录态
- 数据卷挂在 `/data`，容器重建后会话还在

## 5. 会话、执行、文件、成果

### 5.1 会话

一条会话是一次可恢复的工作，不是一次提问。

字段：

- `id`：uuid
- `title`：创建时可空；第一条用户消息的前 24 个字作为标题
- `status`：`idle` / `running` / `completed` / `failed` / `cancelled`
- `workspace`：`/data/workspaces/<id>`
- `agent_session_id`：Claude Code 返回的 session id，续聊时传给 `--resume`
- `created_at` / `updated_at`
- `last_error`：最近一次失败的短原因

删除会话时停止仍在跑的进程，并删掉工作目录、消息和运行记录。

### 5.2 一次执行

用户发送一条消息即创建一次 run：

1. 写入 user 消息，会话改为 `running`。
2. 若已有 `agent_session_id`，命令带 `--resume`；否则开新会话。
3. 子进程的 cwd 是该会话工作目录，stdout 按行解析。
4. 从 `system/init` 或最终 `result` 里取出 `session_id` 并保存。
5. 文本增量和工具动态写成 SSE，同时追加到 run 日志。
6. 成功后把最终文本写成 assistant 消息，状态改为 `completed`。
7. 非 0 退出、超时或解析不到结果：状态 `failed`，`last_error` 写入 stderr 摘要。用户可以再发一条消息重试。

工作台同一时间只跑一个 Agent。本会话或另一个会话已有 `running` 时，新消息返回 409，提示等待结束或取消。另一个会话仍可以打开、上传和查看文件。

取消向该进程组发 SIGTERM，状态改为 `cancelled`。

默认超时 10 分钟，可用 `AGENT_TIMEOUT_SECONDS` 改。

### 5.3 进展怎么显示

CLI 事件映射成浏览器能读的几类：

| CLI 事件 | 界面 |
| --- | --- |
| `system` / init | 记下 session id，显示「已开始」 |
| 文本增量 `text_delta` | 当前回复逐字增长 |
| 工具调用（写文件、跑命令） | 进展列表里加一行工具名和简短参数 |
| `result` 成功 | 定稿这条 assistant 消息 |
| `result` 失败或进程退出码非 0 | 红色错误，保留已产生的文件 |

刷新页面时，如果该会话仍是 `running`，前端重新订阅这条 run 的 SSE；服务端先把已经落盘的日志补发，再继续推新行。

### 5.4 文件与成果

工作目录既是用户材料，也是助手产物。

- 上传：写入该目录，拒绝绝对路径和 `..`。单文件上限 20 MB。
- 列表：相对路径、大小、修改时间。上传过的路径在库里记一笔，界面上标成「材料」；运行期间新增或改写的标成「成果」。
- 下载：只允许工作目录内的相对路径。
- 文本文件可在右侧预览；二进制只提供下载。

助手被要求把可交付结果写成工作目录里的文件（例如 `todo.py`、`report.md`），这样「查看和获取成果」不依赖聊天文本。

## 6. Claude Code 怎么被调用

每次执行的命令形态：

```text
claude -p <用户消息>
  --bare
  --output-format stream-json
  --verbose
  --include-partial-messages
  --dangerously-skip-permissions
  --model <ANTHROPIC_MODEL>
  --resume <agent_session_id>    # 仅续聊时
```

附加约定：

- 标准输入不使用，提示词走参数。单条消息超过 100 KB 直接拒绝。超过 32000 个字符时，正文写入该会话目录的 `_prompt.md`，参数里只让 CLI 先读这个文件，并且不要把它当成成果。
- stdout 是 JSON 行，stderr 单独收集，失败时展示末尾若干行。
- 子进程环境只继承运行所需变量，显式传入 API 相关变量，避免把无关密钥带进去。

本地无密钥时用 `scripts/fake_agent.py` 代替 CLI，它按同样的 JSON 行协议写一个结果文件。自动化测试走这条路径。演示证据必须来自真实 Claude Code。

## 7. 异常

| 情况 | 行为 |
| --- | --- |
| 未配置 API 密钥或调用地址 | 页面顶部固定提示；发送按钮不可用 |
| CLI 不在 PATH | 健康检查失败，提示镜像内未装 Claude Code |
| 平台返回认证失败、模型不存在、限流 | 会话标失败，展示 CLI 的 error 文本，已有文件保留 |
| 超时 | 杀掉进程组，提示超时，可再次发送 |
| 用户取消 | 状态 `cancelled`，已写文件保留 |
| 重复发送 | 409，不新开进程 |
| 上传路径越界、文件过大 | 400，不写入 |
| 容器重启时有会话停在 `running` | 启动时把这种会话改成 `failed`，原因写「服务重启，当次执行已中断」 |

失败不删除工作目录，方便用户看半成品并继续提要求。

## 8. HTTP 接口

页面本身是 `GET /`。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/api/health` | 服务、CLI 是否可用、凭据是否已配置、模型名 |
| GET | `/api/sessions` | 会话列表，按更新时间倒序 |
| POST | `/api/sessions` | 创建会话 |
| GET | `/api/sessions/{id}` | 会话详情加消息 |
| DELETE | `/api/sessions/{id}` | 删除会话及其文件 |
| POST | `/api/sessions/{id}/messages` | 发送消息并开始 run，返回 `run_id` |
| GET | `/api/sessions/{id}/runs/{run_id}/events` | SSE |
| POST | `/api/sessions/{id}/cancel` | 取消当前 run |
| GET | `/api/sessions/{id}/files` | 文件列表 |
| POST | `/api/sessions/{id}/files` | 上传 |
| GET | `/api/sessions/{id}/files/content?path=` | 下载或文本内容 |
| GET | `/api/sessions/{id}/archive` | 把工作目录打成 zip |
| GET | `/api/examples` | 页面上的示例任务 |
| POST | `/api/sessions/{id}/examples` | 把 `demo/materials/` 复制进该会话 |

`API_STYLE=openai` 时，本进程另外提供 `POST /v1/messages`，只接受 Claude Code 使用的内部密钥。SSE 事件名：`status`、`delta`、`tool`、`done`、`error`。重连时先发 `reset`，再补发已经落盘的事件。

## 9. 界面

三栏，一页完成，不另做路由。

- 左栏：新建会话、列表、每条的状态点。点击即切换，不丢另一边的服务端状态。
- 中栏：消息记录、正在增长的回复、工具进展、输入框、取消按钮。
- 右栏：上传、文件列表、文本预览、下载。
- 顶栏：工作台名称、模型名、凭据状态。

空会话有一句说明：左边新建工作，中间交代任务，右边拿文件。

界面文案用中文。

## 10. 持久化

SQLite 三张表：`sessions`、`messages`、`runs`。上传记录可放在 `files` 表，只存相对路径和「材料」标记。

`/data` 目录布局：

```text
/data/workbench.db
/data/workspaces/<session_id>/...
/data/runs/<run_id>.jsonl
/data/claude-home/
```

本地不用 Docker 调试时，`DATA_DIR` 默认项目下的 `.data/`，并写入 `.gitignore`。

## 11. 运行与配置

`.env.example`（可提交，无真实密钥）：

```text
ANTHROPIC_API_KEY=
ANTHROPIC_BASE_URL=
ANTHROPIC_MODEL=
API_STYLE=anthropic
AGENT_TIMEOUT_SECONDS=600
```

`API_STYLE=openai` 时再增加 `OPENAI_BASE_URL` 与 `OPENAI_API_KEY` 的读取；密钥仍不入库。真实 `.env` 被 gitignore。

启动：

```text
cp .env.example .env
# 填入考试页面上的临时凭据
docker compose up --build
```

浏览器打开 `http://127.0.0.1:8080`。

README 要写清：镜像用户、数据卷、权限绕过只在容器内、已知限制、以及「保存 GitHub 链接不等于交卷」。

## 12. 演示与证据

材料放在 `demo/materials/`，随仓库提交，内容是虚构的周会记录和一张简单销售表。

演示顺序：

1. 会话 A，提示助手在当前目录实现 `todo.py`（add / list / done）并写三行用法。
2. 看到进展和生成的文件，下载或预览 `todo.py`。
3. 同一会话继续：加上 delete，并让助手跑一遍命令把输出写到 `todo-demo.txt`。
4. 会话 B，上传 `demo/materials/`，要求生成 `weekly-report.md`。
5. 切回会话 A，确认代码任务还在；刷新页面，两条会话和文件都还在。
6. `docker compose restart` 后再打开，数据仍在。

证据放进 `demo/evidence/`：

- 两次任务的消息导出或 run 日志摘要
- 产出文件副本（`todo.py`、`todo-demo.txt`、`weekly-report.md`）
- `GET /api/health` 的响应
- 重启后会话列表仍在的响应

证据里的文本若夹有密钥，提交前删掉。

自动化部分：用假 CLI 跑通创建会话、发消息、流式结束、文件出现、续聊、上传隔离、路径越界拒绝。真实 CLI 的两次任务另作证据，不放进单元测试。

## 13. 仓库

实现得到确认后再执行：

1. 在本目录 `git init`，首次提交不包含 `.env`、`.data/`。
2. `gh repo create cloud-agent-workbench --public --source=. --remote=origin --push`，帐号必须是 `jackyang2002`。
3. 推送时不走公司代理。当前 shell 的自动探测会把 `proxy3.bj.petrochina` 解析到 MacPacket 的虚拟地址并塞进 `HTTPS_PROXY`，那条代理会掐断 GitHub。推送使用关闭该变量后的环境。

此后每次可运行的增量都可以推。考试平台以交卷时默认分支上的最新 commit 为答案边界。

## 14. 已知限制（会写进 README）

- 单用户，没有登录。
- 全局同时只跑一个 Agent。
- 只接入 Claude Code。平台若不是 Anthropic 协议，依赖一层转译，转译失败时工作台会把 CLI 错误原样显示。
- 权限检查在容器里被关掉，不能把这个镜像暴露到公网。
- 单文件 20 MB，不处理超大目录同步。
- 服务重启会中断正在跑的那一次执行，文件和历史消息保留。

## 15. 实现顺序

确认本文后按这个顺序写，每步都能单独验证：

1. 会话库、文件沙箱、假 CLI、接口测试。
2. 三栏页面接上假 CLI，浏览器里走通两条会话。
3. 换成真实 Claude Code，先用健康检查确认凭据。
4. Dockerfile 与 compose，卷挂 `/data`。
5. 按第 12 节做真实演示并收录证据。
6. README，推到公开仓库。

编码开始前需要考试页面上的三项，密钥只发来填进本地 `.env`：调用地址、模型名、协议是 Anthropic Messages 还是 OpenAI Chat Completions。
