"use strict";

(() => {
  const dialog = $("history-dialog"), list = $("history-list"), search = $("history-search");
  const all = $("history-all"), batch = $("history-batch"), share = $("history-share");
  const shared = $("shared-only"), models = $("history-models"), names = $("history-names");
  const picked = new Set();
  let rows = [], eligible = [], busy = false, selection;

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

  function updateSelection() {
    const count = picked.size;
    all.disabled = busy || !eligible.length;
    all.checked = count > 0 && count === eligible.length;
    all.indeterminate = count > 0 && !all.checked;
    batch.disabled = busy || !count;
    $("history-picked").textContent = eligible.length ?
      "已选 " + count + " / " + eligible.length + " 条可开放会话" : "当前没有可开放的会话";
  }

  function render() {
    const terms = search.value.trim().toLowerCase().split(/\s+/);
    const visible = rows.filter(row => {
      const haystack = [row.title, row.original, row.workspace, dateLabel(row.updated)].join(" ").toLowerCase();
      return (!shared.checked || row.session_id) && terms.every(t => haystack.includes(t));
    });
    const available = new Set(state.profiles.items.filter(p => p.exposed).map(p => p.provider));
    eligible = visible.filter(r => !r.session_id && !r.reason && available.has(r.channel));
    // Never carry invisible selections into the confirmation screen.
    const allowed = new Set(eligible);
    for (const row of picked) if (!allowed.has(row)) picked.delete(row);
    $("history-selection").hidden = shared.checked;
    $("history-all-label").textContent = search.value.trim() ? "全选搜索结果" : "全选";
    updateSelection();
    list.replaceChildren();
    for (const row of visible) {
      const box = element("div", "profile-row"), details = element("div", "history-details"), controls = element("div", "row-actions");
      box.setAttribute("role", "listitem");
      const profile = state.profiles.items.find(p => p.id === row.profile_id);
      if (row.session_id) details.append(element("b", "", "已开放"));
      details.append(element("span", "", row.title));
      if (row.original && row.original !== row.title) details.append(element("small", "", "原标题 · " + row.original));
      const missing = !row.session_id && !available.has(row.channel) ? "请先开放兼容的模型配置" : "";
      const note = [row.project, dateLabel(row.updated), profile?.name, row.session_id && shortSession(row.session_id), row.reason || missing ||
        (row.session_id && !row.resumable ? "任务进行中" : "")].filter(Boolean).join(" · ");
      details.append(element("small", "", note));
      details.title = row.workspace;
      if (row.session_id) {
        const direct = element("button", "", "直聊");
        direct.title = "直接和原会话的 Codex 聊天";
        direct.disabled = busy || !!row.reason || !row.session_key;
        direct.onclick = () => {
          if (busy || sending) return;
          dialog.close();
          openDirectSession(row.session_key);
        };
        const resume = element("button", "", "找 Dot"), revoke = element("button", "remove", "撤销开放");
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
        controls.append(direct, resume, revoke);
        box.append(details, controls);
      } else {
        const check = element("input", "history-check");
        check.type = "checkbox";
        check.setAttribute("aria-label", "选择会话 " + row.title);
        check.disabled = !allowed.has(row);
        check.checked = picked.has(row);
        check.onchange = () => {
          if (check.checked) picked.add(row);
          else picked.delete(row);
          updateSelection();
        };
        const edit = element("button", "", "向 Dot 开放");
        edit.disabled = !!row.reason || busy;
        edit.onclick = () => { if (!busy) choose([row]); };
        controls.append(edit);
        const label = element("label", "history-option");
        label.append(check, details);
        box.append(label, controls);
      }
      list.append(box);
    }
    if (!visible.length) list.append(element("p", "", rows.length ? "没有符合条件的会话。" : "暂无本机会话。"));
    $("history-count").textContent = "显示 " + visible.length + " 条 · 已开放 " +
      rows.filter(r => r.session_id).length + " 条";
  }

  function browse() {
    selection = null;
    models.replaceChildren();
    names.replaceChildren();
    $("history-edit").hidden = true;
    $("history-browse").hidden = false;
    $("history-title").textContent = "本机 Codex 会话";
    render();
    search.focus();
  }

  function describe() {
    share.disabled = busy || !selection.items.every(({alias, model}) => alias.value.trim() && model.value);
  }

  function choose(chosen) {
    if (busy || !chosen.length) return;
    selection = {permission: state.permission, revision: state.profiles.revision, items: []};
    message();
    $("history-browse").hidden = true;
    $("history-edit").hidden = false;
    const many = chosen.length > 1;
    $("history-title").textContent = many ? "批量开放 " + chosen.length + " 条会话" : "开放一个会话";
    share.textContent = many ? "确认开放 " + chosen.length + " 条" : "确认向 Dot 开放";
    const channels = new Map();
    for (const channel of new Set(chosen.map(row => row.channel))) {
      const profiles = state.profiles.items.filter(p => p.exposed && p.provider === channel);
      const kind = channel === "account" ? "当前账号" : "中转站 API";
      const count = chosen.filter(row => row.channel === channel).length;
      const label = element("label", "", kind + " · 续聊模型" + (many ? "（" + count + " 条）" : ""));
      const model = element("select"), info = element("small");
      model.append(...profiles.map(p => new Option(p.name, p.id)));
      if (profiles.some(p => p.id === state.profiles.current)) model.value = state.profiles.current;
      model.disabled = !profiles.length;
      model.onchange = () => {
        const p = profiles.find(p => p.id === model.value);
        info.textContent = p ? [p.url, describeProfile(p)].filter(Boolean).join(" · ") :
          "请先在模型设置中向 Dot 开放兼容的配置。";
      };
      model.onchange();
      label.append(model);
      models.append(label, info);
      channels.set(channel, model);
    }
    for (const [index, row] of chosen.entries()) {
      const label = element("label");
      const alias = element("input");
      alias.maxLength = 80;
      alias.autocomplete = "off";
      alias.value = Array.from(row.title).slice(0, 80).join("").trim();
      alias.oninput = describe;
      const kind = row.channel === "account" ? "当前账号" : "中转站 API";
      const info = element("small", "", [row.project, dateLabel(row.updated), kind, row.provider].join(" · "));
      label.append(element("span", "", (many ? (index + 1) + ". " : "") + row.title),
        info, element("small", "history-path", row.workspace), alias);
      names.append(label);
      selection.items.push({row, alias, model: channels.get(row.channel)});
    }
    $("history-disclosure").textContent = "Dot 能看到公开名称、项目名、更新时间、配置编号和续聊状态。续聊会按「" +
      levels[selection.permission] + "」权限使用原项目。";
    describe();
    const alias = selection.items[0].alias;
    alias.focus();
    alias.select();
  }

  async function load(action) {
    if (busy) return;
    busy = true;
    $("history-browse").inert = $("history-edit").inert = true;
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
        shared.checked = action.action !== "revoke";
      }
      const data = await api("history", {action: "list"});
      if (!dialog.open) return;
      picked.clear();
      rows = data.items.sort((a, b) => b.updated.localeCompare(a.updated));
      message(data.error);
      busy = false;
      $("history-browse").inert = $("history-edit").inert = false;
      browse();
    } catch (err) {
      message(err.message);
    } finally {
      busy = false;
      $("history-browse").inert = $("history-edit").inert = false;
      $("history-refresh").disabled = $("history-back").disabled = false;
      if (selection) describe();
    }
  }

  $("history").onclick = () => {
    rows = [];
    search.value = "";
    shared.checked = false;
    browse();
    list.replaceChildren(element("p", "", "正在读取本机索引…"));
    dialog.showModal();
    load();
  };
  dialog.onclose = () => {
    rows = [];
    eligible = [];
    picked.clear();
    list.replaceChildren();
    models.replaceChildren();
    names.replaceChildren();
    selection = null;
  };
  $("history-refresh").onclick = () => load();
  $("history-back").onclick = () => { message(); browse(); };
  shared.onchange = search.oninput = render;
  all.onchange = () => {
    picked.clear();
    if (all.checked) for (const row of eligible) picked.add(row);
    for (const check of list.querySelectorAll(".history-check:enabled")) check.checked = all.checked;
    updateSelection();
  };
  batch.onclick = () => choose(eligible.filter(row => picked.has(row)));
  share.onclick = () => {
    const {permission, revision} = selection;
    const items = selection.items.map(({row, alias, model}) => ({
      thread: row.thread, updated: row.updated, workspace: row.workspace, provider: row.provider,
      profile_id: model.value, alias: alias.value.trim()
    }));
    if (items.length === 1) load({action: "share", confirm: "share", permission, revision, ...items[0]});
    else load({action: "share_many", confirm: "share_many", permission, revision, items});
  };
})();
