(() => {
  const report = document.querySelector("[data-report-snapshot]");
  if (!report) return;
  const button = report.querySelector("[data-snapshot-button]");
  const status = report.querySelector("[data-snapshot-status]");
  const download = report.querySelector("[data-snapshot-download]");
  const title = report.querySelector("[data-snapshot-title]");
  if (!(button && status && download && title)) return;

  const scrollRegionSelector = ".table-responsive, [data-snapshot-scroll]";
  let downloadUrl = null;
  let successTimer = null;
  const clearSuccessTimer = () => {
    if (successTimer !== null) window.clearTimeout(successTimer);
    successTimer = null;
  };
  const clearDownload = () => {
    if (downloadUrl) URL.revokeObjectURL(downloadUrl);
    downloadUrl = null;
    download.removeAttribute("href");
    download.hidden = true;
  };

  function prepareClone(doc, clonedReport, width) {
    // Stretch only the cloned report; the live page keeps its scroll position.
    doc.body.insertBefore(clonedReport, doc.body.firstChild);
    for (const element of doc.body.children) {
      if (element !== clonedReport && element.tagName !== "STYLE") element.hidden = true;
    }
    doc.body.style.setProperty("height", "auto", "important");
    doc.body.style.setProperty("overflow", "visible", "important");
    Object.assign(clonedReport.style, {width: width + "px", maxWidth: "none", padding: "20px", margin: "0"});
    clonedReport.querySelector("[data-snapshot-title]").hidden = false;
    clonedReport.querySelectorAll("button, .modal, textarea, [data-snapshot-ui], [data-warehouse-banner]")
      .forEach(element => element.remove());
    const dates = {start_date: report.dataset.start, end_date: report.dataset.end,
      start: report.dataset.start, end: report.dataset.end};
    for (const input of clonedReport.querySelectorAll('input[type="date"]')) {
      const printedDate = doc.createElement("div");
      printedDate.className = "form-control";
      printedDate.textContent = dates[input.name] || "";
      input.replaceWith(printedDate);
    }
    const liveFilters = report.hasAttribute("data-snapshot-live-filters");
    const liveSelects = liveFilters ? report.querySelectorAll("form select") : [];
    for (const [index, select] of Array.from(clonedReport.querySelectorAll("form select")).entries()) {
      const printedChoice = doc.createElement("div");
      printedChoice.className = "form-control";
      const liveSelect = liveSelects[index];
      const applied = liveSelect
        ? liveSelect.options[liveSelect.selectedIndex]
        : Array.from(select.options).find(option => option.defaultSelected) || select.options[0];
      printedChoice.textContent = applied ? applied.textContent.trim() : "";
      select.replaceWith(printedChoice);
    }
    for (const region of clonedReport.querySelectorAll(scrollRegionSelector)) {
      Object.assign(region.style, {height: "auto", maxHeight: "none", overflow: "visible"});
      region.scrollTop = region.scrollLeft = 0;
      for (const heading of region.querySelectorAll("thead th")) heading.style.position = "static";
    }
    // The renderer serializes SVG separately; carry page CSS into the image.
    const svgProperties = ["fill", "stroke", "stroke-width", "stroke-dasharray", "paint-order",
      "font-family", "font-size", "font-weight", "opacity"];
    for (const svg of clonedReport.querySelectorAll("[data-snapshot-svg]")) {
      for (const node of svg.querySelectorAll("rect, text, path")) {
        const computed = doc.defaultView.getComputedStyle(node);
        for (const property of svgProperties) {
          node.style.setProperty(property, computed.getPropertyValue(property));
        }
      }
    }
  }

  async function renderPng() {
    if (typeof window.html2canvas !== "function") throw new Error("Missing screenshot renderer");
    if (document.fonts) await document.fonts.ready;
    const scrollRegions = Array.from(report.querySelectorAll(scrollRegionSelector));
    const extraWidth = Math.max(0, ...scrollRegions.map(region => region.scrollWidth - region.clientWidth));
    const width = Math.max(860, Math.ceil(report.getBoundingClientRect().width + extraWidth + 16));
    const height = report.scrollHeight + 160 + scrollRegions.reduce(
      (sum, region) => sum + Math.max(0, region.scrollHeight - region.clientHeight), 0
    );
    // Bound the canvas to avoid browser memory and dimension caps with long reports.
    const scale = Math.min(1.5, 28000 / Math.max(width, height), Math.sqrt(30_000_000 / (width * height)));
    const canvas = await window.html2canvas(report, {
      scale, backgroundColor: "#f5f6f7", logging: false, allowTaint: false,
      windowWidth: Math.max(window.innerWidth, width), scrollX: 0, scrollY: 0,
      onclone: (doc, clonedReport) => prepareClone(doc, clonedReport, width),
    });
    try {
      return await new Promise((resolve, reject) => {
        canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("PNG encoding failed")), "image/png");
      });
    } finally {
      canvas.width = canvas.height = 0;
    }
  }

  button.addEventListener("click", async () => {
    if (button.disabled) return;
    button.disabled = true;
    clearSuccessTimer();
    clearDownload();
    status.textContent = "正在生成整页快照…";
    try {
      const png = renderPng();
      let write = Promise.resolve(false);
      if (window.isSecureContext && navigator.clipboard?.write && window.ClipboardItem) {
        try {
          // Start the clipboard operation in the click, not after rendering the image.
          write = navigator.clipboard.write([new ClipboardItem({"image/png": png})])
            .then(() => true, () => false);
        } catch (_) {
          // The PNG still remains available for download.
        }
      }
      const blob = await png;
      if (await write) {
        status.textContent = "快照已复制，可直接粘贴。";
        successTimer = window.setTimeout(() => {
          status.textContent = "";
          successTimer = null;
        }, 3000);
      } else {
        downloadUrl = URL.createObjectURL(blob);
        download.href = downloadUrl;
        const label = report.dataset.snapshotLabel || [report.dataset.start, report.dataset.end].filter(Boolean).join("-");
        download.download = [title.textContent.trim(), label].filter(Boolean).join("-") + ".png";
        download.hidden = false;
        status.textContent = "浏览器未允许复制图片，可下载快照。";
      }
    } catch (_) {
      status.textContent = "快照生成失败，请刷新页面后重试。";
    } finally {
      button.disabled = false;
    }
  });
  window.addEventListener("pagehide", () => {
    if (successTimer !== null) status.textContent = "";
    clearSuccessTimer();
    clearDownload();
  });
})();
