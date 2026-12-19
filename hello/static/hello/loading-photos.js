(() => {
  "use strict";
  const form = document.getElementById("loading-photo-form");
  if (!form) return;
  const input = document.getElementById("loading-photo-files");
  const submit = form.querySelector("button[type=submit]");
  const alert = form.querySelector("[data-loading-photo-alert]");
  const message = form.querySelector("[data-loading-photo-status]");
  const alertBody = alert.firstElementChild;
  const quota = form.querySelector("[data-loading-photo-quota]");
  const quotaText = form.querySelector("[data-loading-photo-quota-text]");
  const csrf = form.querySelector("[name=csrfmiddlewaretoken]").value;
  let busy = false, hideTimer;
  const maxBytes = 5 * 1024 * 1024, targetBytes = 250 * 1024;
  const imageTypes = new Set(["image/jpeg", "image/png", "image/webp"]);

  async function preparePhoto(file) {
    if (!imageTypes.has(file.type) || !file.size) throw new Error("请选择有效的 JPG、PNG 或 WebP 照片。");
    if (file.size <= targetBytes) return file;
    if (file.size > 40 * 1024 * 1024) throw new Error("原始照片太大，请先缩小后再上传。");
    let bitmap, best = file;
    try {
      bitmap = await createImageBitmap(file);
      const canvas = document.createElement("canvas");
      const context = canvas.getContext("2d", {alpha: false});
      if (!context) throw new Error("无法压缩照片。");
      const sourceEdge = Math.max(bitmap.width, bitmap.height);
      // Unknown subjects may include a close-up of a seal; keep more detail.
      const edges = [2560, 2048, 1920];
      const qualities = [0.92, 0.86, 0.80];
      for (const edge of new Set(edges.map(value => Math.min(value, sourceEdge)))) {
        const scale = edge / sourceEdge;
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        context.fillStyle = "#fff";
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        for (const quality of qualities) {
          const compressed = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
          if (compressed && compressed.size < best.size) best = compressed;
          if (best.size <= targetBytes) return best;
        }
      }
    } catch (error) {
      if (file.size <= maxBytes) return file;
      throw new Error("无法压缩这张照片，请先缩小到 5 MiB 以内。");
    } finally { bitmap?.close(); }
    if (best.size > maxBytes) throw new Error("请先将这张照片缩小到 5 MiB 以内。");
    return best;
  }

  function status(text, modifier = "info", issues = []) {
    clearTimeout(hideTimer);
    message.textContent = text;
    if (issues.length) {
      const ul = document.createElement("ul");
      ul.className = "mb-0 mt-1";
      for (const issue of issues) {
        const li = document.createElement("li"); li.textContent = issue; ul.append(li);
      }
      message.append(ul);
    }
    alertBody.classList.remove("alert-info", "alert-success", "alert-warning", "alert-danger");
    alertBody.classList.add(`alert-${modifier}`);
    alert.hidden = false;
    if (modifier === "success") hideTimer = setTimeout(() => { alert.hidden = true; }, 3000);
  }
  form.querySelector("[data-loading-photo-dismiss]").addEventListener("click", () => { clearTimeout(hideTimer); alert.hidden = true; });
  async function jsonPost(url, data) {
    const response = await fetch(url, {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-CSRFToken": csrf},
      body: JSON.stringify(data),
      referrerPolicy: "same-origin"
    });
    let payload;
    try { payload = await response.json(); } catch { throw new Error("服务器没有返回上传结果，请刷新后重试。"); }
    if (!response.ok) throw new Error(payload.error || "照片上传未完成。");
    return payload;
  }
  function showPhoto(result) {
    if (!result.view_url) return;
    const url = new URL(result.view_url, location.href);
    if (url.origin !== location.origin) return;
    const first = document.getElementById("loading-photo-first");
    const extra = document.getElementById("loading-photo-extra");
    const more = document.getElementById("loading-photo-more");
    const label = document.getElementById("loading-photo-more-label");
    const empty = document.getElementById("loading-photo-empty");
    if (!first || !extra || !more || !label || !empty) return;
    const link = document.createElement("a");
    link.className = "loading-photo-tile";
    link.setAttribute("data-loading-photo-tile", "");
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const image = document.createElement("img");
    image.alt = "查看现场照片 " + result.id;
    image.loading = "lazy";
    image.decoding = "async";
    image.referrerPolicy = "no-referrer";
    image.src = url.href;
    link.append(image);
    (first.childElementCount < 4 ? first : extra).append(link);
    empty.hidden = true;
    const count = extra.childElementCount;
    more.hidden = count === 0;
    label.textContent = "展开其余照片（" + count + "）";
  }
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    const files = Array.from(input.files || []);
    if (!files.length) return;
    busy = true;
    submit.disabled = true;
    input.disabled = true;
    let uploaded = 0;
    const issues = [];
    for (const [index, file] of files.entries()) {
      status(`正在上传第 ${index + 1} / ${files.length} 张照片…`);
      try {
        const image = await preparePhoto(file);
        const start = await jsonPost(form.dataset.beginUrl, {content_type: image.type, size_bytes: image.size});
        if (start.quota_notice && quota && quotaText) {
          quotaText.textContent = start.quota_notice;
          quota.hidden = false;
        }
        const put = await fetch(start.url, {method: "PUT", headers: start.headers, body: image, credentials: "omit", referrerPolicy: "no-referrer"});
        if (!put.ok) throw new Error("私有存储拒绝上传，请重新选择这张照片后重试。");
        const completeUrl = form.dataset.completeUrl.replace(/\/0(\/[^?]*$)/, `/${encodeURIComponent(start.id)}$1`);
        if (completeUrl === form.dataset.completeUrl) throw new Error("无法确认上传，请刷新页面。");
        const completed = await jsonPost(completeUrl, {});
        showPhoto(completed);
        uploaded++;
      } catch (error) {
        issues.push(`${file.name}：${error.message}`);
      }
    }
    input.value = "";
    input.disabled = false;
    submit.disabled = false;
    busy = false;
    status(`已上传 ${uploaded} 张照片。${issues.length ? "失败的照片请重新选择后重试。" : ""}`, issues.length ? "warning" : "success", issues);
  });
})();
