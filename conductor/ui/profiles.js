"use strict";

// Use one catalog revision for each edit so a second window cannot overwrite a changed profile.
(() => {
  const dialog = $("model-dialog"), form = $("model-form");
  let revision, editing = null, busy = false;

  function message(text = "", status = "") {
    const node = status ? $("probe-result") : $("profile-message");
    $("profile-message").hidden = $("probe-result").hidden = true;
    if (!text) return;
    node.textContent = text;
    node.className = status;
    node.hidden = false;
    node.scrollIntoView({block: "nearest"});
  }

  function testSummary({mode, elapsed_ms, usage}) {
    const label = mode === "full" ? "完整测试通过，工具调用和验收结果一致" : "快速测试通过，已收到 OK";
    const tokens = Number.isInteger(usage.input_tokens) && Number.isInteger(usage.output_tokens)
      ? "输入 " + usage.input_tokens.toLocaleString() + " / 输出 " + usage.output_tokens.toLocaleString() + " tokens"
      : "未提供用量";
    return label + " · " + (elapsed_ms / 1000).toFixed(1) + " 秒 · " + tokens;
  }

  function screen(id, title) {
    for (const page of ["model-list", "model-form", "delete-profile"]) $(page).hidden = page !== id;
    $("model-title").textContent = title;
    message();
  }

  function list() {
    screen("model-list", "模型与渠道");
    editing = null;
    $("api-key").value = "";
    const data = state.profiles;
    revision = data.revision;
    $("model-note").textContent = "主 Agent 和子 Agent 共用同一配置。" + (state.remote
      ? "勾选「向 Dot 开放」后，Dot 才能看到并选择这项配置。" : "选中的配置用于本机新委派。");
    const count = data.items.filter(p => p.exposed).length;
    const visibleDefault = data.items.some(p => p.id === data.current && p.exposed);
    $("exposure-count").textContent = !state.remote ? "共 " + data.items.length + " 项配置" :
      !count ? "没有开放的配置，Dot 暂时无法委派。" :
      "已开放 " + count + " 项" + (visibleDefault ? " · Dot 未指定时使用默认项" : " · 默认项未开放，Dot 需指定配置");
    const rows = $("profile-list");
    rows.replaceChildren();
    for (const p of data.items) {
      const row = element("div", "profile-row");
      const active = p.id === data.current;
      const choose = element("label", "profile-choice");
      const radio = element("input");
      radio.type = "radio";
      radio.name = "profile";
      radio.checked = active;
      radio.setAttribute("aria-label", "设为默认 · " + p.name);
      radio.onchange = () => change({action: "select", id: p.id});
      const summary = element("span");
      const title = element("b", "", p.name);
      if (active) title.append(element("small", "default-tag", "默认"));
      summary.append(title, element("small", "", (p.provider === "relay" ? "自定义 API" : "ChatGPT") +
        " · " + describeProfile(p)));
      choose.append(radio, summary);
      row.append(choose);
      const actions = element("div", "row-actions");
      if (state.remote) {
        const label = element("label");
        const check = element("input");
        check.type = "checkbox";
        check.checked = p.exposed;
        check.setAttribute("aria-label", "向 Dot 开放 · " + p.name);
        check.onchange = () => change({action:"expose", id:p.id, exposed:check.checked ? "1" : "0"});
        label.append(check, "向 Dot 开放");
        actions.append(label);
      }
      const editButton = element("button", "", "编辑");
      editButton.onclick = () => edit(p);
      actions.append(editButton);
      if (!active && p.id !== "account") {
        const remove = element("button", "remove", "删除");
        remove.onclick = () => {
          editing = p;
          screen("delete-profile", "删除模型配置");
          $("delete-note").textContent = "将移除「" + p.name + "」及其保存的密钥。已接任务和历史记录不受影响。";
        };
        actions.append(remove);
      }
      row.append(actions);
      rows.append(row);
    }
  }

  function showProvider() {
    const relay = $("provider").value === "relay";
    $("relay-fields").hidden = !relay;
    $("base-url").disabled = $("api-key").disabled = !relay;
    $("base-url").required = $("model-id").required = relay;
    $("api-key").required = relay && !editing?.has_key;
    $("api-key").placeholder = editing?.has_key ? "留空保留原密钥，改地址需重新填写" : "仅保存在本机";
    $("model-id").placeholder = relay ? "填写渠道支持的模型 ID" : "留空使用账号默认模型";
    if (!relay) $("api-key").value = "";
  }

  function edit(p) {
    editing = p;
    screen("model-form", p ? "编辑模型配置" : "添加模型配置");
    $("model-name").value = p?.name || "";
    $("provider").value = p?.provider || "relay";
    $("provider").disabled = !!p;
    $("base-url").value = p?.url || "";
    $("api-key").value = "";
    $("model-id").value = p?.model || "";
    $("model-effort").value = p?.effort || "auto";
    $("model-context").value = p?.context || "";
    $("model-memory").checked = !!p?.memory;
    $("memory-note").hidden = !p?.memory;
    $("expose-row").hidden = !state.remote;
    $("model-expose").checked = !!p?.exposed;
    showProvider();
    $("model-name").focus();
  }

  function fields(action) {
    const relay = $("provider").value === "relay";
    return {action, id: editing?.id || "", name: $("model-name").value, provider: $("provider").value,
      model: $("model-id").value, effort: $("model-effort").value, context: $("model-context").value,
      url: relay ? $("base-url").value : "", key: relay ? $("api-key").value : "",
      memory: $("model-memory").checked ? "1" : "0",
      exposed: $("model-expose").checked ? "1" : "0"};
  }

  async function change(data) {
    if (busy) return;
    busy = true;
    const controls = [...dialog.querySelectorAll("input:enabled,button:enabled,select:enabled")];
    for (const control of controls) control.disabled = true;
    const probe = data.action === "test";
    if (probe) message(data.test_mode === "full" ? "正在验证工具调用和验收报告…" : "正在等待 Codex 回复 OK…", "pending");
    else message();
    try {
      const response = await api("profiles", {...data, revision});
      if (probe) {
        message(testSummary(response.test), "success");
        return;
      }
      await refresh();
      if (state.profiles.revision === revision) throw new Error("已提交，请重新打开模型设置核对结果。");
      list();
    } catch (error) {
      if (!$("model-list").hidden) list();
      message(error.name === "AbortError" ? "请求超时，请稍后核对状态。" : error.message, probe ? "failure" : "");
    } finally {
      busy = false;
      for (const control of controls) control.disabled = false;
    }
  }

  $("profiles").onclick = () => {
    list();
    dialog.showModal();
  };
  dialog.oncancel = event => { if (busy) event.preventDefault(); };
  dialog.onclose = () => { form.reset(); $("api-key").value = ""; editing = null; };
  $("add-profile").onclick = () => edit(null);
  $("back-profiles").onclick = $("keep-profile").onclick = list;
  $("confirm-delete").onclick = () => change({action: "delete", id: editing.id});
  $("provider").onchange = showProvider;
  form.oninput = event => {
    message();
    if (event.target === $("base-url") || event.target === $("provider")) {
      $("model-memory").checked = false;
    }
    $("memory-note").hidden = !$("model-memory").checked;
  };
  function test(test_mode) {
    if (form.reportValidity()) change({...fields("test"), test_mode});
  }
  $("test-profile").onclick = () => test("quick");
  $("test-full").onclick = () => test("full");
  form.onsubmit = event => { event.preventDefault(); change(fields("save")); };
})();
