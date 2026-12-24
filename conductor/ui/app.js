"use strict";

const $ = id => document.getElementById(id);
const input = $("prompt");
const timeline = $("timeline");
const connection = $("connection");
const cancellable = task => task.status === "queued" || task.status === "running";
const active = task => cancellable(task) || task.status === "reporting";
const states = {queued: "等待中", running: "进行中", reporting: "等待 Dot 汇报",
  undelivered: "未收到汇报", done: "已完成", failed: "未完成", cancelled: "已取消"};
const stages = {plan: "接手", work: "执行", delegate: "分派", rework: "返工",
  review: "验收", delivery: "交付", system: "状态"};
const bridges = {demo: "本地演示", codex: "本地 Codex", connected: "桥接在线", offline: "桥接离线", unconfigured: "未配置桥接"};
const levels = {read: "只读", workspace: "仓库开发", full: "完全访问"};
const kinds = {assignment: "委派", report: "最终汇报", progress: "进度", goal: "背景",
  failure: "状态回复", push: "推送", chat: "回复"};
let repliesOnly = false, previousLevel, savingAccess = false, savingRemote = false;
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

// Keep replies inert. Render common report formatting as text nodes, never HTML or links.
function reportBody(text) {
  const body = element("p", "report-body");
  const parts = text.split(/(^```[^\n]*\n[\s\S]*?^```[ \t]*$)/gm);
  for (const [index, part] of parts.entries()) {
    if (index % 2) {
      body.append(element("code", "block", part.slice(part.indexOf("\n") + 1, part.lastIndexOf("```"))));
      continue;
    }
    let offset = 0;
    for (const token of part.matchAll(/^#{1,6} (.+)$|\*\*([^*\n]+)\*\*|`([^`\n]+)`|^[-*] /gm)) {
      body.append(part.slice(offset, token.index));
      if (token[1]) body.append(element("b", "heading", token[1]));
      else if (token[2]) body.append(element("b", "", token[2]));
      else if (token[3]) body.append(element("code", "", token[3]));
      else body.append("• ");
      offset = token.index + token[0].length;
    }
    body.append(part.slice(offset));
  }
  return body;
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
  const timeout = body?.action === "test" ? (body.test_mode === "full" ? 135000 : 75000) : 8000;
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch("/api/" + path, {...options, signal: controller.signal});
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.error || "请求失败（" + response.status + "）");
    }
    return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

function showError(text) {
  $("error").textContent = text;
  $("error").hidden = !text;
}

function configureCodex() {
  route = "delegate";
  $("chat").hidden = true;
  $("guide-chat").hidden = true;
  $("intro").textContent = "Codex 主 Agent 自主选择独立执行或分派子代理，并负责验收和返工。";
  $("guide-mode").textContent = "本地委派会调用已登录的 Codex CLI，消耗模型额度。主 Agent 自主分工、验收和返工。目标和相关文件内容可能发送给模型服务。未连接 Dot，报告仅保存在本机。";
}

function describeProfile(p) {
  const effort = p.effort === "auto" ? "默认推理" : p.effort;
  return (p.model || "默认模型") + " · " + effort + (p.context ? " · " + p.context.toLocaleString() + " tokens" : "");
}

