"use strict";

const $ = id => document.getElementById(id);
const input = $("prompt");
const timeline = $("timeline");
const connection = $("connection");
const active = task => task.status === "queued" || task.status === "running";
const states = {queued: "等待中", running: "进行中", done: "已完成", failed: "未完成", cancelled: "已取消"};
const stages = {plan: "规划", work: "执行", review: "验收", system: "状态"};
const bridges = {demo: "本地演示", connected: "桥接在线", offline: "桥接离线", unconfigured: "未配置桥接"};
const narrow = matchMedia("(max-width: 760px)");
const drafts = {chat: "", delegate: ""};
let state = null, route = "chat", filter = "all", online = false, sending = false;
let scrollNext = true, requestSerial = 0, pollTimer;

function element(tag, cls, value) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (value !== undefined) node.textContent = value;
  return node;
}

function timestamp(iso) {
  const node = element("time");
  const date = new Date(iso);
  if (Number.isFinite(date.getTime())) {
    const options = {hour: "2-digit", minute: "2-digit", hour12: false};
    if (date.toDateString() !== new Date().toDateString()) {
      Object.assign(options, {month:"numeric", day:"numeric"});
    }
    node.textContent = date.toLocaleString("zh-CN", options);
    node.dateTime = iso;
    node.title = date.toLocaleString("zh-CN");
  }
  return node;
}

async function api(path, body) {
  const options = {headers: {"X-Conductor": "1"}, cache: "no-store"};
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch("/api/" + path, {...options, signal: controller.signal});
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || "请求失败（" + response.status + "）");
    }
    if (!body) return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

function showError(text) {
  $("error").textContent = text;
  $("error").hidden = !text;
}

function updateControls() {
  const delegate = route === "delegate";
  const disabled = !online || state?.bridge === "unconfigured";
  const sharing = state?.share_results ? "报告前 2000 字符会发给 Dot" : "完整报告保存在本地";
  $("chat").setAttribute("aria-pressed", !delegate);
  $("delegate").setAttribute("aria-pressed", delegate);
  input.placeholder = delegate ? "描述目标、约束和验收标准…" : "给 Dot 发消息…";
  $("send").disabled = disabled || sending || !input.value.trim();
  $("send").setAttribute("aria-label", delegate ? "提交委派" : "发送消息");
  $("send").title = $("send").getAttribute("aria-label") + " (Enter)";
  let hint = "";
  if (!online) hint = state ? "本地服务已断开，正在重连…" : "正在连接本地服务…";
  else if (state.bridge === "unconfigured") hint = "请先在本地服务配置 dots-bridge，再重启应用。";
  else if (state.mode === "demo") hint = "演示模式 · 所有回复和执行过程均为本地模拟";
  else if (delegate) hint = "Dot 补充背景，编排者负责只读分析 · " + sharing;
  else hint = "对话发送给 Dot · 切换到「委派」可提交后台任务";
  if ($("hint").textContent !== hint) $("hint").textContent = hint;
  $("guide-mode").textContent = state?.mode === "live"
    ? "真实模式下，委派目标先发送给 Dot 补充背景，再由编排者调用模型进行只读分析。" +
      (state.share_results ? "已启用 --share-results，报告前 2000 字符会发送给 Dot。" : "结果保存在本地。仅在启动时启用 --share-results 才会把报告前 2000 字符发送给 Dot。")
    : "演示模式仅模拟对话和委派，数据保存在本地，不会调用真实模型。";
}

function selectRoute(key) {
  drafts[route] = input.value;
  route = key;
  input.value = drafts[route];
  updateControls();
  input.focus();
}

function showTasks(open) {
  document.body.classList.toggle("show-tasks", open);
  $("mobile-tasks").setAttribute("aria-expanded", open);
  if (open) $("close-tasks").focus();
  else input.focus();
}

function showLatest() {
  timeline.scrollTop = timeline.scrollHeight;
  $("latest").hidden = true;
}

function renderMessages() {
  const list = $("messages");
  const nearEnd = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 70;
  const ids = new Set(state.messages.map(m => String(m.id)));
  const existing = new Set();
  for (const node of Array.from(list.children)) {
    if (!ids.has(node.dataset.id)) node.remove();
    else existing.add(node.dataset.id);
  }
  $("welcome").hidden = state.messages.length > 0;
  let appended = false;
  for (const message of state.messages) {
    if (existing.has(String(message.id))) continue;
    const row = element("article", "message " + message.role);
    row.dataset.id = message.id;
    if (message.role === "dot") {
      const name = element("div", "bubble-name");
      const icon = element("img");
      icon.src = "/icon.svg";
      icon.alt = "";
      name.append(icon, "Dot", timestamp(message.time));
      row.append(name);
    }
    row.append(element("p", "", message.text));
    if (message.role === "user") row.append(timestamp(message.time));
    list.append(row);
    appended = true;
  }
  if (scrollNext || (appended && nearEnd)) showLatest();
  else if (appended) $("latest").hidden = false;
  scrollNext = false;
}

async function cancelTask(id, button) {
  button.disabled = true;
  try {
    await api("cancel", {id});
    showError("");
    refresh();
  } catch (error) {
    button.disabled = false;
    showError("取消未确认，请查看任务状态。" + error.message);
  }
}

