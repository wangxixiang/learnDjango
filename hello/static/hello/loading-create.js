(() => {
  "use strict";
  const form = document.getElementById("loading-create");
  if (!form) return;
  const get = name => form.querySelector(`[data-loading-${name}]`);
  const textarea = document.getElementById("loading-order-input");
  const tbody = get("orders"), save = get("save"), match = get("match");
  const orders = new Map();
  let matching = false, hideTimer;
  function element(tag, classes, text) {
    const node = document.createElement(tag);
    if (classes) node.className = classes;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function showFeedback(message, issues = [], error = false) {
    clearTimeout(hideTimer);
    const box = get("feedback"), content = get("feedback-content");
    box.classList.remove("alert-warning", "alert-success", "alert-danger");
    box.classList.add(error ? "alert-danger" : issues.length ? "alert-warning" : "alert-success");
    content.replaceChildren(element("div", "fw-semibold", message));
    if (issues.length) {
      const ul = element("ul", "mb-0 mt-2");
      for (const item of issues) ul.append(element("li", "", `${item.number}：${item.message}`));
      content.append(ul);
    }
    box.hidden = false;
    if (!issues.length && !error) hideTimer = setTimeout(() => { box.hidden = true; }, 3000);
  }
  get("feedback-close").addEventListener("click", () => { clearTimeout(hideTimer); get("feedback").hidden = true; });
  function total(order) {
    if (order.selection === null) return { boxes: order.box_count, pieces: order.pieces, valid: order.box_count > 0 };
    return order.cartons.reduce((t, group) => {
      const qty = order.selection.get(group.id);
      if (!Number.isInteger(qty) || qty < 0 || qty > group.count) t.valid = false;
      else { t.boxes += qty; t.pieces += qty * group.pieces; }
      return t;
    }, { boxes: 0, pieces: 0, valid: true });
  }
  function refreshTotals() {
    let boxes = 0, pieces = 0, valid = orders.size > 0;
    for (const order of orders.values()) {
      const t = total(order);
      order.boxCell.textContent = t.boxes;
      order.pieceCell.textContent = t.pieces;
      boxes += t.boxes;
      pieces += t.pieces;
      valid = valid && t.valid && t.boxes > 0;
    }
    get("summary").textContent = `${orders.size} 张出库单　${boxes} 箱　${pieces} 件`;
    save.disabled = matching || !valid;
    get("selection").value = JSON.stringify(Array.from(orders.values(), o => ({
      order_id: o.id,
      version: o.version,
      groups: o.selection === null ? null : Array.from(o.selection, ([id,count]) => ({id,count})).filter(g => g.count > 0)
    })));
  }
  function render() {
    tbody.replaceChildren();
    if (!orders.size) {
      const row = element("tr"), cell = element("td", "text-center text-body-secondary py-3", "请先匹配并添加出库单。");
      cell.colSpan = 4;
      row.append(cell);
      tbody.append(row);
    }
    for (const order of orders.values()) {
      const row = element("tr");
      const code = element("td", "fw-semibold ps-3", order.number);
      order.boxCell = element("td", "text-end");
      order.pieceCell = element("td", "text-end");
      const actions = element("td", "text-end pe-3");
      const remove = element("button", "btn btn-sm btn-outline-secondary ms-2", "移除");
      remove.type = "button";
      remove.setAttribute("aria-label", `移除 ${order.number}`);
      remove.addEventListener("click", () => { orders.delete(order.id); render(); });
      row.append(code, order.boxCell, order.pieceCell, actions);
      tbody.append(row);
      if (order.can_split && order.cartons.length) {
        const detailRow = element("tr"), detailCell = element("td", "px-3 pb-3");
        detailRow.id = `loading-split-${order.id}`;
        detailRow.hidden = order.selection === null;
        detailCell.colSpan = 4;
        const split = element("button", "btn btn-sm btn-outline-primary", detailRow.hidden ? "展开分车" : "恢复全装");
        split.type = "button";
        split.setAttribute("aria-controls", detailRow.id);
        split.setAttribute("aria-expanded", String(!detailRow.hidden));
        split.addEventListener("click", () => {
          order.selection = order.selection === null ? new Map(order.cartons.map(g => [g.id, g.count])) : null;
          render();
          if (order.selection !== null) document.getElementById(detailRow.id)?.querySelector("input")?.focus();
          else Array.from(tbody.querySelectorAll("button")).find(b => b.getAttribute("aria-controls") === detailRow.id)?.focus();
        });
        actions.append(split);
        if (!detailRow.hidden) {
          detailCell.append(element("p", "small text-body-secondary mb-2", "按箱组填写本车箱数，不装填 0。件数按每箱件数自动计算。"));
          const table = element("table", "table table-sm table-bordered mb-0 align-middle");
          const thead = element("thead"), cols = element("tr"), body = element("tbody");
          for (const label of ["箱组", "箱子尺寸（cm）", "总箱数", "剩余箱数", "每箱件数", "本车箱数"]) {
            const th = element("th", "", label); th.scope = "col"; cols.append(th);
          }
          thead.append(cols);
          for (const group of order.cartons) {
            const groupRow = element("tr"), countCell = element("td");
            const input = element("input", "form-control form-control-sm");
            input.type = "number"; input.min = 0; input.max = group.count; input.step = 1; input.required = true;
            input.style.maxWidth = "8rem";
            input.value = order.selection.get(group.id) ?? 0;
            input.setAttribute("aria-label", `${order.number} 箱组 ${group.number} 本车箱数`);
            input.addEventListener("input", () => {
              order.selection.set(group.id, input.valueAsNumber);
              refreshTotals();
            });
            countCell.append(input);
            groupRow.append(
              element("td", "", group.number || "—"), element("td", "", group.dimensions_display || "—"),
              element("td", "", group.total_count ?? "—"), element("td", "", group.count), element("td", "", group.pieces), countCell);
            body.append(groupRow);
          }
          table.append(thead, body);
          detailCell.append(table);
        }
        detailRow.append(detailCell);
        tbody.append(detailRow);
      } else {
        const note = element("span", "small text-body-secondary", "仅可按剩余整单装车");
        actions.append(note);
      }
      actions.append(remove);
    }
    refreshTotals();
  }
  function existing(id, data) {
    const order = {
      ...data,
      id,
      box_count: Number(data.box_count),
      pieces: Number(data.pieces),
      cartons: (data.cartons || []).map(g => ({ ...g, id: String(g.id), count: Number(g.count), pieces: Number(g.pieces) })),
      selection: null,
    };
    orders.set(id, order);
    return order;
  }
  function parseInitial(id) {
    try { return JSON.parse(document.getElementById(id)?.textContent || "null") || []; }
    catch { return []; }
  }
  const initialSelection = new Map(parseInitial("loading-initial-selection").map(o => [Number(o.order_id), o.groups]));
  for (const input of parseInitial("loading-initial-orders")) {
    const order = existing(Number(input.id), input);
    const selection = initialSelection.get(order.id);
    if (Array.isArray(selection) && order.can_split) {
      const chosen = new Map(selection.map(g => [String(g.id), Number(g.count)]));
      order.selection = new Map(order.cartons.map(g => [g.id, chosen.get(g.id) ?? 0]));
    }
  }
  match.addEventListener("click", async () => {
    if (matching) return;
    const numbers = [...new Set(textarea.value.split(/\r?\n|\r/).map(s => s.trim()).filter(Boolean))];
    if (!numbers.length) {
      showFeedback("请输入至少一个出库单号。", [], true);
      textarea.focus();
      return;
    }
    matching = true; match.disabled = true; refreshTotals();
    try {
      const response = await fetch(form.dataset.matchUrl, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": form.querySelector("[name=csrfmiddlewaretoken]").value},
        body: JSON.stringify({order_numbers: numbers})
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "匹配失败，请重试。");
      let added = 0, duplicate = 0;
      for (const data of result.orders || []) {
        const id = Number(data.id);
        if (orders.has(id)) { duplicate++; continue; }
        existing(id, data); added++;
      }
      const issues = result.issues || [];
      textarea.value = issues.map(o => o.number).join("\n");
      showFeedback(`已添加 ${added} 张出库单${duplicate ? `，跳过 ${duplicate} 张已添加的单` : ""}。`, issues);
    } catch (error) {
      showFeedback(error instanceof SyntaxError ? "无法匹配出库单，请刷新后重试。" : error.message, [], true);
    } finally {
      matching = false; match.disabled = false; render();
    }
  });
  form.addEventListener("submit", event => {
    if (save.disabled) { event.preventDefault(); return; }
    save.disabled = true;
  });
  render();
})();
