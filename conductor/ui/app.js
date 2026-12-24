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
  review: "验收", delivery: "交付", system: "状态"};
const bridges = {demo: "本地演示", codex: "本地 Codex", connected: "桥接在线", offline: "桥接离线", unconfigured: "未配置桥接"};
const levels = {read: "只读", workspace: "仓库开发", full: "完全访问"};
const kinds = {assignment: "委派", report: "最终汇报", progress: "进度", goal: "背景",
  failure: "状态回复", push: "推送", chat: "回复"};
let previousLevel, savingAccess = false, savingRemote = false;
const narrow = matchMedia("(max-width: 760px)");
const drafts = {chat: "", delegate: ""};
let state = null, route = "chat", filter = "all", online = false, sending = false;
let scrollNext = true, followingLatest = true, requestSerial = 0, pollTimer;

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

async function api(path, body) {
  const options = {headers: {"X-Conductor": "1"}, cache: "no-store"};
  // The avatar stays in memory between polls, even on a long-running desktop.
  if (path === "state" && state?.appearance_revision) {
    options.headers["X-Appearance-Revision"] = state.appearance_revision;
  }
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
  $("guide-chat").hidden = true;
  $("intro").textContent = "Codex 主 Agent 自主选择独立执行或分派子代理，并负责验收和返工。";
  $("guide-mode").textContent = "本地委派会调用已登录的 Codex CLI，消耗模型额度。主 Agent 自主分工、验收和返工。目标和相关文件内容可能发送给模型服务。未连接 Dot，报告仅保存在本机。";
}

function describeProfile(p) {
  const effort = p.effort === "auto" ? "默认推理" : p.effort;
  return (p.model || "默认模型") + " · " + effort + (p.context ? " · " + p.context.toLocaleString() + " tokens" : "") +
    (p.memory ? " · 记忆读写" : "");
}

function updateControls() {
  const delegate = route === "delegate";
  const follow = resumeTask;
  $("resume-bar").hidden = !follow;
  $("new-session").disabled = sending;
  if (follow) $("resume-target").textContent = "继续 · " + shortSession(follow.session_id) + " · " + follow.title;
  $("project").hidden = !state?.workspace;
  $("access-bar").hidden = !state?.workspace;
  $("history").hidden = !state?.remote;
  $("history").disabled = !online || sending;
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
  const disabled = !online || state?.bridge === "unconfigured";
  const sharing = state?.share_results ? "Dot 汇报 · 向 Dot 发送报告前 2000 字符" : "报告仅保存在本地";
  $("chat").setAttribute("aria-pressed", !delegate);
  $("delegate").setAttribute("aria-pressed", delegate);
  input.placeholder = follow ? "告诉 Dot，这个会话接下来要做什么…" :
    state?.remote ? "问 Dot，或让它帮你处理任务…" : delegate ? "描述目标、约束和验收标准…" : "给 Dot 发消息…";
  $("send").disabled = disabled || sending || !input.value.trim();
  $("send").setAttribute("aria-label", delegate ? "提交委派" : "发送消息");
  $("send").title = $("send").getAttribute("aria-label") + " (Enter)";
  let hint = "";
  if (!online) hint = state ? "本地服务已断开，正在重连…" : "正在连接本地服务…";
  else if (state.bridge === "unconfigured") hint = "请先在本地服务配置 dots-bridge，再重启应用。";
  else if (state.mode === "demo") hint = "演示模式 · 所有回复和执行过程均为本地模拟";
  else if (state.mode === "codex") hint = "Enter 直接委派给 Codex · 消耗模型额度 · 报告仅保存在本机";
  else if (state.remote?.paused) hint = "委派已暂停，仍可向 Dot 提问";
  else if (delegate) hint = "Codex " + levels[state.permission] + " · " + sharing;
  if ($("hint").textContent !== hint) $("hint").textContent = hint;
  if (state?.mode === "codex") return;
  $("guide-mode").textContent = state?.mode === "live"
    ? (state.remote ? "Dot 可以直接回复，也可以按当前权限自动启动 Codex，可能消耗模型额度。续聊沿用原模型。点右上角的连接状态可暂停委派。" :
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
    waitingText(badge, !sent ? "正在发送给 Dot" :
      minutes > 0 ? "等待 Dot 回复 · " + minutes + " 分钟" : "等待 Dot 回复");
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

function messageRow(message) {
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
  row.append(message.role === "dot" && message.kind !== "assignment"
    ? reportBody(message.text) : element("p", "", message.text));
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
  renderWaiting();
  if (scrollNext || (appended && followingLatest)) showLatest();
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

// Preserve each disclosure and the reader's scroll position across polls.
const cards = new Map();
function renderTasks() {
  const current = state.tasks.filter(active).length;
  $("count").textContent = state.tasks.length;
  $("count").title = "最近 " + state.tasks.length + " 条委派，进行中 " + current + " 条。每轮续聊单独计数，最多显示 60 条。";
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
      $("cards").insertBefore(box, previous ? previous.nextSibling : $("cards").firstChild);
      card = {box, detail, badge, events: 0, status: null, result: null};
      cards.set(task.id, card);
    }
    const {box, badge, detail} = card;
    previous = box;
    box.hidden = filter !== "all" && (filter === "active") !== active(task);
    if (!box.hidden) visible++;
    if (task.resumable && !card.resume) {
      card.resume = element("button", "resume", "继续此会话");
      card.resume.type = "button";
      card.resume.onclick = () => {
        if (sending) return;
        resumeTask = task;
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
    await api(destination === "delegate" ? "goals" : destination,
      {text, permission: state.permission, revision: state.profiles?.revision || "initial",
       session_id: resumeTask?.session_id || ""});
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

input.oninput = updateControls;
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
