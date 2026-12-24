"use strict";

(() => {
  const dialog = $("history-dialog"), list = $("history-list"), search = $("history-search");
  const model = $("history-model"), alias = $("history-alias"), share = $("history-share");
  let rows = [], busy = false, selected, profiles = [], selection;

  function message(text = "") {
    $("history-error").hidden = !text;
    $("history-error").textContent = text;
  }

  function dateLabel(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const pad = n => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + pad(d.getMonth()+1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function render() {
    const terms = search.value.trim().toLowerCase().split(/\s+/);
    const visible = rows.filter(row => {
      const haystack = [row.title, row.original, row.workspace, dateLabel(row.updated)].join(" ").toLowerCase();
      return (!$("shared-only").checked || row.session_id) && terms.every(t => haystack.includes(t));
    });
    list.replaceChildren();
    for (const row of visible) {
      const box = element("div", "profile-row"), details = element("div"), controls = element("div", "row-actions");
      box.setAttribute("role", "listitem");
      const profile = state.profiles.items.find(p => p.id === row.profile_id);
      if (row.session_id) details.append(element("b", "", "已开放"));
      details.append(element("span", "", row.title));
      if (row.original && row.original !== row.title) details.append(element("small", "", "原标题 · " + row.original));
      const note = [row.project, dateLabel(row.updated), profile?.name, row.session_id && shortSession(row.session_id), row.reason ||
        (row.session_id && !row.resumable ? "任务进行中" : "")].filter(Boolean).join(" · ");
      details.append(element("small", "", note));
      details.title = row.workspace;
      if (row.session_id) {
        const resume = element("button", "", "继续"), revoke = element("button", "remove", "撤销开放");
        resume.disabled = !profile || !row.resumable || busy;
        resume.onclick = () => {
          if (busy || sending) return;
          resumeTask = {...row, profile};
          dialog.close();
          selectRoute("delegate");
          showTasks(false);
        };
        revoke.disabled = busy;
        revoke.onclick = async () => {
          if (busy) return;
          if (["waiting", "queued", "running"].includes(row.status) && revoke.textContent !== "确认停止并撤销") {
            revoke.textContent = "确认停止并撤销";
            return;
          }
          await load({action: "revoke", session_id: row.session_id});
        };
        controls.append(resume, revoke);
      } else {
        const edit = element("button", "", "向 Dot 开放");
        edit.disabled = !!row.reason || busy;
        edit.onclick = () => { if (!busy) choose(row); };
        controls.append(edit);
      }
      box.append(details, controls);
      list.append(box);
    }
    if (!visible.length) list.append(element("p", "", rows.length ? "没有符合条件的会话。" : "暂无本机会话。"));
    $("history-count").textContent = "显示 " + visible.length + " 条 · 已开放 " +
      rows.filter(r => r.session_id).length + " 条";
  }

  function browse() {
    $("history-edit").hidden = true;
    $("history-browse").hidden = false;
    $("history-title").textContent = "本机 Codex 会话";
    render();
    search.focus();
  }

  function describe() {
    const p = profiles.find(p => p.id === model.value);
    const kind = selected.channel === "account" ? "当前账号" : "中转站 API";
    $("history-model-info").textContent = p ? [kind, p.url, describeProfile(p)].filter(Boolean).join(" · ") :
      "原渠道需要「" + kind + "」。请先在模型设置中向 Dot 开放兼容的配置。";
    share.disabled = busy || !p || !alias.value.trim();
  }

  function choose(row) {
    selected = row;
    selection = {permission: state.permission, revision: state.profiles.revision};
    profiles = state.profiles.items.filter(p => p.exposed && p.provider === row.channel);
    message();
    $("history-browse").hidden = true;
    $("history-edit").hidden = false;
    $("history-title").textContent = "开放一个会话";
    $("history-original").textContent = row.title;
    $("history-cwd").textContent = row.workspace + " · " + dateLabel(row.updated) + " · " + row.provider;
    alias.value = row.title.slice(0, 80);
    model.replaceChildren(...profiles.map(p => new Option(p.name, p.id)));
    if (profiles.some(p => p.id === state.profiles.current)) model.value = state.profiles.current;
    model.disabled = !profiles.length;
    $("history-disclosure").textContent = "Dot 能看到公开名称、项目名「" + row.project +
      "」、更新时间、配置编号和续聊状态。续聊会按「" + levels[selection.permission] + "」权限使用原项目。";
    describe();
    alias.focus();
    alias.select();
  }

  async function load(action) {
    if (busy) return;
    busy = true;
    share.disabled = $("history-refresh").disabled = $("history-back").disabled = true;
    message();
    try {
      if (action) {
        await api("history", action);
        if (action.action === "revoke" && resumeTask?.session_id === action.session_id) {
          resumeTask = null;
          updateControls();
        }
        search.value = "";
        $("shared-only").checked = action.action === "share";
      }
      const data = await api("history", {action: "list"});
      if (!dialog.open) return;
      rows = data.items.sort((a, b) => b.updated.localeCompare(a.updated));
      message(data.error);
      busy = false;
      browse();
    } catch (err) {
      message(err.message);
    } finally {
      busy = false;
      $("history-refresh").disabled = $("history-back").disabled = false;
      if (selected && !$("history-edit").hidden) describe();
    }
  }

  $("history").onclick = () => {
    rows = [];
    search.value = "";
    $("shared-only").checked = false;
    browse();
    list.replaceChildren(element("p", "", "正在读取本机索引…"));
    dialog.showModal();
    load();
  };
  dialog.onclose = () => {
    rows = [];
    list.replaceChildren();
    alias.value = "";
    $("history-original").textContent = $("history-cwd").textContent = "";
    $("history-disclosure").textContent = $("history-model-info").textContent = "";
    selected = null;
  };
  $("history-refresh").onclick = () => load();
  $("history-back").onclick = () => { message(); browse(); };
  $("shared-only").onchange = search.oninput = render;
  model.onchange = alias.oninput = describe;
  share.onclick = () => load({action: "share", confirm: "share", ...selection, alias: alias.value.trim(),
    profile_id: model.value, thread: selected.thread, updated: selected.updated,
    workspace: selected.workspace, provider: selected.provider});
})();
