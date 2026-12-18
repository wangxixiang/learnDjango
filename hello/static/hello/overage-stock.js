(() => {
  const page = document.getElementById("overage-stock");
  const modalElement = document.getElementById("ov-move-modal");
  if (!page?.dataset.overageLookup || !modalElement || !window.bootstrap?.Modal) return;

  const get = id => document.getElementById(id);
  const modal = bootstrap.Modal.getOrCreateInstance(modalElement);
  const form = get("ov-move-form"), title = get("ov-move-title"), feedback = get("ov-move-feedback");
  const pageFeedback = get("ov-page-feedback"), token = form.elements.csrfmiddlewaretoken.value;
  const scan = get("ov-scan"), find = get("ov-match"), choice = get("ov-product-choice");
  const select = get("ov-product-select"), productDetails = get("ov-product-details");
  const locationInput = get("ov-scan-location");
  const locationOptions = get("ov-valid-locations"), confirmLocationButton = get("ov-use-location");
  const available = get("ov-location-available"), quantityStep = get("ov-quantity-step");
  const good = get("ov-good"), defective = get("ov-defective"), saveButton = get("ov-save");
  let mode = "IN", lookup = null, product = null, chosen = null, locationMap = new Map(), pending = false;
  let previousSubmission = null, latestRefresh = 0, reversalBusy = false;
  const reversalRequests = new Map();

  const feedbackTimers = new WeakMap();
  function show(element, message, error = false) {
    window.clearTimeout(feedbackTimers.get(element));
    feedbackTimers.delete(element);
    element.querySelector("[data-ov-feedback-message]").textContent = message;
    element.hidden = !message;
    element.classList.toggle("alert-danger", Boolean(error));
    element.classList.toggle("alert-success", !error);
    if (message && !error) {
      feedbackTimers.set(element, window.setTimeout(() => show(element, ""), 3000));
    }
  }

  for (const element of [feedback, pageFeedback]) {
    element.querySelector("[data-ov-feedback-close]").addEventListener("click", () => show(element, ""));
  }

  function focus(field) {
    field.focus();
    field.select?.();
  }

  function resetConfirmedLocation() {
    chosen = null;
    available.textContent = "";
    quantityStep.disabled = true;
    saveButton.disabled = true;
    good.value = "0";
    defective.value = "0";
  }

  function resetProduct() {
    product = null;
    locationMap = new Map();
    productDetails.textContent = "";
    locationInput.value = "";
    closeLocationOptions();
    choice.hidden = true;
    locationInput.disabled = confirmLocationButton.disabled = true;
    resetConfirmedLocation();
  }

  function cancelLookup() {
    if (lookup) lookup.abort();
    lookup = null;
    find.disabled = false;
    select.disabled = false;
    scan.removeAttribute("aria-busy");
  }

  function resetEntry() {
    cancelLookup();
    resetProduct();
    previousSubmission = null;
    scan.value = "";
  }

  function option(value, label) {
    const item = document.createElement("option");
    item.value = value;
    item.textContent = label;
    return item;
  }

  const productLabel = item => [item.sku, item.fnsku, item.name, item.customer].filter(Boolean).join(" · ");

  async function responseData(response) {
    let result;
    try {
      result = await response.json();
    } catch (error) {
      throw new Error("未收到有效响应，请刷新页面或重试。", {cause: error});
    }
    if (!response.ok || result.error) throw new Error(result.error || result.message || "操作失败，请重试。");
    return result;
  }

  function renderSelected(data) {
    product = data.product;
    productDetails.textContent = productLabel(product);
    for (const entry of data.locations || []) {
      const code = String(entry.code || "").trim().toUpperCase();
      if (!/^OV\d+$/.test(code)) continue;
      const goodQty = Number(entry.good_qty || 0), badQty = Number(entry.defective_qty || 0);
      if (mode === "OUT" && goodQty <= 0 && badQty <= 0) continue;
      locationMap.set(code, {code, goodQty, badQty});
    }
    if (!locationMap.size && data.unassigned_balance) {
      show(feedback, "该商品有未记录 FNSKU 的历史库存，不能按这个条码扣减。", true);
      focus(scan);
      return;
    }
    if (!locationMap.size) {
      show(feedback, mode === "OUT" ? "该商品没有可下架的盘盈库存。" : "当前仓库没有可用的 OV 盘盈库位。", true);
      focus(scan);
      return;
    }
    locationInput.disabled = confirmLocationButton.disabled = false;
    focus(locationInput);
  }

  async function matchProduct(selection = "") {
    if (pending) return;
    const value = scan.value.trim();
    if (!value) {
      show(feedback, "请先扫描或输入 SKU / FNSKU。", true);
      focus(scan);
      return;
    }
    cancelLookup();
    resetProduct();
    show(feedback, "");
    const controller = new AbortController();
    lookup = controller;
    find.disabled = true;
    select.disabled = true;
    scan.setAttribute("aria-busy", "true");
    const endpoint = new URL(page.dataset.overageLookup, window.location.href);
    endpoint.searchParams.set("sku", value);
    endpoint.searchParams.set("action", mode);
    if (selection) {
      const [id, fnsku] = JSON.parse(selection);
      endpoint.searchParams.set("customer_product", id);
      endpoint.searchParams.set("fnsku", fnsku);
    }
    try {
      const result = await responseData(await fetch(endpoint, {signal: controller.signal, credentials: "same-origin", cache: "no-store"}));
      if (lookup !== controller) return;
      if (result.product) {
        renderSelected(result);
      } else if (result.products?.length) {
        select.replaceChildren(option("", "请选择商品"));
        for (const item of result.products) select.append(option(JSON.stringify([item.id, item.fnsku]), productLabel(item)));
        select.value = "";
        choice.hidden = false;
        select.disabled = false;
        select.focus();
      } else {
        show(feedback, "未找到匹配商品，请核对 SKU 或 FNSKU。", true);
        focus(scan);
      }
    } catch (error) {
      if (lookup === controller && error.name !== "AbortError") {
        show(feedback, error.message, true);
        focus(scan);
      }
    } finally {
      if (lookup === controller) cancelLookup();
    }
  }

  function closeLocationOptions() {
    locationOptions.hidden = true;
    locationOptions.replaceChildren();
  }

  function renderLocationOptions() {
    closeLocationOptions();
    const prefix = locationInput.value.trim().toUpperCase();
    if (mode !== "OUT" || !product || chosen || pending) return;
    for (const {code, goodQty, badQty} of locationMap.values()) {
      if (!code.startsWith(prefix)) continue;
      const row = document.createElement("button");
      row.type = "button";
      row.className = "list-group-item list-group-item-action py-1 text-nowrap";
      row.textContent = code + " · 正品 " + goodQty + " 件 · 次品 " + badQty + " 件";
      row.addEventListener("click", () => acceptLocation(code));
      locationOptions.append(row);
    }
    locationOptions.hidden = !locationOptions.childElementCount;
  }

  function acceptLocation(value) {
    if (pending) return;
    resetConfirmedLocation();
    const code = String(value).trim().toUpperCase();
    const entry = locationMap.get(code);
    if (!entry || !product) {
      show(feedback, mode === "OUT" ? "请选择该商品实际有盘盈库存的 OV 库位。" : "请选择当前仓库已登记的 OV 盘盈库位。", true);
      focus(locationInput);
      return;
    }
    show(feedback, "");
    chosen = entry;
    closeLocationOptions();
    locationInput.value = entry.code;
    available.textContent = mode === "OUT"
      ? "可下架：正品 " + entry.goodQty + " 件，次品 " + entry.badQty + " 件"
      : "已确认库位：" + entry.code;
    quantityStep.disabled = false;
    saveButton.disabled = false;
    focus(good);
  }

  function readQty(input) {
    const raw = input.value.trim() || "0";
    const parsed = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isSafeInteger(parsed)) {
      input.focus();
      throw new Error("件数必须为非负整数。");
    }
    return parsed;
  }

  function requestId() {
    if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, x => x.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
  }

  async function submitMovement(payload, id) {
    const res = await fetch(page.dataset.overageMove, {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-CSRFToken": token},
      body: JSON.stringify({...payload, request_id: id}),
    });
    const data = await responseData(res);
    if (!data.ok) throw new Error(data.message || "无法确认操作结果，请重试。");
    return data;
  }

  async function refreshList() {
    const current = ++latestRefresh;
    try {
      const res = await fetch(window.location.href, {credentials: "same-origin", cache: "no-store"});
      if (!res.ok) throw new Error("Refresh failed");
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const fragment = doc.getElementById("overage-list"), currentList = get("overage-list");
      if (!fragment || !currentList) throw new Error("Missing list");
      if (current === latestRefresh) currentList.replaceWith(fragment);
    } catch (_) {
      if (current === latestRefresh) show(pageFeedback, "操作已保存，但未能刷新列表。可手动刷新页面查看。", true);
    }
  }

  modalElement.addEventListener("shown.bs.modal", () => focus(scan));
  modalElement.addEventListener("hide.bs.modal", event => {
    if (pending) event.preventDefault();
  });
  modalElement.addEventListener("hidden.bs.modal", resetEntry);

  page.addEventListener("click", async event => {
    const open = event.target.closest("[data-ov-open]");
    if (open && !pending) {
      mode = open.dataset.ovOpen;
      resetEntry();
      show(feedback, "");
      title.textContent = mode === "IN" ? "盘盈上架" : "盘盈下架";
      saveButton.textContent = mode === "IN" ? "确定上架" : "确定下架";
      modal.show();
      return;
    }
    const reverse = event.target.closest("[data-ov-reverse]");
    if (!reverse || reversalBusy) return;
    if (!window.confirm("确定撤销这笔操作？\n" + reverse.dataset.ovLabel)) return;
    reversalBusy = true;
    reverse.disabled = true;
    const reverses = reverse.dataset.ovReverse;
    try {
      if (!reversalRequests.has(reverses)) reversalRequests.set(reverses, requestId());
      const result = await submitMovement({action: "REVERSE", reverses}, reversalRequests.get(reverses));
      reversalRequests.delete(reverses);
      show(pageFeedback, result.message || "已撤销。");
      await refreshList();
    } catch (error) {
      show(pageFeedback, error.message, true);
    } finally {
      reversalBusy = false;
      reverse.disabled = false;
    }
  });

  find.addEventListener("click", () => { if (!lookup) matchProduct(); });
  select.addEventListener("change", () => { if (select.value) matchProduct(select.value); });
  scan.addEventListener("input", () => {
    if (pending) return;
    cancelLookup();
    resetProduct();
    show(feedback, "");
  });
  locationInput.addEventListener("input", () => {
    if (pending) return;
    resetConfirmedLocation();
    show(feedback, "");
    renderLocationOptions();
  });
  locationInput.addEventListener("focus", renderLocationOptions);
  get("ov-location-step").addEventListener("focusout", event => {
    if (!get("ov-location-step").contains(event.relatedTarget)) closeLocationOptions();
  });
  locationInput.addEventListener("keydown", event => {
    if (event.key === "ArrowDown" && !locationOptions.hidden) {
      event.preventDefault();
      locationOptions.firstElementChild?.focus();
    }
  });
  confirmLocationButton.addEventListener("click", () => acceptLocation(locationInput.value));
  for (const [field, onEnter] of [
    [scan, () => { if (!lookup) matchProduct(); }],
    [locationInput, () => acceptLocation(locationInput.value)],
    [good, () => focus(defective)],
    [defective, () => { if (!saveButton.disabled) form.requestSubmit(saveButton); }],
  ]) {
    field.addEventListener("keydown", event => {
      if (event.key !== "Enter" || event.isComposing) return;
      event.preventDefault();
      if (!pending && !field.matches(":disabled")) onEnter();
    });
  }
  good.addEventListener("focus", () => good.select());
  defective.addEventListener("focus", () => defective.select());

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (!product || !chosen || pending || saveButton.disabled) return;
    let goodQty, badQty;
    try {
      goodQty = readQty(good);
      badQty = readQty(defective);
      if (!goodQty && !badQty) {
        focus(good);
        throw new Error("正品和次品不能都为 0。");
      }
      if (mode === "OUT" && (goodQty > chosen.goodQty || badQty > chosen.badQty)) {
        throw new Error("下架件数不能超过该库位对应的正品或次品库存。");
      }
    } catch (error) {
      show(feedback, error.message, true);
      return;
    }
    const payload = {action: mode, customer_product: product.id, fnsku: product.fnsku, location: chosen.code, good_qty: goodQty, defective_qty: badQty};
    const signature = JSON.stringify(payload);
    const allControls = Array.from(form.querySelectorAll("button, input, select"));
    const oldState = allControls.map(field => field.disabled);
    let succeeded = false;
    pending = true;
    allControls.forEach(field => { field.disabled = true; });
    saveButton.textContent = "正在保存…";
    show(feedback, "");
    try {
      if (!previousSubmission || previousSubmission.signature !== signature) {
        previousSubmission = {signature, id: requestId()};
      }
      const result = await submitMovement(payload, previousSubmission.id);
      succeeded = true;
      show(feedback, result.message || "已保存，可继续扫描下一件商品。");
      refreshList();
    } catch (error) {
      show(feedback, error.message, true);
    } finally {
      allControls.forEach((field, index) => { field.disabled = oldState[index]; });
      pending = false;
      saveButton.textContent = mode === "IN" ? "确定上架" : "确定下架";
      if (succeeded) {
        resetEntry();
        if (window.parent !== window) {
          window.parent.postMessage({type: "wms-tab-dirty", dirty: false}, window.location.origin);
        }
        focus(scan);
      }
    }
  });
})();
