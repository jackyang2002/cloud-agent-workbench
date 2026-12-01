const state = {
  health: null,
  sessions: [],
  currentId: sessionStorage.getItem("workbench.session"),
  session: null,
  messages: [],
  files: [],
  tasks: [],
  live: "",
  tools: [],
  previewPath: null,
  es: null,
  sending: false,
};

const healthEl = document.querySelector("#health");
const sessionList = document.querySelector("#session-list");
const transcript = document.querySelector("#transcript");
const banner = document.querySelector("#banner");
const titleEl = document.querySelector("#chat-title");
const input = document.querySelector("#input");
const sendButton = document.querySelector("#send");
const cancelButton = document.querySelector("#cancel");
const fileList = document.querySelector("#file-list");
const preview = document.querySelector("#preview");
const previewName = document.querySelector("#preview-name");
const previewBody = document.querySelector("#preview-body");
const downloadLink = document.querySelector("#download");
const archiveLink = document.querySelector("#archive");
const uploadButton = document.querySelector("#upload-button");
const uploadInput = document.querySelector("#upload");
const taskRow = document.querySelector("#task-row");
const filesPane = document.querySelector(".files");

const STATUS = {
  idle: "空闲",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

async function api(path, options) {
  const response = await fetch(path, options);
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = { detail: text }; }
  }
  if (!response.ok) {
    const detail = data && (data.detail || data.message) || response.statusText;
    const error = new Error(typeof detail === "string" ? detail : "请求失败");
    error.status = response.status;
    throw error;
  }
  return data;
}

function runningSession() {
  return state.sessions.find((item) => item.status === "running") || null;
}

function canSend() {
  if (!state.currentId || state.sending) return false;
  if (!state.health || !state.health.cli_available || !state.health.credentials_configured) return false;
  if (runningSession()) return false;
  return true;
}

function renderHealth() {
  const health = state.health;
  if (!health) {
    healthEl.textContent = "正在连接服务…";
    return;
  }
  healthEl.classList.toggle("bad", !health.cli_available || !health.credentials_configured);
  if (!health.cli_available) {
    healthEl.textContent = "没有找到 Agent CLI";
    return;
  }
  if (!health.credentials_configured) {
    healthEl.textContent = "凭据未配置，发送已停用";
    return;
  }
  const name = health.cli === "fake" ? "测试替身" : "Claude Code";
  const model = health.model ? ` · ${health.model}` : "";
  healthEl.innerHTML = "";
  healthEl.append(el("strong", null, name), document.createTextNode(`${model} · ${health.api_style}`));
}

function renderSessions() {
  sessionList.innerHTML = "";
  if (!state.sessions.length) {
    sessionList.append(el("li", "empty", "还没有会话。新建一个，把工作交给助手。"));
    return;
  }
  for (const session of state.sessions) {
    const item = el("li");
    const button = document.createElement("button");
    button.type = "button";
    if (session.id === state.currentId) button.classList.add("active");
    const title = el("span", "session-title", session.title || "未命名工作");
    const meta = el("span", "session-meta");
    const dot = el("span", `dot ${session.status}`);
    meta.append(dot, document.createTextNode(STATUS[session.status] || session.status));
    button.append(title, meta);
    button.addEventListener("click", () => selectSession(session.id));
    item.append(button);
    sessionList.append(item);
  }
}

function renderBanner() {
  const session = state.session;
  if (!state.health) {
    banner.hidden = true;
    return;
  }
  if (!state.health.cli_available) {
    showBanner("服务里没有找到 Claude Code。请用仓库里的 Docker 镜像启动。");
    return;
  }
  if (!state.health.credentials_configured) {
    showBanner("还没有模型凭据。把考试页面上的地址、密钥和模型名写进 .env，然后重启服务。");
    return;
  }
  if (session && session.status === "failed" && session.last_error) {
    showBanner(session.last_error);
    return;
  }
  if (session && session.status === "cancelled") {
    showBanner("上次执行已取消，可以直接继续。", true);
    return;
  }
  const other = runningSession();
  if (other && other.id !== state.currentId) {
    showBanner(`「${other.title || "另一项工作"}」正在执行。同一时间只跑一个助手。`, true);
    return;
  }
  banner.hidden = true;
}