function updateControls() {
  $("message-tools").hidden = state?.mode !== "live";
  $("access-bar").hidden = !state?.workspace;
  $("permissions").disabled = !online;
  $("profiles").disabled = !online || !state?.profiles;
  if (state?.profiles) {
    const {items, current} = state.profiles;
    const profile = items.find(p => p.id === current);
    $("profile-label").textContent = "模型 · " + profile.name;
    $("profiles").title = "模型与渠道 · " + describeProfile(profile);
  }
  if (state?.workspace) {
    $("access-label").textContent = "权限 · " + levels[state.permission];
    $("permissions").className = state.permission;
    $("workspace").textContent = state.workspace;
    $("workspace").title = "起始仓库 · " + state.workspace;
    if ($("access").open) updateAccess();
  }
  if (state?.remote) {
    const r = state.remote, stop = $("pause-remote");
    const active = r.expires * 1000 > Date.now();
    const issue = !online ? "服务断开" : state.bridge !== "connected" ? "桥接离线" :
      !r.https ? "HTTPS 离线" : !r.bound ? "等待绑定" : !active ? "订阅失效" : "";
    const label = issue || (r.paused ? "委派已暂停" : bridges.connected);
    connection.disabled = false;
    connection.title = "查看连接状态，暂停或恢复委派";
    connection.setAttribute("aria-haspopup", "dialog");
    connection.className = issue ? "offline" : r.paused ? "paused" : "connected";
    if (connection.textContent !== label) connection.textContent = label;
    $("remote-status").textContent = r.paused ? "已暂停" : issue || "已开启";
    $("remote-expiry").textContent = r.expires ? new Date(r.expires * 1000).toLocaleString("zh-CN") : "无有效订阅";
    stop.textContent = r.paused ? "恢复委派" : "暂停新委派";
    stop.disabled = !online || savingRemote;
  }
  const delegate = route === "delegate";
  const disabled = !online || state?.bridge === "unconfigured";
  const sharing = state?.share_results ? "Dot 汇报 · 向 Dot 发送报告前 2000 字符" : "报告仅保存在本地";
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
  else if (state.mode === "codex") hint = "Enter 直接委派给 Codex · 消耗模型额度 · 报告仅保存在本机";
  else if (delegate) hint = "Codex " + levels[state.permission] + " · " + sharing;
  else hint = "对话发送给 Dot · 切换到「委派」可提交后台任务";
  if ($("hint").textContent !== hint) $("hint").textContent = hint;
  if (state?.mode === "codex") return;
  $("guide-mode").textContent = state?.mode === "live"
    ? "Dot 负责对话和补充背景。Codex 主 Agent 自主决定分工、验收和返工。" +
      (state.share_results ? "验收后，目标和报告前 2000 字符会发送给 Dot，由它在对话中汇报。使用 --private-results 可关闭回传。" : "已关闭回传，报告仅保存在本地。")
    : "演示模式仅模拟对话和委派，数据保存在本地，不会调用真实模型。";
}

function selectedLevel() {
  return document.querySelector('input[name="level"]:checked').value;
}

function updateAccess() {
  const level = selectedLevel();
  const risk = level === "full" && previousLevel !== "full";
  $("risk").hidden = !risk;
  $("save-access").disabled = !online || savingAccess || previousLevel === level ||
    (risk && !$("confirm-full").checked);
  $("save-access").textContent = risk ? "启用完全访问" : "保存权限";
}

$("permissions").onclick = () => {
  previousLevel = state.permission;
  $("access-scope").textContent = state.remote
    ? "同时应用于本机新任务和已绑定的官方 Dot 自动委派。关闭窗口后仍然有效。"
    : "应用于此客户端在当前仓库提交的新委派。";
  for (const radio of document.querySelectorAll('input[name="level"]')) {
    radio.checked = radio.value === previousLevel;
  }
  $("confirm-full").checked = false;
  $("access-error").hidden = true;
  updateAccess();
  $("access").showModal();
};
$("levels").onchange = () => {
  $("confirm-full").checked = false;
  updateAccess();
};
$("confirm-full").onchange = updateAccess;
$("dismiss-access").onclick = () => $("access").close();
$("save-access").onclick = async () => {
  if ($("save-access").disabled) return;
  savingAccess = true;
  updateAccess();
  try {
    await api("permissions", {level: selectedLevel(), previous: previousLevel,
      confirm: $("confirm-full").checked ? "full" : ""});
    $("access").close();
    showError("");
    await refresh();
  } catch (error) {
    $("access-error").hidden = false;
    $("access-error").textContent = error.message;
  } finally {
    savingAccess = false;
    updateAccess();
  }
};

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
  $("welcome").hidden = repliesOnly || state.messages.length > 0;
  $("no-replies").hidden = !repliesOnly || state.messages.some(m => m.role === "dot" && m.kind !== "assignment");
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
      if (state.mode === "live") {
        name.append(element("span", "kind " + message.kind, kinds[message.kind] || "回复"));
      }
      row.classList.toggle("assignment", message.kind === "assignment");
      row.append(name);
    }
    row.append(message.role === "dot" && message.kind !== "assignment"
      ? reportBody(message.text) : element("p", "", message.text));
    if (message.role === "user") row.append(timestamp(message.time));
    list.append(row);
    if (!repliesOnly || (message.role === "dot" && message.kind !== "assignment")) appended = true;
  }
  if (scrollNext || (appended && nearEnd)) showLatest();
  else if (appended) $("latest").hidden = false;
  scrollNext = false;
}

