"use strict";

// Independent of the Dot composer. Never copy a draft or a pending send across sessions.
function setupDirectChat() {
  const dialog = $("direct-dialog"), stream = $("direct-stream"), form = $("direct-form");
  const prompt = $("direct-prompt"), send = $("direct-send"), stop = $("direct-stop");
  const drafts = new Map(), rows = new Map();
  let tasks = [], loaded = false, current = null, unstarted = null;

  function latest() {
    const task = tasks[0] || unstarted;
    return current && task?.session_key === current.key ? task : null;
  }

  function controls() {
    if (!dialog.open || !current) return;
    const task = latest(), running = task && cancellable(task);
    const reason = !online ? "正在重连本机服务…" : !loaded ? "正在加载会话…" :
      !task ? "会话已不可用" : running ? (task.direct ? "正在回复，可先写下一条" : "当前委派结束后可发送") :
      !task.resumable ? "暂时无法续聊，请检查原线程、模型与权限" : "";
    taskText($("direct-status"), current.busy ? "正在提交…" : reason || "普通 Codex");
    stop.hidden = !running || !task.direct;
    stop.disabled = !online || current.busy;
    send.hidden = !stop.hidden;
    send.disabled = current.busy || !!reason || !prompt.value.trim();
    $("direct-error").hidden = !current.error;
    taskText($("direct-error"), current.error || "");
  }

  function handoff(task) {
    const {origin, background} = task.handoff;
    const card = element("details", "dot-handoff");
    const summary = element("summary");
    const header = element("span", "handoff-line");
    const label = element("span", "handoff-label");
    const caption = element("small");
    const privateChat = origin === "dot";
    label.append(element("strong", "", "Dot"), privateChat ? "委派目标" : "委派详情");
    caption.textContent = {none: "未附加背景", saved: "含补充背景", recovered: "已从本机恢复",
      history: "历史记录"}[background];
    header.append(avatarNode(), label, element("span", "handoff-mode", codexLabel(task)), caption);
    if (privateChat) header.append(timestamp(task.time));
    summary.append(header);
    const body = element("div", "handoff-body");
    if (privateChat) {
      // The MCP goal is Dot's wording. The private-chat user's original message is unavailable.
      summary.append(element("span", "handoff-preview", task.title));
      body.append(element("h4", "", "Dot 从私聊提交的目标"), element("p", "", task.title));
    }
    const text = element("p");
    body.append(element("h4", "", "Dot 补充的背景与指令"), text);
    card.append(summary, body);
    let loading = false;
    card.ontoggle = async () => {
      if (!card.open || loading) return;
      if (background === "none") {
        text.textContent = privateChat ? "本轮没有附加背景。" : "Dot 直接转交了上面的原始需求，没有附加背景。";
        return;
      }
      loading = true;
      text.textContent = "正在读取本机记录…";
      try {
        const result = await api("handoff", {session_key: task.session_key, task: task.id});
        if (!card.isConnected || current?.key !== task.session_key) return;
        text.textContent = result.context === null ? "未能核实这轮的背景原文，仅显示已保存的内容。" :
          result.context || "本轮没有附加背景。";
        caption.textContent = result.recovered ? "已从本机恢复" : result.context === null ?
          "原文不可用" : result.context ? "含补充背景" : "未附加背景";
      } catch (error) {
        text.textContent = (error.status ? error.message : "读取本机记录失败。") + "收起后可重新展开。";
        loading = false;
      }
    };
    return card;
  }

  function question(task, animate) {
    const row = element("section", "message direct-request" + (animate ? " arriving" : ""));
    if (task.handoff?.origin !== "dot") {
      const user = element("div", "user");
      const meta = element("div", "direct-source");
      meta.append(task.direct ? "我 · 直聊" : task.handoff ? "我 · 经 Dot 委派" : "原始请求", timestamp(task.time));
      user.append(element("p", "", task.title), meta);
      row.append(user);
    }
    if (task.handoff) row.append(handoff(task));
    return row;
  }

  function answer(task, animate) {
    const row = element("div", "message dot" + (animate ? " arriving" : ""));
    const head = element("div", "bubble-name");
    head.append(element("span", "codex-mark", ">_"), "Codex");
    if (!task.direct) head.append(element("small", "", "原始回复"));
    if (cancellable(task)) {
      const pending = waitingRow();
      pending.querySelector(".dot-avatar").replaceWith(element("span", "codex-mark", ">_"));
      waitingText(pending, task.status === "running" ? "Codex 正在回复" : states[task.status]);
      return pending;
    }
    if (["cancelled", "failed"].includes(task.status)) {
      head.append(element("small", "direct-problem", taskLabel(task)));
    }
    row.append(head, reportBody(task.result || "这轮没有留下 Codex 回复。"));
    return row;
  }

  function render() {
    if (!dialog.open) return;
    const task = latest();
    controls();
    if (!task) return;
    taskText($("direct-title"), sessionTitle(task));
    $("direct-title").title = sessionTitle(task);
    taskText($("direct-meta"), [task.project, shortSession(task.session_id), task.profile?.name,
      task.profile?.model, levels[task.permission], task.profile?.memory && "记忆读写"].filter(Boolean).join(" · "));
    const atBottom = stream.scrollHeight - stream.clientHeight - stream.scrollTop < 80;
    const initial = !rows.size;
    if (unstarted && !stream.firstChild) {
      const tip = element("div", "message system");
      tip.append(element("p", "", "从原 Codex 会话继续。这里会显示通过 Conductor 发起的对话。"));
      stream.append(tip);
    }
    if (loaded && !unstarted) {
      if (initial) stream.replaceChildren();
      // Selected session state is ordered newest first. Append without disturbing
      // scroll position or a text selection when another task wakes the watcher.
      for (let i = tasks.length - 1; i >= 0; i--) {
        const turn = tasks[i];
        let entry = rows.get(turn.id);
        if (!entry) {
          entry = {request: question(turn, !initial), node: answer(turn, !initial)};
          rows.set(turn.id, entry);
          stream.append(entry.request, entry.node);
        } else {
          if (entry.origin !== turn.handoff?.origin) {
            const request = question(turn, false);
            entry.request.replaceWith(request);
            entry.request = request;
          }
          if (entry.status !== turn.status || entry.result !== turn.result) {
            const node = answer(turn, cancellable(entry));
            entry.node.replaceWith(node);
            entry.node = node;
          }
        }
        entry.origin = turn.handoff?.origin;
        entry.status = turn.status;
        entry.result = turn.result;
      }
    }
    if (initial || atBottom || current.follow) stream.scrollTop = stream.scrollHeight;
    current.follow = false;
  }

  function sync(next, ready, initial) {
    tasks = next;
    unstarted = initial;
    loaded = ready;
    render();
  }

  $("open-direct").onclick = () => {
    const key = selectedSessionKey;
    if (!key || (tasks[0] || unstarted)?.session_key !== key) return;
    // WebView2 may delay the native close event until the next painted frame.
    // Always begin with an empty transcript, even after a very fast switch.
    clearDialog();
    if (!drafts.has(key)) drafts.set(key, {key, text: ""});
    current = drafts.get(key);
    prompt.value = current.text;
    dialog.showModal();
    render();
    prompt.focus();
  };
  function clearDialog() {
    rows.clear();
    stream.replaceChildren();
    prompt.value = "";
    current = null;
  }
  $("direct-close").onclick = () => {
    dialog.close();
    clearDialog();
  };
  dialog.onclose = () => {
    if (!dialog.open) clearDialog();
  };
  prompt.oninput = () => {
    current.text = prompt.value;
    current.request = null;
    current.error = "";
    controls();
  };
  prompt.onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing && event.keyCode !== 229 && !event.shiftKey) {
      event.preventDefault();
      if (!send.disabled) form.requestSubmit();
    }
  };

  form.onsubmit = async event => {
    event.preventDefault();
    const draft = current, task = latest();
    if (send.disabled || !task?.resumable || draft.busy) return;
    draft.busy = true;
    draft.error = "";
    // A lost response can be retried with the same receipt and original parent.
    const request = draft.request ||= {id: crypto.randomUUID().replaceAll("-", ""), parent: task.id || "",
      session_key: draft.key, text: draft.text, permission: state.permission, revision: state.profiles.revision};
    controls();
    try {
      await api("direct", request);
      if (draft.request === request) {
        draft.text = "";
        draft.request = null;
        if (draft === current) prompt.value = "";
      }
      draft.follow = true;
    } catch (error) {
      if (error.status === 400) draft.request = null;
      draft.error = error.status ? error.message : "发送未确认，请先核对本轮记录。未自动重发。";
    } finally {
      await refresh();
      draft.busy = false;
      controls();
      if (draft === current && dialog.open) prompt.focus();
    }
  };
  stop.onclick = async () => {
    const task = latest(), draft = current;
    if (!task?.direct || !cancellable(task) || draft.busy) return;
    draft.busy = true;
    draft.error = "";
    controls();
    try {
      await api("cancel", {id: task.id});
    } catch (error) {
      draft.error = "停止未确认，请核对本轮状态。" + error.message;
    } finally {
      await refresh();
      draft.busy = false;
      controls();
    }
  };
  return {sync, controls};
}