// Preserve each disclosure and the reader's scroll position across polls.
const cards = new Map();
function renderTasks() {
  const current = state.tasks.filter(active).length;
  $("count").textContent = state.tasks.length;
  $("active-count").textContent = current || "";
  let previous = null, visible = 0;
  const seen = new Set();
  for (const task of state.tasks) {
    seen.add(task.id);
    let card = cards.get(task.id);
    if (!card) {
      const box = element("details");
      box.open = active(task) && previous === null;
      const head = element("summary");
      const meta = element("div", "meta");
      const badge = element("span", "state");
      meta.append(badge, timestamp(task.time));
      head.append(meta, element("strong", "", task.title));
      const detail = element("div", "detail");
      box.append(head, detail);
      $("cards").insertBefore(box, previous ? previous.nextSibling : $("cards").firstChild);
      card = {box, detail, badge, events: 0, status: null};
      cards.set(task.id, card);
    }
    const {box, badge, detail} = card;
    previous = box;
    box.hidden = filter !== "all" && (filter === "active") !== active(task);
    if (!box.hidden) visible++;
    if (card.status === task.status && card.events === task.events.length) continue;
    box.className = "task " + task.status;
    badge.textContent = states[task.status] || task.status;
    for (const item of task.events.slice(card.events)) {
      const step = element("div", "step");
      const title = element("h3", "", stages[item.stage] || item.stage);
      title.append(timestamp(item.time));
      step.append(title, element("p", "", item.text));
      detail.insertBefore(step, card.cancel || null);
    }
    card.status = task.status;
    card.events = task.events.length;
    if (active(task)) {
      if (!card.cancel) {
        card.cancel = element("button", "cancel", "取消任务");
        card.cancel.onclick = () => cancelTask(task.id, card.cancel);
        detail.append(card.cancel);
      }
    } else {
      card.cancel?.remove();
      card.cancel = null;
      if (task.result) {
        const result = element("div", "result");
        result.append(element("h3", "", task.status === "done" ? "执行报告" : "任务说明"),
                      element("p", "", task.result));
        detail.append(result);
      }
    }
  }
  for (const [id, card] of cards) {
    if (!seen.has(id)) {
      card.box.remove();
      cards.delete(id);
    }
  }
  $("empty").hidden = visible > 0;
  $("empty").querySelector("h3").textContent =
    {all:"暂无后台任务", active:"暂无进行中的任务", past:"暂无已结束的任务"}[filter];
  $("empty").querySelector("p").hidden = filter !== "all";
}

function changeFilter(value) {
  filter = value;
  for (const button of document.querySelectorAll("[data-filter]")) {
    button.setAttribute("aria-pressed", button.dataset.filter === filter);
  }
  if (state) renderTasks();
  $("task-stream").scrollTop = 0;
}

async function refresh() {
  clearTimeout(pollTimer);
  const serial = ++requestSerial;
  try {
    const next = await api("state");
    if (serial !== requestSerial) return;
    online = true;
    state = next;
    connection.className = state.bridge;
    const label = bridges[state.bridge] || "连接未知";
    if (connection.textContent !== label) connection.textContent = label;
    renderMessages();
    renderTasks();
  } catch {
    if (serial !== requestSerial) return;
    online = false;
    connection.className = "offline";
    connection.textContent = "服务断开";
  } finally {
    if (serial === requestSerial) {
      updateControls();
      pollTimer = setTimeout(refresh, online ? 900 : 2200);
    }
  }
}

$("composer").onsubmit = async event => {
  event.preventDefault();
  if ($("send").disabled) return;
  const destination = route, text = input.value;
  sending = true;
  updateControls();
  showError("");
  try {
    await api(destination === "chat" ? "chat" : "goals", {text});
    if (route === destination && input.value === text) {
      input.value = "";
      selectRoute("chat");
    } else if (drafts[destination] === text) drafts[destination] = "";
    if (destination === "delegate") changeFilter("all");
    scrollNext = true;
    refresh();
  } catch (error) {
    showError("发送未确认，请先核对记录。" + error.message);
  } finally {
    sending = false;
    updateControls();
  }
};

input.oninput = updateControls;
input.onkeydown = event => {
  if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229 && !event.shiftKey) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
};
$("chat").onclick = () => selectRoute("chat");
$("delegate").onclick = () => selectRoute("delegate");
for (const button of document.querySelectorAll("[data-example]")) {
  button.onclick = () => {
    selectRoute("delegate");
    input.value = button.dataset.example;
    updateControls();
  };
}
for (const button of document.querySelectorAll("[data-filter]")) {
  button.onclick = () => changeFilter(button.dataset.filter);
}
$("latest").onclick = showLatest;
timeline.onscroll = () => {
  if (timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 70) $("latest").hidden = true;
};
$("help").onclick = () => $("guide").showModal();
$("mobile-tasks").onclick = () => showTasks(!document.body.classList.contains("show-tasks"));
$("close-tasks").onclick = () => showTasks(false);
narrow.onchange = () => showTasks(false);
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !$("guide").open && document.body.classList.contains("show-tasks")) {
    showTasks(false);
  }
});
refresh();
