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
const stages = {plan: "接手", work: "执行", delegate: "分派", rework: "返工",
  review: "验收", delivery: "交付", system: "状态", steer: "追加指令"};
const bridges = {demo: "本地演示", codex: "本地 Codex", connected: "桥接在线", offline: "桥接离线", unconfigured: "未配置桥接"};
const levels = {read: "只读", workspace: "仓库开发", full: "完全访问"};
const kinds = {acknowledgement: "已接单", report: "最终汇报", progress: "进度",
  failure: "状态回复", push: "推送", chat: "回复", slack: "Slack"};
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
      throw new Error(error.error || "请求失败（" + response.status + "）");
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
  resumeTask = {...task, direct: true};
  showError("");
  updateControls();
  showTasks(false);
}

function updateControls() {
  const delegate = route === "delegate";
  const follow = resumeTask;
  const direct = follow?.direct;
  const unavailable = direct && !state.tasks.some(t => t.id === follow.id && t.can_steer);
  $("resume-bar").hidden = !follow;
  $("new-session").disabled = sending;
  if (follow) $("resume-target").textContent = (direct ? "直达 Codex · 任务 " + follow.id.slice(0, 8) :
    "继续 · " + shortSession(follow.session_id)) + " · " + follow.title;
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
  const sharing = state?.share_results ? "Dot 汇报 · 向 Dot 发送报告前 2000 字符" : "报告仅保存在本地";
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
        "Dot 负责对话和补充背景。") + "Codex 主 Agent 自主决定分工、验收和返工。" +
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
  const reports = state.tasks.filter(task => task.status === "reporting").length;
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

// One short-lived card per active task, outside the paginated message log.
const liveCards = new Map();
function renderLiveProgress() {
  const host = $("live-agents");
  const live = state.tasks.filter(cancellable);
  for (const [id, card] of liveCards) {
    if (!live.some(t => t.id === id)) {
      card.box.remove();
      liveCards.delete(id);
    }
  }
  for (const task of live) {
    let card = liveCards.get(task.id);
    if (!card) {
      const box = element("article", "live-agent");
      const meta = element("div", "live-meta");
      const phase = element("b"), age = element("span", "live-age");
      const title = element("strong", "live-title", task.title);
      title.title = task.title;
      const details = element("button", "", "详情");
      details.type = "button";
      details.onclick = () => focusTask(task.id);
      const add = element("button", "live-add", "补充指令");
      add.type = "button";
      add.onclick = () => composeFollowup(card.task);
      const summary = element("div", "live-note");
      summary.setAttribute("role", "status");
      meta.append(phase, age, add, details);
      box.append(meta, title, summary);
      host.append(box);
      card = {box, phase, age, add, summary};
      liveCards.set(task.id, card);
    }
    card.task = task;
    const elapsed = Math.max(0, Math.floor((Date.now() - Date.parse(task.time)) / 1000)) || 0;
    const since = elapsed >= 60 ? Math.floor(elapsed / 60) + " 分 " + elapsed % 60 + " 秒" : elapsed + " 秒";
    taskText(card.age, task.id.slice(0, 8) + " · " + since);
    const running = task.status === "running";
    taskText(card.phase, (task.status === "waiting" ? "" : "Codex · ") +
      (running && stages[task.stage] ? stages[task.stage] : states[task.status]));
    card.add.hidden = !task.can_steer;
    // Only user-facing runtime updates belong here. Never echo private Dot context.
    const last = running && task.events.findLast(e => e.stage === task.stage);
    const note = last?.text || task.stage_summary || "";
    card.summary.hidden = !note;
    taskText(card.summary, note);
  }
}

