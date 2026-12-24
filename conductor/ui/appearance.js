"use strict";

// Only the cropped PNG goes to the desktop server. Never put the selected
// file, its path, or its original metadata in a message or a model request.
const {initializeAppearance, syncAppearance, dotAvatar} = (() => {
  let current = {theme: "fresh", avatar: ""};
  let saved = current;
  let initialized = false, saving = false;
  const dotAvatar = () => current.avatar || "/icon.svg";

  function render(settings) {
    const changedAvatar = current.avatar !== settings.avatar;
    current = settings;
    document.documentElement.dataset.theme = current.theme;
    for (const radio of document.querySelectorAll(".theme-card input")) {
      radio.checked = radio.value === current.theme;
    }
    $("reset-avatar").hidden = !current.avatar;
    if (changedAvatar) {
      for (const image of document.querySelectorAll("img.dot-avatar")) image.src = dotAvatar();
    }
  }

  function syncAppearance(settings) {
    if (!settings || saving) return;
    if (current.theme === settings.theme && current.avatar === settings.avatar) return;
    saved = {theme: settings.theme, avatar: settings.avatar};
    render(saved);
    $("appearance-status").textContent = "";
  }

  function error(message) {
    $("appearance-error").textContent = message;
    $("appearance-error").hidden = !message;
  }

  async function update(patch) {
    error("");
    render({...current, ...patch});
    if (saving) return;
    saving = true;
    const status = $("appearance-status");
    status.textContent = "保存中…";
    // Render immediately, then serialize rapid selections so the last one wins.
    while (saved !== current) {
      const next = current;
      try {
        await api("appearance", next);
        saved = next;
        status.textContent = "已保存";
      } catch {
        if (current === next) {
          render(saved);
          status.textContent = "";
          error("外观未保存，请检查本机连接后重试。");
        }
      }
    }
    saving = false;
    // Invalidate any poll started before the final write.
    refresh();
  }

  async function crop(file) {
    if (!["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
      throw new Error("请选择 PNG、JPG 或 WebP 图片。");
    }
    if (file.size > 8 * 1024 * 1024) throw new Error("请选择不超过 8 MB 的图片。");
    const url = URL.createObjectURL(file);
    try {
      const image = new Image();
      await new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = () => reject(new Error("无法读取图片，请换一张试试。"));
        image.src = url;
      });
      const w = image.naturalWidth, h = image.naturalHeight, size = Math.min(w, h);
      if (!size || Math.max(w, h) > 8192 || w * h > 32000000) {
        throw new Error("图片尺寸过大，请缩小到 3200 万像素以内，单边不超过 8192 像素。");
      }
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 128;
      const ctx = canvas.getContext("2d");
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(image, (w - size) / 2, (h - size) / 2, size, size, 0, 0, 128, 128);
      return canvas.toDataURL("image/png");
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  function initializeAppearance(settings) {
    if (initialized) return;
    initialized = true;
    render(current);
    syncAppearance(settings);
    for (const radio of document.querySelectorAll(".theme-card input")) {
      radio.onchange = () => update({theme: radio.value});
    }
    const fileInput = $("avatar-file"), choose = $("choose-avatar"), reset = $("reset-avatar");
    choose.onclick = () => fileInput.click();
    reset.onclick = () => update({avatar: ""});
    fileInput.onchange = async () => {
      const file = fileInput.files[0];
      if (!file) return;
      fileInput.value = "";
      choose.disabled = reset.disabled = true;
      error("");
      try {
        await update({avatar: await crop(file)});
      } catch (exc) {
        error(exc.message || "无法处理图片，请换一张试试。");
      } finally {
        choose.disabled = reset.disabled = false;
      }
    };
  }

  return {initializeAppearance, syncAppearance, dotAvatar};
})();
