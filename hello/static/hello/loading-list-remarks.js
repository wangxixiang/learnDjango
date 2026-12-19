(() => {
  "use strict";
  let active;
  const margin = 8, gap = 4;
  function close(restoreFocus = false) {
    if (!active) return;
    const {button, panel} = active;
    active = null;
    panel.hidden = true;
    button.setAttribute("aria-expanded", "false");
    if (restoreFocus) button.focus();
  }
  function position() {
    if (!active) return;
    const {button, panel} = active;
    const rect = button.closest("[data-loading-remark-anchor]").getBoundingClientRect();
    const width = document.documentElement.clientWidth, height = document.documentElement.clientHeight;
    if (rect.bottom < 0 || rect.top > height || rect.right < 0 || rect.left > width) {
      close();
      return;
    }
    const below = height - rect.bottom - margin - gap;
    const above = rect.top - margin - gap;
    const upwards = below < 80 && above > below;
    panel.style.maxHeight = Math.max(0, Math.min(256, upwards ? above : below)) + "px";
    panel.style.left = Math.max(margin, Math.min(rect.left, width - panel.offsetWidth - margin)) + "px";
    panel.style.top = (upwards ? rect.top - gap - panel.offsetHeight : rect.bottom + gap) + "px";
  }
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-loading-remark-toggle]");
    if (button) {
      if (active?.button === button) { close(); return; }
      close();
      const panel = document.getElementById(button.getAttribute("aria-controls"));
      if (!panel) return;
      active = {button, panel};
      panel.hidden = false;
      button.setAttribute("aria-expanded", "true");
      position();
    } else if (active && !active.panel.contains(event.target)) {
      close();
    }
  });
  document.addEventListener("keydown", event => {
    if (active && event.key === "Escape") { event.preventDefault(); close(true); }
  });
  window.addEventListener("resize", position);
  window.addEventListener("scroll", position, true);
})();