function filterMessages(only) {
  repliesOnly = only;
  $("all-messages").setAttribute("aria-pressed", !only);
  $("dot-replies").setAttribute("aria-pressed", only);
  $("messages").classList.toggle("replies", only);
  scrollNext = true;
  renderMessages();
  if (only) {
    const replies = $("messages").querySelectorAll(".dot:not(.assignment)");
    replies[replies.length - 1]?.scrollIntoView({block: "start"});
  }
}
$("all-messages").onclick = () => filterMessages(false);
$("dot-replies").onclick = () => filterMessages(true);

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
      if (state.mode !== "demo") meta.append(element("span", "task-level", levels[task.permission]));
      head.append(meta, element("strong", "", task.title));
      if (task.profile) {
        const note = element("small", "task-profile", task.profile.name + " · " + describeProfile(task.profile));
        note.title = note.textContent;
        head.append(note);
      }
      const detail = element("div", "detail");
      box.append(head, detail);
      $("cards").insertBefore(box, previous ? previous.nextSibling : $("cards").firstChild);
      card = {box, detail, badge, events: 0, status: null, result: null};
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
      if (item.stage === "delivery" && item.text.startsWith("Dot 最终汇报\n")) {
        const report = element("div", "result dot-report");
        report.append(element("h3", "", "Dot 最终汇报"), reportBody(item.text.slice("Dot 最终汇报\n".length)));
        detail.prepend(report);
        continue;
      }
      const step = element("div", "step");
      const title = element("h3", "", stages[item.stage] || item.stage);
      title.append(timestamp(item.time));
      step.append(title, element("p", "", item.text));
      detail.insertBefore(step, card.cancel || card.result || null);
    }
    card.status = task.status;
    card.events = task.events.length;
    if (cancellable(task)) {
      if (!card.cancel) {
        card.cancel = element("button", "cancel", "取消任务");
        card.cancel.onclick = () => cancelTask(task.id, card.cancel);
        detail.append(card.cancel);
      }
    } else {
      card.cancel?.remove();
      card.cancel = null;
      if (task.result && !card.result) {
        const result = element("div", "result");
        const report = ["reporting", "undelivered", "done"].includes(task.status);
        result.append(element("h3", "", report ? "本地执行报告" : "任务说明"),
                      report ? reportBody(task.result) : element("p", "", task.result));
        card.result = result;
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
    if (!state && next.mode === "codex") configureCodex();
    state = next;
    if (!state.remote) {
      connection.className = state.bridge;
      const label = bridges[state.bridge] || "连接未知";
      if (connection.textContent !== label) connection.textContent = label;
    }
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

connection.onclick = () => {
  if (!state?.remote) return;
  $("remote-error").hidden = true;
  $("remote").showModal();
};

$("pause-remote").onclick = async () => {
  savingRemote = true;
  $("pause-remote").disabled = true;
  $("remote-error").hidden = true;
  try {
    await api("delegation", {action: state.remote.paused ? "resume" : "pause"});
    await refresh();
  } catch (error) {
    $("remote-error").hidden = false;
    $("remote-error").textContent = error.message;
  } finally {
    savingRemote = false;
    updateControls();
  }
};

$("composer").onsubmit = async event => {
  event.preventDefault();
  if ($("send").disabled) return;
  const destination = route, text = input.value;
  sending = true;
  updateControls();
  showError("");
  try {
    await api(destination === "chat" ? "chat" : "goals",
      {text, permission: state.permission, revision: state.profiles?.revision || "initial"});
    if (repliesOnly) filterMessages(false);
    if (route === destination && input.value === text) {
      input.value = "";
      selectRoute(state.mode === "codex" ? "delegate" : "chat");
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
  if (event.key === "Escape" && !document.querySelector("dialog[open]") && document.body.classList.contains("show-tasks")) {
    showTasks(false);
  }
});
refresh();
