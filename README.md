# 云端 Agent 助手工作台

在浏览器里把工作交给 Claude Code。助手在独立的会话目录里写文件、跑命令，页面上能看到进展，也能预览和下载结果。关掉页面或重建容器后，会话、消息和文件还在，可以继续说。

单用户、本机使用。不需要部署到公网。

## 配置

复制环境变量模板，填入考试页面上的临时凭据：

```bash
cp .env.example .env
```

`.env` 不会进入 Git。页面和接口只显示模型名，以及凭据是否已配置。

考试接口兼容 Anthropic Messages 时：

```text
ANTHROPIC_API_KEY=考试页面上的密钥
ANTHROPIC_BASE_URL=考试页面上的调用地址
ANTHROPIC_MODEL=考试页面上的模型名
API_STYLE=anthropic
AGENT_TIMEOUT_SECONDS=600
```

地址可以带或不带末尾的 `/v1`，服务会去掉再交给 Claude Code。密钥、调用地址和模型名三项都要有，否则发送按钮保持不可用。

考试接口兼容 OpenAI Chat Completions 时，把 `API_STYLE` 改成 `openai`。上面三项仍然可用，也可以改成 `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL`。这种模式下 Claude Code 只访问容器内的转译端口，真实密钥留在服务进程里。转译层负责把工具调用在 Anthropic `tool_use` 和 OpenAI `tool_calls` 之间转换。

## 启动

安装 Docker 后，在仓库根目录执行：

```bash
docker compose up --build
```

浏览器打开 <http://127.0.0.1:8080>。

镜像里的服务以非 root 用户 `workbench` 运行。会话数据库、工作目录和 Claude 的配置写在卷 `workbench-data` 的 `/data` 下，容器重建后还在。Claude Code 的权限检查只在这个容器里关闭，用来让它自动写文件和跑命令。不要把这个端口暴露到公网。

本地不用 Docker、也不调用真实模型时，可以先看界面和接口：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
AGENT_MODE=fake DATA_DIR=.data .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

`AGENT_MODE=fake` 使用 `scripts/fake_agent.py`，不需要密钥。容器里不要设置这项。

## 使用

页面分三栏。

1. 左边点「新建」，开始一件工作。
2. 中间输入任务，或点示例按钮填入提示词。Enter 发送，Shift+Enter 换行。
3. 执行过程中，回复会逐字出现，写文件和跑命令会各占一行。
4. 右边列出该会话目录里的文件。上传的标成「材料」，助手写出的标成「成果」。点开可预览文本，也可以下载单个文件或打包整个目录。
5. 同一会话里继续提修改。服务会用 Claude Code 返回的会话 id 接着做，并把两边的消息都留下来。
6. 再新建一个会话处理另一件事。同一时间只有一个助手在跑；另一边可以先上传和查看文件，等当前执行结束或取消后再发送。
7. 刷新页面后，左边仍是原来的会话。正在执行的那一次会把已经产生的进展补发出来。

材料可以拖进右边，或点「上传」。单文件上限 20 MB。绝对路径和带 `..` 的路径会被拒绝。

示例里有三件现成工作：「待办工具」「继续改待办」「整理周报」。最后一件会把 `demo/materials/` 里的周会纪要和销售表放进当前会话。

失败、超时或取消之后，已经写好的文件会保留。直接再发一条消息即可继续。服务重启时如果有执行停在一半，该会话会标成失败，原因是「服务重启，当次执行已中断」。

## 演示

材料在 `demo/materials/`：一份虚构的周会纪要和一张销售表。建议按这个顺序操作，并在 `demo/evidence/` 留下证据。

1. 会话 A：让助手在当前目录实现 `todo.py`（add / list / done），并写三行用法。
2. 看进展，预览或下载 `todo.py`。
3. 仍在会话 A：加上 delete，让助手把一组命令的输出写入 `todo-demo.txt`。
4. 会话 B：载入示例材料，生成 `weekly-report.md`。
5. 切回会话 A，确认代码任务还在。刷新页面，两条会话和文件都还在。
6. 执行 `docker compose restart`，再打开页面，数据仍在。

证据至少包括：两次任务的 run 日志摘要、三份产物副本、`GET /api/health` 的响应、重启后的会话列表。文本里如果出现密钥，提交前删掉。

## 测试

```bash
.venv/bin/python -m pytest
```

测试使用假 CLI，覆盖创建会话、流式结束、续聊、两个会话的文件隔离、路径越界、全局只能跑一个 Agent、缺少凭据时拒绝发送，以及 OpenAI 转译的工具调用往返。真实 Claude Code 的两次任务另作演示证据，不放进单元测试。

## 已知限制

- 单用户，没有登录。
- 全局同时只跑一个 Agent。
- 只接入 Claude Code。平台协议和模型名以考试页面为准；转译失败时，页面显示 CLI 返回的错误。
- 权限检查在容器里被关掉。这个镜像不能暴露到公网。
- 单文件 20 MB。一次最多列出 500 个文件。
- 服务重启会中断正在跑的那一次执行。文件和已经保存的消息留着。
- 默认超时 10 分钟，可用 `AGENT_TIMEOUT_SECONDS` 修改，范围 30 到 3600 秒。

设计过程中的取舍写在 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)。

保存本仓库的 GitHub 链接不等于交卷，交卷以考试平台的提交为准。