function messageRow(message) {
  if (message.kind === "local_report" && message.role === "system") {
    const result = element("details", "message local-report");
    result.dataset.id = message.id;
    const head = element("summary");
    const preview = element("span", "local-preview", message.text.replace(/\s+/g, " ").slice(0, 220));
    head.append(element("b", "", "本地验收通过"), element("span", "", message.task_id?.slice(0, 8)),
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
  renderLiveProgress();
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

// Keep each disclosure mounted across polls and filter changes.
const cards = new Map(), taskGroups = new Map();
const roundStages = {waiting: "待启动", queued: "排队中", running: "执行中", reporting: "待汇报"};

function taskText(node, value) {
  if (node.textContent !== String(value)) node.textContent = value;
}

function makeTaskGroup(session, open) {
  const box = element("details", session ? "task-session" : "task-project");
  const head = element("summary", "group-heading");
  const name = element("span", "group-name"), count = element("span", "group-count");
  head.append(name, count);
  let preview;
  if (session) {
    preview = element("span", "group-preview");
    head.append(preview);
  } else {
    head.prepend($("project").querySelector("svg").cloneNode(true));
  }
  box.open = open;
  box.append(head);
  return {box, head, name, count, preview};
}

// insertBefore on an already positioned node would disturb focus and scroll anchoring.
function placeTask(group, box) {
  const before = group.last ? group.last.nextSibling : group.box.firstChild;
  if (box !== before) group.box.insertBefore(box, before);
  group.last = box;
}

function renderTasks() {
  const current = state.tasks.filter(active).length;
  taskText($("count"), "进行中 " + current);
  $("count").title = Object.entries(roundStages).map(([status, label]) =>
    label + " " + state.tasks.filter(task => task.status === status).length).join(" · ");
  taskText($("count-all"), state.tasks.length);
  taskText($("count-active"), current);
  taskText($("count-past"), state.tasks.length - current);
  taskText($("active-count"), current || "");

  // Order each group by its most recent matching round, with live work first.
  const rows = state.tasks.map(task => ({
    task, live: active(task), time: Date.parse(task.events.at(-1)?.time || task.time),
    visible: filter === "all" || (filter === "active") === active(task)
  })).sort((a, b) => b.visible - a.visible || b.live - a.live || b.time - a.time);
  const root = {box: $("cards")}, groups = new Map(), seen = new Set();
  function groupFor(parent, key, label, row) {
    const session = parent !== root;
    let group = groups.get(key);
    if (!group) {
      if (!taskGroups.has(key)) {
        taskGroups.set(key, makeTaskGroup(session, !session || row.live || row === rows[0]));
      }
      group = taskGroups.get(key);
      groups.set(key, group);
      placeTask(parent, group.box);
      group.last = group.head;
      group.total = group.live = 0;
      group.box.hidden = !row.visible;
      taskText(group.name, label);
      group.name.title = session ? row.task.session_id : label;
      if (session) {
        taskText(group.preview, row.task.title);
        group.status = row.task.status;
      }
    }
    if (row.visible) {
      group.total++;
      if (row.live) group.live++;
    }
    return group;
  }
  for (const row of rows) {
    const {task} = row;
    seen.add(task.id);
    const project = task.project_id || task.project || task.workspace || "";
    const label = task.project || task.workspace?.split(/[\\/]/).filter(Boolean).pop() || "未标记项目";
    let parent = groupFor(root, JSON.stringify([project]), label, row);
    // Legacy rounds without an ID are independent tasks, never one shared session.
    if (task.session_id) {
      parent = groupFor(parent, JSON.stringify([project, task.session_id]), "会话 " + shortSession(task.session_id), row);
    }
    let card = cards.get(task.id);
    if (!card) {
      const box = element("details");
      box.open = row.live && row === rows[0];
      box.dataset.taskId = task.id;
      const head = element("summary");
      const meta = element("div", "meta");
      const badge = element("span", "state");
      meta.append(badge);
      if (state.mode !== "demo") meta.append(element("span", "task-level", levels[task.permission]));
      meta.append(timestamp(task.time));
      head.append(meta, element("strong", "", task.title));
      if (task.profile) {
        const note = element("small", "task-profile", task.profile.name + " · ");
        const details = describeProfile(task.profile) +
          (task.session_id ? " · 会话 " + shortSession(task.session_id) : "");
        note.append(element("span", "brief", task.profile.model || "默认模型"),
                    element("span", "expanded", details));
        note.title = task.profile.name + " · " + details;
        head.append(note);
      }
      const detail = element("div", "detail");
      box.append(head, detail);
      card = {box, detail, badge, events: 0, status: null, result: null};
      cards.set(task.id, card);
    }
    const {box, badge, detail} = card;
    placeTask(parent, box);
    box.hidden = !row.visible;
    card.task = task;
    if (task.can_steer && !card.steer) {
      card.steer = element("button", "resume steer", "补充指令");
      card.steer.type = "button";
      card.steer.onclick = () => composeFollowup(card.task);
      detail.insertBefore(card.steer, card.cancel || null);
    }
    if (!task.can_steer && card.steer) {
      card.steer.remove();
      card.steer = null;
    }
    if (task.resumable && !card.resume) {
      card.resume = element("button", "resume", "继续此会话");
      card.resume.type = "button";
      card.resume.onclick = () => {
        if (sending) return;
        resumeTask = card.task;
        selectRoute("delegate");
        showTasks(false);
      };
      detail.append(card.resume);
    }
    if (!task.resumable && card.resume) {
      card.resume.remove();
      card.resume = null;
    }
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
      detail.insertBefore(step, card.steer || card.cancel || card.result || card.resume || null);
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
        detail.insertBefore(result, card.resume || null);
      }
    }
  }
  for (const [id, card] of cards) {
    if (!seen.has(id)) {
      card.box.remove();
      cards.delete(id);
    }
  }
  for (const [key, group] of taskGroups) {
    if (!groups.has(key)) {
      group.box.remove();
      taskGroups.delete(key);
      continue;
    }
    group.count.classList.toggle("live", group.live > 0);
    const stage = group.preview ? roundStages[group.status] || states[group.status] :
      group.live ? "进行中 " + group.live : "";
    taskText(group.count, (stage ? stage + " · " : "") + group.total + " 轮");
  }
  $("empty").hidden = rows.some(row => row.visible);
  $("empty").querySelector("h3").textContent =
    {all:"暂无后台任务", active:"暂无进行中的任务", past:"暂无已结束的任务"}[filter];
  $("empty").querySelector("p").hidden = filter !== "all";
}

function focusTask(taskId) {
  const card = cards.get(taskId);
  if (!card) return false;
  if (card.box.hidden) changeFilter("all");
  if (narrow.matches) showTasks(true);
  for (let node = card.box; node?.tagName === "DETAILS"; node = node.parentElement) node.open = true;
  const head = card.box.querySelector("summary");
  head.focus({preventScroll: true});
  head.scrollIntoView({block: "center"});
  return true;
}

function changeFilter(value) {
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
    if (target?.direct) {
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
  if (online && state?.remote && !resumeTask?.direct && !state.remote.slack?.active && input.value && performance.now() >= nextPrepare) {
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
  if (event.key === "Escape" && !document.querySelector("dialog[open]") && document.body.classList.contains("show-tasks")) {
    showTasks(false);
  }
});
refresh();
