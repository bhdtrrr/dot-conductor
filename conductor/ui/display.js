"use strict";

// The desktop uses an ephemeral webview origin. Persist preferences in the
// local client and clamp only their on-screen values on smaller monitors.
function initializeDisplay(saved) {
  const defaults = {scale: 100, width: 0, height: 100};
  let prefs = {...defaults, ...saved};
  const root = document.documentElement;
  const main = document.querySelector("main");
  const scale = $("text-scale"), width = $("task-width"), height = $("task-height");
  const status = $("display-status");
  const clamp = (input, n) => Math.max(+input.min, Math.min(+input.max, Math.round(n)));
  const describe = (grip, input, text) => {
    for (const [name, value] of Object.entries({min: input.min, max: input.max, now: input.value, text})) {
      grip.setAttribute("aria-value" + name, value);
    }
    input.setAttribute("aria-valuetext", text);
  };

  function layout() {
    if (narrow.matches) return;
    const w = main.clientWidth, h = main.clientHeight;
    width.max = Math.min(1200, w - 384, Math.floor(w * .65));
    height.min = Math.min(100, Math.max(30, Math.ceil((190 + prefs.scale) * 100 / h)));
    const autoWidth = Math.max(314, Math.min(410, w * .30));
    width.value = clamp(width, prefs.width || autoWidth);
    height.value = clamp(height, prefs.height);
    main.style.setProperty("--task-width", width.value + "px");
    main.style.setProperty("--task-height", height.value + "%");
    $("tasks").classList.toggle("short", height.valueAsNumber < 100);
    const wText = (prefs.width ? "" : "自动 · ") + width.value + " px";
    const hText = height.value + "%";
    $("width-value").value = wText;
    $("height-value").value = hText;
    describe($("width-grip"), width, wText);
    describe($("height-grip"), height, hText);
  }

  function applyScale() {
    root.style.setProperty("--font-scale", prefs.scale / 100);
    scale.value = prefs.scale;
    $("scale-value").value = prefs.scale + "%";
    scale.setAttribute("aria-valuetext", prefs.scale + "%");
    $("scale-up").disabled = prefs.scale >= +scale.max;
    $("scale-down").disabled = prefs.scale <= +scale.min;
    layout();
  }

  // Serialize commits so an earlier response cannot overwrite a newer size.
  let saving = false, pending = false;
  async function save() {
    pending = true;
    if (saving) return;
    saving = true;
    while (pending) {
      pending = false;
      status.textContent = "保存中…";
      try {
        await api("display", {scale: String(prefs.scale), width: String(prefs.width), height: String(prefs.height)});
        status.textContent = "已保存";
      } catch {
        status.textContent = "保存失败";
        showError("显示设置未保存，请检查本地连接后重试。");
      }
    }
    saving = false;
  }

  scale.oninput = () => {
    prefs.scale = scale.valueAsNumber;
    applyScale();
  };
  width.oninput = () => { prefs.width = width.valueAsNumber; layout(); };
  height.oninput = () => { prefs.height = height.valueAsNumber; layout(); };
  for (const control of [scale, width, height]) control.onchange = save;
  for (const [name, direction] of [["scale-up", 1], ["scale-down", -1]]) {
    $(name).onclick = () => {
      prefs.scale = clamp(scale, prefs.scale + direction * +scale.step);
      applyScale();
      save();
    };
  }
  $("reset-display").onclick = () => { prefs = {...defaults}; applyScale(); save(); };

  function bindGrip(id, horizontal, vertical) {
    const grip = $(id);
    let start;
    const reset = () => {
      if (horizontal) prefs.width = defaults.width;
      if (vertical) prefs.height = defaults.height;
      layout();
      save();
    };
    grip.ondblclick = reset;
    grip.onpointerdown = e => {
      if (!e.isPrimary || e.button !== 0 || narrow.matches) return;
      grip.setPointerCapture(e.pointerId);
      start = {id: e.pointerId, x: e.clientX, y: e.clientY, width: width.valueAsNumber,
               height: height.valueAsNumber, previous: {...prefs}};
      grip.classList.add("dragging");
    };
    grip.onpointermove = e => {
      if (start?.id !== e.pointerId || narrow.matches) return;
      if (horizontal) prefs.width = e.clientX === start.x ? start.previous.width :
        clamp(width, start.width + start.x - e.clientX);
      if (vertical) prefs.height = e.clientY === start.y ? start.previous.height :
        clamp(height, start.height + (e.clientY - start.y) * 100 / main.clientHeight);
      layout();
    };
    grip.onpointercancel = () => {
      if (start) prefs = start.previous;
      layout();
    };
    grip.onlostpointercapture = () => {
      grip.classList.remove("dragging");
      if (start && (prefs.width !== start.previous.width || prefs.height !== start.previous.height)) save();
      start = null;
    };
    grip.onkeydown = e => {
      const field = horizontal ? "width" : "height";
      const control = horizontal ? width : height;
      const delta = horizontal ? {ArrowLeft: 10, ArrowRight: -10} : {ArrowUp: -1, ArrowDown: 1};
      if (e.key === "Enter") return reset();
      if (e.key !== "Home" && e.key !== "End" && !delta[e.key]) return;
      e.preventDefault();
      prefs[field] = e.key === "Home" ? +control.min : e.key === "End" ? +control.max :
        clamp(control, control.valueAsNumber + delta[e.key] * (e.shiftKey ? 5 : 1));
      layout();
      save();
    };
  }
  bindGrip("width-grip", true, false);
  bindGrip("height-grip", false, true);
  bindGrip("corner-grip", true, true);
  new ResizeObserver(layout).observe(main);
  applyScale();
  $("display").disabled = false;
}
