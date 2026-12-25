"use strict";

const $ = id => document.getElementById(id);
const input = $("prompt");
const timeline = $("timeline");
const connection = $("connection");
const shortSession = id => id.replace(/^local-/, "").slice(0, 8);
let resumeTask = null;
const cancellable = task => ["waiting", "queued", "running"].includes(task.status);
const active = task => cancellable(task) || task.status === "reporting";
const states = {waiting: "等待 Dot 启动", queued: "等待中", running: "进行中", reporting: "等待 Dot 汇报",
  undelivered: "未收到汇报", done: "已完成", failed: "未完成", cancelled: "已取消"};
const outcomeLabels = {partial: "部分完成", blocked: "受阻", failed: "执行失败",
  error: "执行异常", unverified: "未能核实", invalid: "报告格式异常", cancelled: "已取消"};
const taskLabel = task => task.outcome === "answered" && task.status === "done" ? "已回复" :
  outcomeLabels[task.outcome] || states[task.status] || task.status;
const codexLabel = task => task.direct ? "Codex 直聊" : ({standard: "普通 Codex", orchestrated: "编排 Codex"}[task.codex_mode] || "");
const taskClass = task => ["partial", "blocked"].includes(task.outcome) ? task.outcome : task.status;
const stages = {plan: "接手", work: "执行", approval: "自动审核", delegate: "分派", rework: "返工",
  review: "验收", delivery: "交付", system: "状态", steer: "追加指令"};
const bridges = {demo: "本地演示", codex: "本地 Codex", connected: "桥接在线", offline: "桥接离线", unconfigured: "未配置桥接"};
const levels = {read: "只读", workspace: "仓库开发", full: "完全访问"};
const kinds = {acknowledgement: "已接单", report: "最终汇报", progress: "进度",
  failure: "结果汇报", push: "推送", chat: "回复", slack: "Slack"};