function showBanner(text, quiet) {
  banner.hidden = false;
  banner.textContent = text;
  banner.classList.toggle("quiet", Boolean(quiet));
}

function renderMessages() {
  transcript.innerHTML = "";
  if (!state.currentId) {
    transcript.append(el("div", "empty", "左边新建会话。中间交代任务。右边查看和下载文件。"));
    return;
  }
  if (!state.messages.length && !state.live) {
    transcript.append(el("div", "empty", "这个会话还是空的。可以直接写需求，或用下面的示例填入。"));
  }
  for (const message of state.messages) {
    transcript.append(el("div", `bubble ${message.role}`, message.content));
  }
  if (state.live || state.tools.length) {
    const bubble = el("div", "bubble assistant live", state.live || "已开始…");
    if (state.tools.length) {
      const tools = el("div", "tools");
      for (const tool of state.tools) {
        tools.append(el("div", "tool", `${tool.name}  ${tool.input || ""}`.trim()));
      }
      bubble.append(tools);
    }
    transcript.append(bubble);
  }
  transcript.scrollTop = transcript.scrollHeight;
}

function renderFiles() {
  fileList.innerHTML = "";
  uploadButton.disabled = !state.currentId;
  archiveLink.hidden = !state.currentId;
  if (state.currentId) {
    archiveLink.href = `/api/sessions/${state.currentId}/archive`;
  }
  if (!state.currentId) {
    fileList.append(el("li", "empty", "打开会话后，这里会列出材料和成果。"));
    return;
  }
  if (!state.files.length) {
    fileList.append(el("li", "empty", "还没有文件。"));
    return;
  }
  for (const file of state.files) {
    const item = el("li");
    const button = document.createElement("button");
    button.type = "button";
    if (file.path === state.previewPath) button.classList.add("active");
    const meta = el("span", "file-meta");
    const kind = el("span", `kind ${file.kind}`, file.kind === "material" ? "材料" : "成果");
    meta.append(kind, document.createTextNode(`${file.size} B`));
    button.append(el("span", "session-title", file.path), meta);
    button.addEventListener("click", () => openPreview(file.path));
    item.append(button);
    fileList.append(item);
  }
}

function renderComposer() {
  const enabled = canSend();
  input.disabled = !state.currentId || !state.health || !state.health.credentials_configured || !state.health.cli_available;
  sendButton.disabled = !enabled;
  const runningHere = state.session && state.session.status === "running";
  cancelButton.hidden = !runningHere;
  titleEl.textContent = state.session ? (state.session.title || "未命名工作") : "还没有打开会话";
}

function renderTasks() {
  taskRow.innerHTML = "";
  for (const task of state.tasks) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = task.title;
    button.addEventListener("click", () => applyTask(task));
    taskRow.append(button);
  }
}

function render() {
  renderHealth();
  renderSessions();
  renderBanner();
  renderMessages();
  renderFiles();
  renderComposer();
}

async function loadHealth() {
  state.health = await api("/api/health");
  renderHealth();
  renderBanner();
  renderComposer();
}

async function loadSessions() {
  const data = await api("/api/sessions");
  state.sessions = data.sessions;
  renderSessions();
  renderBanner();
  renderComposer();
}

async function loadDetail() {
  if (!state.currentId) {
    state.session = null;
    state.messages = [];
    state.files = [];
    render();
    return;
  }
  const detail = await api(`/api/sessions/${state.currentId}`);
  state.session = detail.session;
  state.messages = detail.messages;
  await loadFiles();
  render();
  if (state.session.status === "running" && state.session.current_run_id) {
    subscribe(state.session.current_run_id);
  }
}

async function loadFiles() {
  if (!state.currentId) return;
  const data = await api(`/api/sessions/${state.currentId}/files`);
  state.files = data.files;
  renderFiles();
}

async function selectSession(id) {
  closeStream();
  state.currentId = id;
  state.live = "";
  state.tools = [];
  state.previewPath = null;
  preview.hidden = true;
  sessionStorage.setItem("workbench.session", id);
  await loadDetail();
}