let previousLevel, savingAccess = false, savingRemote = false;
const narrow = matchMedia("(max-width: 760px)");
const drafts = {chat: "", delegate: ""};
let state = null, route = "chat", filter = "all", online = false, sending = false;
let scrollNext = true, followingLatest = true, requestSerial = 0, pollTimer, stateRequest;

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
    for (const line of part.split("\n")) {
      const bullet = /^[-*] /.test(line);
      const heading = /^#{1,6} /.test(line);
      const row = element("span", bullet ? "bullet" : heading ? "heading" : "");
      const content = line.replace(/^(?:[-*]|#{1,6}) /, "");
      let offset = 0;
      for (const token of content.matchAll(/\*\*([^*]+)\*\*|`([^`]+)`/g)) {
        row.append(content.slice(offset, token.index),
                   token[1] ? element("b", "", token[1]) : element("code", "", token[2]));
        offset = token.index + token[0].length;
      }
      row.append(content.slice(offset));
      body.append(row);
    }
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

async function api(path, body, waitRevision) {
  const options = {headers: {"X-Conductor": "1"}, cache: "no-store"};
  // The avatar stays in memory between polls, even on a long-running desktop.
  if (path === "state" && state?.appearance_revision) {
    options.headers["X-Appearance-Revision"] = state.appearance_revision;
  }
  if (path === "state" && waitRevision != null) {
    options.headers["X-Wait-Revision"] = String(waitRevision);
  }
  if (path === "state" && selectedSessionKey) {
    options.headers["X-Conductor-Session"] = selectedSessionKey;
  }
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const controller = new AbortController();
  if (path === "state") {
    stateRequest?.abort();
    stateRequest = controller;
  }
  const timeout = path === "steer" ? 15000 : path === "slack" ? 35000 :
    body?.action === "test" ? (body.test_mode === "full" ? 135000 : 75000) : 8000;
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetch("/api/" + path, {...options, signal: controller.signal});
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw Object.assign(new Error(error.error || "请求失败（" + response.status + "）"), {status: response.status});
    }
    const data = await response.json();
    // A newly opened panel can still be served by a worker finishing older tasks.
    if (path === "state" || path === "messages") {
      data.messages = data.messages.filter(m => !(m.role === "dot" && m.kind === "goal"));
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function showError(text) {
  $("error").textContent = text;
  $("error").hidden = !text;
}

const renameDialog = $("rename-dialog"), renameInput = $("rename-input");
let renameTarget = null, savingTitle = false;

function updateRenameForm() {
  if (!renameTarget) return;
  const value = renameInput.value.trim();
  const length = Array.from(value).length;
  $("rename-count").textContent = length + " / 80";
  $("rename-count").classList.toggle("over-limit", length > 80);
  renameInput.setAttribute("aria-invalid", String(length > 80));
  $("rename-save").disabled = savingTitle || !length || length > 80 || value === renameTarget.custom;
  $("rename-reset").hidden = !renameTarget.custom;
  for (const id of ["rename-reset", "rename-close", "rename-cancel", "rename-input"]) {
    $(id).disabled = savingTitle;
  }
}

function renameSession(task, triggerButton) {
  if (savingTitle || !task.session_key) return;
  // Pin the session when opening. Polling may change the sidebar order while editing.
  renameTarget = {key: task.session_key, custom: task.session_custom_title || "", triggerButton};
  renameInput.value = renameTarget.custom;
  renameInput.placeholder = task.session_default_title || task.session_title;
  $("rename-reset").title = "恢复为「" + renameInput.placeholder + "」";
  $("rename-error").hidden = true;
  updateRenameForm();
  renameDialog.showModal();
  renameInput.select();
}

async function saveSessionTitle(title) {
  if (!renameTarget || savingTitle) return;
  savingTitle = true;
  updateRenameForm();
  try {
    const result = await api("session-title", {session_key: renameTarget.key, title});
    if (resumeTask?.session_key === renameTarget.key) resumeTask.session_title = result.session_title;
    await refresh();
    renameDialog.close();
  } catch (error) {
    $("rename-error").textContent = error.message;
    $("rename-error").hidden = false;
  } finally {
    savingTitle = false;
    updateRenameForm();
    if (renameDialog.open) renameInput.focus();
  }
}

renameInput.oninput = () => {
  $("rename-error").hidden = true;
  updateRenameForm();
};
$("rename-form").onsubmit = event => {
  event.preventDefault();
  if (!$("rename-save").disabled) saveSessionTitle(renameInput.value.trim());
};
$("rename-reset").onclick = () => saveSessionTitle("");
$("rename-cancel").onclick = $("rename-close").onclick = () => renameDialog.close();
renameDialog.oncancel = event => { if (savingTitle) event.preventDefault(); };
renameDialog.onclose = () => {
  renameTarget?.triggerButton?.focus({preventScroll: true});
  renameTarget = null;
};

function configureCodex() {
  route = "delegate";
  $("guide-chat").hidden = true;
  $("intro").textContent = "Codex 主 Agent 自主选择独立执行或分派子代理，并负责验收和返工。";
  $("guide-mode").textContent = "本地委派会调用已登录的 Codex CLI，消耗模型额度。主 Agent 自主分工、验收和返工。目标和相关文件内容可能发送给模型服务。未连接 Dot，报告仅保存在本机。";
}

function describeProfile(p) {
  const effort = p.effort === "auto" ? "默认推理" : p.effort;
  return (p.model || "默认模型") + " · " + effort + (p.context ? " · " + p.context.toLocaleString() + " tokens" : "") +
    (p.memory ? " · 记忆读写" : "");
}

function composeFollowup(task) {
  if (sending || !state.tasks.some(t => t.id === task.id && t.can_steer)) return;
  resumeTask = {...task, steerOnly: true};
  showError("");
  updateControls();
  showTasks(false);
}

function updateControls() {
  const delegate = route === "delegate";
  const follow = resumeTask;
  const direct = follow?.steerOnly;
  const unavailable = direct && !state.tasks.some(t => t.id === follow.id && t.can_steer);
  $("resume-bar").hidden = !follow;
  $("new-session").disabled = sending;
  $("resume-direct").hidden = !follow?.session_key || !!direct;
  $("resume-direct").disabled = sending || !online;
  if (follow) $("resume-target").textContent = (direct ? "直达 Codex · 任务 " + follow.id.slice(0, 8) :
    "继续 · " + shortSession(follow.session_id)) + " · " + (follow.session_title || follow.title);
  $("project").hidden = !state?.workspace;
  $("access-bar").hidden = !state?.workspace;
  $("history").hidden = !state?.remote;
  $("history").disabled = !online || sending || !!direct;
  $("permissions").disabled = !online;
  $("profiles").disabled = !online || !state?.profiles || !!follow;
  if (state?.profiles) {
    const {items, current} = state.profiles;
    const profile = follow ? follow.profile : items.find(p => p.id === current);
    $("profile-label").textContent = profile.name;
    $("profiles").setAttribute("aria-label", "模型 · " + profile.name);
    $("profiles").title = "模型与渠道 · " + describeProfile(profile);
  }
  if (state?.workspace) {
    $("access-label").textContent = levels[state.permission];
    $("permissions").setAttribute("aria-label", "权限 · " + levels[state.permission]);
    $("permissions").className = state.permission;
    const cwd = follow?.workspace || state.workspace;
    $("workspace").textContent = cwd.split(/[\\/]/).filter(Boolean).pop() || cwd;
    $("project").title = "工作目录 · " + cwd;
    if ($("access").open) updateAccess();
  }
  if (state?.remote) {
    const r = state.remote, stop = $("pause-remote");
    const active = r.expires * 1000 > Date.now();
    const checking = r.https_failures === 1 ? "复查中" : r.https == null ? "检测中" : "";
    const https = checking || (r.https ? "在线" : "离线");
    const issue = !online ? "服务断开" : state.bridge !== "connected" ? "桥接离线" :
      r.https === false ? "HTTPS 离线" : !r.bound ? "等待绑定" : !active ? "订阅失效" : "";
    const slack = r.slack?.active;
    const bridgeLabel = issue || (r.paused ? "委派已暂停" : checking ? "HTTPS " + checking : bridges.connected);
    const label = slack ? (r.slack.problem ? "Slack 异常" : "Slack") + " · " + bridgeLabel : bridgeLabel;
    renderTransport(r.slack);
    connection.disabled = false;
    connection.title = "查看连接状态，暂停或恢复委派";
    connection.setAttribute("aria-haspopup", "dialog");
    connection.className = issue || (slack && r.slack.problem) ? "offline" : r.paused ? "paused" : checking ? "checking" : "connected";
    if (connection.textContent !== label) connection.textContent = label;
    $("worker-count").textContent = r.workers ? r.workers + " 项，超出后排队 · 不限每小时接单数" : "请更新本机服务";
    $("remote-status").textContent = r.paused ? "已暂停" : issue || "已开启";
    $("remote-https").textContent = online ? https : "未知";
    $("remote-check").textContent = r.https_checked_at ?
      new Date(r.https_checked_at * 1000).toLocaleString("zh-CN") : "等待首次检测";
    const last = r.last_response;
    const seconds = ms => (ms / 1000).toFixed(2) + " 秒";
    $("remote-receipt").textContent = last ? seconds(last.receipt_ms) : "暂无记录";
    $("remote-response").textContent = last ?
      ({start: "启动委派 ", steer: "追加指令 "}[last.action] || "回复 ") + seconds(last.response_ms) : "暂无记录";
    $("remote-expiry").textContent = r.expires ? new Date(r.expires * 1000).toLocaleString("zh-CN") : "无有效订阅";
    stop.textContent = r.paused ? "恢复委派" : "暂停新委派";
    stop.disabled = !online || savingRemote;
  }
  const disabled = !online || state?.bridge === "unconfigured";
  const sharing = state?.share_results ? "Dot 汇报 · 回传完整报告" : "报告仅保存在本地";
  $("chat").setAttribute("aria-pressed", !delegate);
  $("delegate").setAttribute("aria-pressed", delegate);
  input.placeholder = direct ? "直接向正在执行的 Codex 补充要求…" :
    follow ? "告诉 Dot，这个会话接下来要做什么…" :
    state?.remote ? "问 Dot，或让它帮你处理任务…" : delegate ? "描述目标、约束和验收标准…" : "给 Dot 发消息…";
  $("send").disabled = disabled || sending || unavailable || !input.value.trim();
  $("send").setAttribute("aria-label", direct ? "发送补充指令" : delegate ? "提交委派" : "发送消息");
  $("send").title = $("send").getAttribute("aria-label") + " (Enter)";
  let hint = "";
  if (!online) hint = state ? "本地服务已断开，正在重连…" : "正在连接本地服务…";
  else if (direct) hint = sending ? "正在确认 Codex 是否收到指令…" : unavailable ?
    "当前任务已结束或暂不可追加。草稿已保留，取消指定可返回对话。" :
    "直接发给本轮 Codex，不经过 Dot，不新建任务";
  else if (state.bridge === "unconfigured") hint = "请先在本地服务配置 dots-bridge，再重启应用。";
  else if (state.mode === "demo") hint = "演示模式 · 所有回复和执行过程均为本地模拟";
  else if (state.mode === "codex") hint = "Enter 直接委派给 Codex · 消耗模型额度 · 报告仅保存在本机";
  else if (state.remote?.paused) hint = "委派已暂停，仍可向 Dot 提问";
  else if (delegate) hint = "Codex " + levels[state.permission] + " · " + sharing;
  if ($("hint").textContent !== hint) $("hint").textContent = hint;
  if (state?.mode === "codex") return;
  $("guide-mode").textContent = state?.mode === "live"
    ? (state.remote ? "Dot 优先用已有信息和自己的工具回答。需要本机执行、核实原会话或明确要求时，可按当前权限调用 Codex，可能消耗模型额度。续聊沿用原模型。点右上角的连接状态可暂停委派。" :
        "Dot 负责对话和补充背景。") + (state.remote ?
        "普通 Codex 直接执行并回复，编排 Codex 可分工、验收和返工。可在消息中指定模式。" :
        "Codex 主 Agent 自主决定分工、验收和返工。") +
      (state.share_results ? "无论是否通过验收，都会把目标、完整结果、验收依据和返工记录交给 Dot 汇报。请勿在任务中包含凭据。" : "已关闭回传，报告仅保存在本地。")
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
  if (state?.remote) {
    updateControls();
    input.focus();
    return;
  }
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
  followingLatest = true;
  timeline.scrollTop = timeline.scrollHeight;
  $("latest").hidden = true;
}

const messages = $("messages");
let hasOlder = false, loadingOlder = false, loadedMessages = false;

function avatarNode() {
  const img = element("img", "dot-avatar");
  img.src = dotAvatar();
  img.alt = "";
  return img;
}

function waitingRow(id) {
  const row = element("div", "dot-pending");
  const bubble = element("div", "typing-bubble");
  const dots = element("span", "typing-dots");
  dots.setAttribute("aria-hidden", "true");
  dots.append(element("i"), element("i"), element("i"));
  const label = element("span", "typing-label");
  label.setAttribute("role", "status");
  bubble.append(dots, label);
  row.append(avatarNode(), bubble);
  if (id) {
    const cancel = element("button", "stop-wait", "取消");
    cancel.type = "button";
    cancel.title = "停止等待并阻止后续启动，已发出的消息无法撤回";
    cancel.onclick = () => cancelTask(id, cancel);
    row.append(cancel);
  }
  return row;
}

function waitingText(row, text) {
  const label = row.querySelector(".typing-label");
  if (label.textContent !== text) label.textContent = text;
}

function renderWaiting() {
  const waiting = state.remote?.waiting || {};
  for (const badge of messages.querySelectorAll(".dot-pending")) {
    if (!Object.hasOwn(waiting, badge.parentElement.dataset.id)) badge.remove();
  }
  for (const [id, sent] of Object.entries(waiting)) {
    const row = messages.querySelector('[data-id="' + CSS.escape(id) + '"]');
    if (!row) continue;
    let badge = row.querySelector(".dot-pending");
    if (!badge) {
      badge = waitingRow(id);
      row.append(badge);
    }
    const minutes = Math.floor((Date.now() / 1000 - sent) / 60);
    const received = state.remote.accepted?.includes(id);
    const sentBySlack = state.remote.slack?.sent.includes(id);
    const label = sentBySlack ? (minutes > 0 ? "Slack 尚无回复，可取消等待后切回 MCP" : "Slack 已发送，等待 Dot 回复") :
      received ? "平台已收件，等待 Dot 回复" : "等待 Dot 回复";
    waitingText(badge, !sent ? "正在发送给 Dot" :
      minutes > 0 ? label + " · " + minutes + " 分钟" : label);
  }
  // Waiting for the final report is not cancellable. Keep this out of the
  // paginated log so it never replaces an actual message as the history cursor.
  const reports = state.tasks.filter(task => task.awaiting_report || task.status === "reporting").length;
  let delivery = $("report-pending");
  if (reports) {
    if (!delivery) {
      delivery = waitingRow();
      delivery.id = "report-pending";
      messages.after(delivery);
    }
    waitingText(delivery, reports === 1 ? "等待 Dot 汇报" : "等待 Dot 汇报 " + reports + " 项任务");
  } else {
    delivery?.remove();
  }
}


function messageRow(message) {
  if (message.kind === "local_report" && message.role === "system") {
    const result = element("details", "message local-report");
    result.dataset.id = message.id;
    const head = element("summary");
    const preview = element("span", "local-preview", message.text.replace(/\s+/g, " ").slice(0, 220));
    const label = outcomeLabels[message.outcome];
    if (label) result.classList.add("incomplete", message.outcome);
    const heading = message.outcome === "answered" ? "普通 Codex 回复" : label || "本地验收通过";
    head.append(element("b", "", heading), element("span", "", message.task_id?.slice(0, 8)),
      timestamp(message.time), preview);
    head.title = message.title || "查看本地报告";
    result.append(head, reportBody(message.text));
    return result;
  }
  if (message.role === "dot" && message.kind === "assignment") {
    const task = element("details", "message system assignment");
    task.dataset.id = message.id;
    const summary = element("summary", "", "来自 Dot 的委派");
    summary.append(timestamp(message.time));
    task.append(summary, element("p", "", message.text));
    return task;
  }
  const row = element("article", "message " + message.role);
  row.dataset.id = message.id;
  if (message.role === "dot") {
    const name = element("div", "bubble-name");
    name.append(avatarNode(), "Dot");
    if (state.mode === "live" && message.kind !== "chat") {
      name.append(element("span", "kind " + message.kind, kinds[message.kind] || "回复"));
    }
    name.append(timestamp(message.time));
    row.append(name);
  }
  if (message.kind === "steer") row.append(element("span", "kind", "补充给 Codex"));
  row.append(message.role === "dot" ? reportBody(message.text) : element("p", "", message.text));
  if (message.role === "user") row.append(timestamp(message.time));
  return row;
}

function renderMessages() {
  const latest = messages.lastElementChild?.dataset.id;
  const rows = state.messages;
  $("welcome").hidden = rows.length > 0;
  // Keep already loaded pages when the latest 300 messages roll forward.
  const start = latest ? rows.findIndex(m => String(m.id) === latest) + 1 : 0;
  if (!start) {
    messages.replaceChildren();
    hasOlder = state.has_older;
  }
  const appended = start < rows.length;
  if (appended) {
    const additions = rows.slice(start).map(messageRow);
    // Animate only live arrivals. Opening the app and paging back should feel still.
    if (loadedMessages && (!latest || start)) {
      for (const row of additions.slice(-4)) row.classList.add("arriving");
    }
    messages.append(...additions);
  }
  loadedMessages = true;
  const oldHeight = timeline.scrollHeight;
  renderWaiting();
  if (scrollNext || (followingLatest && (appended || oldHeight !== timeline.scrollHeight))) showLatest();
  else if (appended) $("latest").hidden = false;
  scrollNext = false;
}

async function loadOlder() {
  const first = messages.firstElementChild;
  if (!first || !hasOlder || loadingOlder) return;
  loadingOlder = true;
  const warning = "未能加载更早的消息，请重新向上滚动重试。";
  try {
    const page = await api("messages", {before: first.dataset.id});
    if (first !== messages.firstElementChild) return;
    if ($("error").textContent === warning) showError("");
    const top = first.getBoundingClientRect().top;
    messages.prepend(...page.messages.map(messageRow));
    renderWaiting();
    timeline.scrollTop += first.getBoundingClientRect().top - top;
    hasOlder = page.has_older;
  } catch {
    showError(warning);
  } finally {
    loadingOlder = false;
  }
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

// Keep list entries and open rounds mounted across state refreshes.
const cards = new Map(), taskGroups = new Map(), sessionRows = new Map();
const roundStages = {waiting: "待启动", queued: "排队中", running: "执行中", reporting: "待汇报"};
const sessionKey = task => task.session_key || task.id;
const sessionTitle = task => task.session_title || task.title || "未命名会话";
let selectedSessionKey = "", taskListScroll = 0;

function taskText(node, value) {
  if (node.textContent !== String(value)) node.textContent = value;
}

// insertBefore on an already positioned node would disturb focus and scroll anchoring.
function placeTask(group, box) {
  const before = group.last ? group.last.nextSibling : group.box.firstChild;
  if (box !== before) group.box.insertBefore(box, before);
  group.last = box;
}

function makeProjectGroup() {
  const box = element("section", "task-project"), head = element("h3", "group-heading");
  const name = element("span", "group-name"), count = element("span", "group-count");
  head.append($("project").querySelector("svg").cloneNode(true), name, count);
  box.append(head);
  return {box, head, name, count};
}

function makeSessionRow() {
  const box = element("div"), link = element("button", "session-link");
  const title = element("strong", "session-label"), meta = element("span", "session-meta");
  const badge = element("span", "state"), rounds = element("span");
  const edit = $("session-rename").cloneNode(true);
  edit.removeAttribute("id");
  link.type = "button";
  meta.append(badge, rounds);
  link.append(title, meta);
  box.append(link, edit);
  const row = {box, link, title, meta, badge, rounds, edit};
  link.onclick = () => openTaskSession(row.task);
  edit.onclick = () => renameSession(row.task, edit);
  return row;
}

function renderSessionList() {
  // A live round takes priority over a newer finished round in the same session.
  const sessions = new Map();
  const ordered = state.tasks.map(task => ({
    task, live: active(task), time: task.events.at(-1)?.time || task.time
  })).sort((a, b) => b.live - a.live || Date.parse(b.time) - Date.parse(a.time));
  for (const item of ordered) {
    const key = sessionKey(item.task);
    if (!sessions.has(key)) sessions.set(key, item);
  }
  const live = [...sessions.values()].filter(item => item.live).length;
  taskText($("count-all"), sessions.size + " 个会话");
  taskText($("count-active"), live + " 个会话");
  taskText($("count-past"), (sessions.size - live) + " 个会话");

  const root = {box: $("cards")}, projects = new Set(), seen = new Set();
  for (const [key, item] of sessions) {
    if (filter !== "all" && (filter === "active") !== item.live) continue;
    const {task, time} = item;
    const project = task.project_id || task.project || "";
    if (!taskGroups.has(project)) taskGroups.set(project, makeProjectGroup());
    const group = taskGroups.get(project);
    if (!projects.has(project)) {
      projects.add(project);
      placeTask(root, group.box);
      group.last = group.head;
      group.total = 0;
      taskText(group.name, task.project || "未标记项目");
      group.name.title = group.name.textContent;
    }
    group.total++;
    seen.add(key);
    if (!sessionRows.has(key)) sessionRows.set(key, makeSessionRow());
    const row = sessionRows.get(key);
    row.task = task;
    placeTask(group, row.box);
    row.box.className = "task-session " + taskClass(task);
    taskText(row.title, sessionTitle(task));
    row.link.title = row.title.textContent;
    row.edit.hidden = !task.session_key;
    row.edit.setAttribute("aria-label", "重命名会话 " + row.title.textContent);
    taskText(row.badge, roundStages[task.status] || taskLabel(task));
    taskText(row.rounds, [(task.session_count || 1) + " 轮", codexLabel(task)].filter(Boolean).join(" · "));
    if (row.time !== time) {
      row.meta.querySelector("time")?.remove();
      row.meta.append(timestamp(time));
      row.time = time;
    }
  }
  for (const [key, row] of sessionRows) {
    if (!seen.has(key)) {
      row.box.remove();
      sessionRows.delete(key);
    }
  }
  for (const [key, group] of taskGroups) {
    if (!projects.has(key)) {
      group.box.remove();
      taskGroups.delete(key);
    } else taskText(group.count, group.total + " 个会话");
  }
  $("empty").hidden = !!seen.size;
  taskText($("empty").querySelector("h3"),
    {all:"暂无后台任务", active:"暂无进行中的会话", past:"暂无已结束的会话"}[filter]);
  $("empty").querySelector("p").hidden = filter !== "all";
}

function makeTurnCard(task, open) {
  const box = element("details"), head = element("summary");
  box.open = open;
  box.dataset.taskId = task.id;
  const meta = element("div", "meta");
  const number = element("span", "turn-number"), badge = element("span", "state");
  meta.append(number, badge, timestamp(task.time));
  head.append(meta, element("strong", "", task.title));
  const profile = task.profile;
  const permission = state.mode !== "demo" ? levels[task.permission] : "";
  if (permission || profile) {
    const note = element("small", "task-profile", [codexLabel(task), permission, profile?.name].filter(Boolean).join(" · "));
    if (profile) {
      note.append(element("span", "brief", " · " + (profile.model || "默认模型")),
                  element("span", "expanded", " · " + describeProfile(profile)));
    }
    head.append(note);
  }
  const phase = element("span", "turn-stage");
  head.append(phase);
  const detail = element("div", "detail"), controls = element("div", "turn-controls");
  detail.append(controls);
  box.append(head, detail);
  return {box, detail, controls, phase, number, badge, events: 0};
}

function updateTurn(card, task, number) {
  const {box, detail, controls, phase} = card;
  card.task = task;
  taskText(card.number, "第 " + number + " 轮");
  phase.hidden = !active(task);
  if (!phase.hidden) {
    const elapsed = Math.max(0, Math.floor((Date.now() - Date.parse(task.time)) / 1000)) || 0;
    const age = elapsed >= 60 ? Math.floor(elapsed / 60) + " 分 " + elapsed % 60 + " 秒" : elapsed + " 秒";
    const label = task.status === "running" ? stages[task.stage] || "执行中" : states[task.status];
    taskText(phase, label + " · 已用 " + age);
    phase.title = task.stage_summary || label;
  }
  if (task.can_steer && !card.steer) {
    card.steer = element("button", "resume steer", "补充指令");
    card.steer.onclick = () => composeFollowup(card.task);
    controls.prepend(card.steer);
  }
  if (!task.can_steer && card.steer) {
    card.steer.remove();
    card.steer = null;
  }
  if (card.status === task.status && card.events === task.events.length) return;
  box.className = "task " + taskClass(task);
  taskText(card.badge, taskLabel(task));
  for (const item of task.events.slice(card.events)) {
    if (item.stage === "delivery" && item.text.startsWith("Dot 最终汇报\n")) {
      const report = element("div", "result dot-report");
      report.append(element("h3", "", "Dot 最终汇报"), reportBody(item.text.slice("Dot 最终汇报\n".length)));
      controls.after(report);
      continue;
    }
    const step = element("div", "step"), title = element("h3", "", stages[item.stage] || item.stage);
    title.append(timestamp(item.time));
    step.append(title, element("p", "", item.text));
    detail.insertBefore(step, card.result || null);
  }
  card.status = task.status;
  card.events = task.events.length;
  if (cancellable(task)) {
    if (!card.cancel) {
      card.cancel = element("button", "cancel", "取消任务");
      card.cancel.onclick = () => cancelTask(task.id, card.cancel);
      controls.append(card.cancel);
    }
  } else {
    card.cancel?.remove();
    card.cancel = null;
    if (task.result && !card.result) {
      const result = element("div", "result");
      const report = ["reporting", "undelivered", "done"].includes(task.status) ||
        ["partial", "blocked", "failed"].includes(task.outcome);
      result.append(element("h3", "", task.outcome === "answered" ? "普通 Codex 回复" :
                       report ? "本地执行报告" : "任务说明"),
                    report ? reportBody(task.result) : element("p", "", task.result));
      card.result = result;
      detail.append(result);
    }
  }
}

const directChat = setupDirectChat();

function renderSessionDetail() {
  // Render recent rounds immediately. Only the matching selection can supply older history.
  const loaded = state.session_key === selectedSessionKey;
  const tasks = loaded ? state.session_tasks : state.tasks.filter(t => sessionKey(t) === selectedSessionKey);
  const unstarted = loaded && state.unstarted_session;
  const task = tasks[0] || unstarted, count = task?.session_count || tasks.length;
  taskText($("session-name"), task ? sessionTitle(task) : "未找到会话");
  $("session-name").title = $("session-name").textContent;
  $("session-rename").hidden = !task?.session_key || !!unstarted;
  $("session-rename").onclick = task ? () => renameSession(task, $("session-rename")) : null;
  taskText($("session-info"), task ? ["共 " + count + " 轮", task.project,
    task.session_id && shortSession(task.session_id)].filter(Boolean).join(" · ") : "");
  $("session-info").title = $("session-info").textContent;
  $("session-actions").hidden = !task?.session_id;
  $("resume-dot").hidden = !task?.resumable;
  $("resume-dot").onclick = () => {
    if (sending || !task?.resumable) return;
    resumeTask = task;
    selectRoute("delegate");
    showTasks(false);
  };
  directChat.sync(tasks, loaded, unstarted);
  const notice = !task ? "此会话暂不可用，请返回列表。" :
    unstarted ? "此会话还没有 Conductor 记录。" :
    !loaded && tasks.length < count ? "正在加载更早的轮次…" : "";
  $("session-notice").hidden = !notice;
  taskText($("session-notice"), notice);
  const root = {box: $("session-rounds")}, seen = new Set();
  for (const [i, turn] of tasks.entries()) {
    seen.add(turn.id);
    if (!cards.has(turn.id)) cards.set(turn.id, makeTurnCard(turn, i === 0));
    const card = cards.get(turn.id);
    placeTask(root, card.box);
    updateTurn(card, turn, count - i);
  }
  for (const [id, card] of cards) {
    if (!seen.has(id)) {
      card.box.remove();
      cards.delete(id);
    }
  }
}

function renderTasks() {
  const current = state.tasks.filter(active).length;
  taskText($("count"), "进行中 " + current + " 轮");
  $("count").title = Object.entries(roundStages).map(([status, label]) =>
    label + " " + state.tasks.filter(task => task.status === status).length).join(" · ");
  taskText($("active-count"), current || "");
  if (selectedSessionKey) renderSessionDetail();
  else renderSessionList();
}

function setTaskSession(key) {
  if (!selectedSessionKey) taskListScroll = $("task-stream").scrollTop;
  const previous = selectedSessionKey;
  selectedSessionKey = key;
  $("tasks").classList.toggle("viewing-session", !!key);
  $("tasks").setAttribute("aria-labelledby", key ? "session-name" : "tasks-title");
  $("session-filter").hidden = $("task-stream").hidden = !!key;
  $("session-back").hidden = $("session-panel").hidden = !key;
  cards.clear();
  $("session-rounds").replaceChildren();
  renderTasks();
  if (key) {
    $("session-stream").scrollTop = 0;
    $("session-back").focus({preventScroll: true});
  } else {
    $("task-stream").scrollTop = taskListScroll;
    const target = sessionRows.get(previous)?.link || $("session-filter").querySelector('[aria-pressed="true"]');
    target.focus({preventScroll: true});
  }
  return refresh();
}

async function openDirectSession(key) {
  if (!key || sending) return;
  if (narrow.matches) showTasks(true);
  if (selectedSessionKey !== key) await setTaskSession(key);
  if (selectedSessionKey === key && !$("session-actions").hidden) $("open-direct").click();
}

$("resume-direct").onclick = () => openDirectSession(resumeTask?.session_key);

function openTaskSession(task) {
  if (narrow.matches) showTasks(true);
  if (selectedSessionKey !== sessionKey(task)) setTaskSession(sessionKey(task));
}

$("session-back").onclick = () => setTaskSession("");

function changeFilter(value) {
  if (selectedSessionKey) return;
  filter = value;
  for (const button of document.querySelectorAll("[data-filter]")) {
    button.setAttribute("aria-pressed", button.dataset.filter === filter);
  }
  if (state) renderTasks();
  $("task-stream").scrollTop = 0;
}

async function refresh(wait = false) {
  clearTimeout(pollTimer);
  const serial = ++requestSerial;
  try {
    const next = await api("state", null, wait ? state?.state_revision : undefined);
    if (serial !== requestSerial) return;
    online = true;
    if (!next.appearance && state) next.appearance = state.appearance;
    if (!state) {
      initializeAppearance(next.appearance);
      initializeDisplay(next.display);
      $("legacy-routes").hidden = !!next.remote || next.mode === "codex";
      if (next.remote) route = "ask";
      else $("intro").textContent = "先聊聊，或切换到委派提交任务。";
      if (next.mode === "codex") configureCodex();
    } else {
      syncAppearance(next.appearance);
    }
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
    directChat.controls();
  } finally {
    if (serial === requestSerial) {
      updateControls();
      // The server wakes us immediately after a commit. Keep old workers compatible.
      const watch = online && state?.state_revision != null;
      pollTimer = setTimeout(() => refresh(watch), watch ? 35 : online ? 900 : 2200);
    }
  }
}

let changingTransport = false;
function renderTransport(s) {
  $("slack-settings").hidden = !s;
  if (!s) return;
  $("slack-route").textContent = s.active ? "Slack 私信 · 实验性" : "MCP 事件";
  $("slack-summary").textContent = s.active ?
    (s.threaded ? "继续当前消息列" : "下条消息将开启新消息列") + " · 委派与验收汇报仍走 MCP" :
    "当前消息通过 MCP 事件发给 Dot。Slack 私信为实验功能，Dot 可能不响应应用发出的消息。";
  $("slack-summary").title = s.link;
  const warning = s.problem || (s.active && !s.timing ?
    "已验证私信权限，本次连接尚未收到 Dot 回复。发送成功只表示 Slack 已接收。" : "");
  $("slack-warning").hidden = !warning;
  $("slack-warning").textContent = warning;
  $("slack-latency").hidden = !s.active || !s.timing;
  if (s.timing) $("slack-latency").textContent = "最近回复 · Slack " +
    (s.timing.slack_ms / 1000).toFixed(2) + " 秒 · 本机往返约 " + (s.timing.total_ms / 1000).toFixed(2) + " 秒";
  $("slack-toggle").hidden = !s.active && !s.configured;
  $("slack-toggle").textContent = s.active ? "切回 MCP" : "启用 Slack";
  $("slack-new").hidden = !s.active || !s.threaded;
  $("slack-edit").textContent = !$("slack-fields").hidden ? "收起" : s.configured ? "配置" : "连接 Slack";
  $("slack-forget").hidden = !s.configured && !s.active;
  $("slack-connect").textContent = changingTransport ? "请稍候…" : "验证并启用";
  for (const node of $("slack-settings").querySelectorAll("button,input")) {
    node.disabled = !online || changingTransport;
  }
}
function closeTransport() {
  $("slack-fields").hidden = true;
  $("slack-token").value = "";
  $("slack-link").value = "";
}
$("remote").addEventListener("close", closeTransport);
$("slack-edit").onclick = () => {
  if ($("slack-fields").hidden) {
    $("slack-fields").hidden = false;
    $("slack-link").value = state.remote.slack.link;
    $("slack-link").focus();
  } else closeTransport();
  renderTransport(state.remote.slack);
};
async function changeTransport(action) {
  if (changingTransport) return;
  const data = {action, revision: state.remote.slack.revision};
  if (action === "connect") {
    data.link = $("slack-link").value.trim();
    data.token = $("slack-token").value.trim();
    $("slack-token").value = "";
  }
  changingTransport = true;
  $("remote-error").hidden = true;
  renderTransport(state.remote.slack);
  try {
    await api("slack", data);
    closeTransport();
    await refresh();
  } catch (error) {
    $("remote-error").hidden = false;
    $("remote-error").textContent = error.message;
  } finally {
    changingTransport = false;
    renderTransport(state.remote.slack);
  }
}
$("slack-connect").onclick = () => changeTransport("connect");
$("slack-toggle").onclick = () => changeTransport(state.remote.slack.active ? "bridge" : "slack");
$("slack-new").onclick = () => changeTransport("reset");
$("slack-forget").onclick = () => changeTransport("forget");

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
  const target = resumeTask;
  sending = true;
  updateControls();
  showError("");
  try {
    const body = {text, permission: state.permission, revision: state.profiles?.revision || "initial"};
    if (target?.steerOnly) {
      // Keep the same receipt after a connection error, until the draft changes.
      if (target.draft !== text) {
        target.receipt = crypto.randomUUID();
        target.draft = text;
      }
      const result = await api("steer", {...body, id: target.receipt, task_id: target.id});
      if (result.status !== "accepted") {
        showError("尚未确认 Codex 收到这条指令，请先核对任务进度。");
        return;
      }
    } else {
      await api(destination === "delegate" ? "goals" : destination,
        {...body, channel_revision: state.remote?.slack?.revision || "bridge", session_id: target?.session_id || ""});
    }
    resumeTask = null;
    if (route === destination && input.value === text) {
      input.value = "";
      if (!state.remote) selectRoute(state.mode === "codex" ? "delegate" : "chat");
      else input.focus();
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

let nextPrepare = 0;
input.oninput = () => {
  updateControls();
  if (online && state?.remote && !resumeTask?.steerOnly && !state.remote.slack?.active && input.value && performance.now() >= nextPrepare) {
    nextPrepare = performance.now() + 15000;
    // The empty hint only warms DNS. Never send a draft or wait for it on submit.
    api("prepare", {}).catch(() => {});
  }
};
input.onkeydown = event => {
  if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229 && !event.shiftKey) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
};
$("chat").onclick = () => selectRoute("chat");
$("delegate").onclick = () => selectRoute("delegate");
$("new-session").onclick = () => { resumeTask = null; updateControls(); input.focus(); };
for (const button of document.querySelectorAll("[data-example]")) {
  button.onclick = () => {
    resumeTask = null;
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
  if (!timeline.clientHeight) return;
  followingLatest = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 70;
  if (timeline.scrollTop < 120) loadOlder();
  if (followingLatest) $("latest").hidden = true;
};
// Keep the latest reply visible when the window or composer changes height.
new ResizeObserver(() => {
  if (followingLatest && timeline.clientHeight) showLatest();
}).observe(timeline);
$("help").onclick = () => $("guide").showModal();
$("mobile-tasks").onclick = () => showTasks(!document.body.classList.contains("show-tasks"));
$("close-tasks").onclick = () => showTasks(false);
narrow.onchange = () => showTasks(false);
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || event.defaultPrevented || event.isComposing ||
      document.querySelector("dialog[open], :popover-open")) return;
  const tasksOpen = document.body.classList.contains("show-tasks");
  if (selectedSessionKey && (!narrow.matches || tasksOpen)) setTaskSession("");
  else if (tasksOpen) showTasks(false);
});
refresh();