async function createSession() {
  const session = await api("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  state.currentId = session.id;
  sessionStorage.setItem("workbench.session", session.id);
  await loadSessions();
  await selectSession(session.id);
}

function closeStream() {
  if (state.es) {
    state.es.close();
    state.es = null;
  }
}

function subscribe(runId) {
  closeStream();
  state.live = "";
  state.tools = [];
  const source = new EventSource(`/api/sessions/${state.currentId}/runs/${runId}/events`);
  state.es = source;
  source.addEventListener("reset", () => {
    state.live = "";
    state.tools = [];
    renderMessages();
  });
  source.addEventListener("delta", (event) => {
    const data = JSON.parse(event.data);
    state.live += data.text || "";
    renderMessages();
  });
  source.addEventListener("tool", (event) => {
    state.tools.push(JSON.parse(event.data));
    renderMessages();
  });
  source.addEventListener("done", async () => {
    closeStream();
    state.live = "";
    state.tools = [];
    await loadDetail();
    await loadSessions();
  });
  source.addEventListener("error", async (event) => {
    if (!event.data) return;
    closeStream();
    state.live = "";
    state.tools = [];
    await loadDetail();
    await loadSessions();
  });
}

async function sendMessage(event) {
  event.preventDefault();
  const content = input.value.trim();
  if (!content || !canSend()) return;
  state.sending = true;
  renderComposer();
  try {
    const data = await api(`/api/sessions/${state.currentId}/messages`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ content }),
    });
    input.value = "";
    state.session = { ...(state.session || {}), status: "running", current_run_id: data.run_id };
    await loadDetail();
    subscribe(data.run_id);
    loadSessions();
  } catch (error) {
    showBanner(error.message);
  } finally {
    state.sending = false;
    renderComposer();
  }
}

async function cancelRun() {
  if (!state.currentId) return;
  await api(`/api/sessions/${state.currentId}/cancel`, { method: "POST" });
}

async function applyTask(task) {
  if (!state.currentId) await createSession();
  if (task.load_materials) {
    await api(`/api/sessions/${state.currentId}/examples`, { method: "POST" });
    await loadFiles();
  }
  input.value = task.prompt;
  input.focus();
}

async function uploadFiles(fileListLike) {
  if (!state.currentId) return;
  for (const file of fileListLike) {
    const body = new FormData();
    body.append("file", file, file.name);
    try {
      await api(`/api/sessions/${state.currentId}/files`, { method: "POST", body });
    } catch (error) {
      showBanner(`${file.name}：${error.message}`);
    }
  }
  await loadFiles();
}

async function openPreview(path) {
  state.previewPath = path;
  renderFiles();
  const data = await api(`/api/sessions/${state.currentId}/files/content?path=${encodeURIComponent(path)}`);
  preview.hidden = false;
  previewName.textContent = path;
  downloadLink.href = `/api/sessions/${state.currentId}/files/content?path=${encodeURIComponent(path)}&download=1`;
  previewBody.textContent = data.binary ? "这是二进制文件，请下载后查看。" : data.content;
}

document.querySelector("#new-session").addEventListener("click", createSession);
document.querySelector("#composer").addEventListener("submit", sendMessage);
cancelButton.addEventListener("click", cancelRun);
uploadButton.addEventListener("click", () => uploadInput.click());
uploadInput.addEventListener("change", () => {
  uploadFiles(uploadInput.files);
  uploadInput.value = "";
});
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendButton.click();
  }
});
filesPane.addEventListener("dragover", (event) => {
  event.preventDefault();
  filesPane.classList.add("drag");
});
filesPane.addEventListener("dragleave", () => filesPane.classList.remove("drag"));
filesPane.addEventListener("drop", (event) => {
  event.preventDefault();
  filesPane.classList.remove("drag");
  if (event.dataTransfer.files.length) uploadFiles(event.dataTransfer.files);
});

async function boot() {
  const examples = await api("/api/examples");
  state.tasks = examples.tasks || [];
  renderTasks();
  await loadHealth();
  await loadSessions();
  if (state.currentId && state.sessions.some((item) => item.id === state.currentId)) {
    await loadDetail();
  } else {
    state.currentId = state.sessions[0] ? state.sessions[0].id : null;
    if (state.currentId) await selectSession(state.currentId);
    else render();
  }
  setInterval(() => {
    loadHealth().catch(() => {});
    loadSessions().catch(() => {});
    if (state.session && state.session.status === "running") loadFiles().catch(() => {});
  }, 3000);
}

boot().catch((error) => {
  healthEl.textContent = error.message;
  healthEl.classList.add("bad");
});
