// Floor app (/floor), F4: "Take out", "Recount", "Move" for floor workers. Plan: docs/plans/floor-app.md.
// Take out: scan boxes (or a spot = all its boxes in stock), whole or "some pcs", a reason (+ order #) -> confirm.
// Recount (blind): scan the spot, every box seen, the loose pcs of each item -> "Spot done" (no expected numbers shown).
// Move: scan boxes, then the new spot -> confirm.
// The server checks everything again (app/floor_stock.py, app/box_stock.py) and refuses with the reason; nothing
// changes on an error. Uses scanner.js, floor.js (boxStateText) and floor_tasks.js (window.FloorKit), loaded first.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/floor_more.test.js)
const TAKE_OUT_REASONS = [
  { key: "PICKED", label: "Picked for order" },
  { key: "DAMAGED", label: "Damaged" },
  { key: "RTV", label: "Return to vendor" },
  { key: "CORRECTION", label: "Correction" },
];

function reasonLabel(key) {
  const r = TAKE_OUT_REASONS.find(x => x.key === key);
  return r ? r.label : "";
}

// Box or spot label (Take out, Move): anything else keeps the camera open with a plain hint.
function acceptBoxOrSpot(text) {
  const code = normalizeScanText(text);
  if (BOX_PATTERN.test(code) || LOCATION_PATTERN.test(code)) return { value: code };
  return { hint: "Not an Alexander label. Scan a box label or a spot label." };
}

function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }

// What stops "Take out" (null = ready).
function takeOutBlocker(list, reason, order) {
  if (!list.length) return "Scan at least one box.";
  if (!reason) return "Choose a reason.";
  if (reason === "PICKED" && !String(order || "").trim()) return "Enter the order #.";
  return null;
}

// Pcs of one list item: the whole box, or the "some pcs" picked.
function itemPieces(item) {
  if (!item.some) return item.pieces || 0;
  return item.some.reduce((n, l) => n + l.qty, 0);
}

function takeTotals(list) {
  return { boxes: list.length, pcs: list.reduce((n, i) => n + itemPieces(i), 0) };
}

function takeConfirmText(totals, reason, order) {
  const why = reason === "PICKED" ? `order ${String(order).trim()}` : reasonLabel(reason);
  return `Take out ${plural(totals.boxes, "box", "boxes")} (${totals.pcs} pcs) for ${why}?`;
}

// "Some pcs" inputs -> { lines: [{ line_no, qty }], errors }. values: { line_no: text }; boxLines: the box's lines.
function somePcs(boxLines, values) {
  const lines = [], errors = [];
  boxLines.forEach(l => {
    const t = String(values[l.line_no] === undefined || values[l.line_no] === null ? "" : values[l.line_no]).trim();
    if (t === "" || t === "0") return;
    if (!/^[0-9]+$/.test(t)) { errors.push(`${l.style} ${l.color} ${l.size}: pcs must be a whole number.`); return; }
    const qty = Number(t);
    if (qty > l.qty) { errors.push(`${l.style} ${l.color} ${l.size}: only ${l.qty} pcs in this box.`); return; }
    lines.push({ line_no: l.line_no, qty });
  });
  if (!errors.length && !lines.length) errors.push("Enter the pcs to take out of at least one line.");
  return { lines: errors.length ? [] : lines, errors };
}

// Recount: loose pcs typed per row ({ item_id: text }) -> { counts, missing: [row names] , errors }.
function looseCounts(rows, values) {
  const counts = [], missing = [], errors = [];
  rows.forEach(r => {
    const t = String(values[r.id] === undefined || values[r.id] === null ? "" : values[r.id]).trim();
    const name = `${r.style} ${r.color} ${r.size}`;
    if (t === "") missing.push(name);
    else if (!/^[0-9]+$/.test(t)) errors.push(`${name}: loose pcs must be a whole number (0 if none).`);
    else counts.push({ item_id: r.id, counted: Number(t) });
  });
  return { counts, missing, errors };
}

function moveConfirmText(totals, spot) {
  return `Move ${plural(totals.boxes, "box", "boxes")} (${totals.pcs} pcs) to ${spot}?`;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { TAKE_OUT_REASONS, reasonLabel, acceptBoxOrSpot, takeOutBlocker, itemPieces, takeTotals,
    takeConfirmText, somePcs, looseCounts, moveConfirmText };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("takeOutScreen") && window.FloorKit) {
  const K = window.FloorKit;
  const { el, button, api, detail, messageBox, BIG, PLAIN } = K;
  const $ = K.$;

  function summaryText(s) {
    if (!s || !s.line_count) return "";
    return s.mixed ? `MIXED · ${s.line_count} lines` : `${s.style} · ${s.color} · ${s.size_parts.join(" · ")}`;
  }

  // A scanned box: { code, state, location, pieces, text, lines } from /api/boxes/lookup, or { error }.
  async function lookupBox(code) {
    const r = await api(`/api/boxes/lookup?q=${encodeURIComponent(code)}`);
    if (r.status === 404) return { error: `${code}: this box number is not in the system.` };
    if (!r.ok) return { error: detail(r) };
    const d = r.data;
    return { code: d.code, state: d.state, location: d.location, pieces: d.summary.total, text: summaryText(d.summary), lines: d.lines };
  }

  function notInStock(b) {
    const st = boxStateText(b.state, b.location);
    return `${b.code} is ${st.label.toLowerCase()}: ${st.text} Only boxes in stock can be used here.`;
  }

  // A camera session in handheld mode whose answer card shows text + a running total line.
  function handheld(title, accept, onCode, footer, onClose) {
    let seq = 0;
    window.Scanner.open({
      title, continuous: true, accept, onCancel: onClose,
      onResult: async code => {
        const mine = ++seq;
        const panel = window.Scanner.card();
        const say = (text, tone) => {
          if (mine !== seq) return;
          panel.textContent = "";
          panel.appendChild(messageBox(text, tone));
          panel.appendChild(el("div", "text-center text-sm text-slate-300 pt-2", footer()));
          window.Scanner.showCard(true);
        };
        say(`Checking ${code}…`);
        try { await onCode(code, say); } catch (e) { say(e.message, "bad"); }
      },
    });
  }

  function listItem(code, sub, onRemove, extra) {
    const li = el("li", "rounded-2xl bg-slate-800 border border-slate-700 p-3 flex items-center gap-3");
    const info = el("div", "flex-1 min-w-0");
    info.appendChild(el("div", "font-mono font-black text-lg text-orange-300", code));
    info.appendChild(el("div", "text-sm text-slate-300 truncate", sub));
    li.appendChild(info);
    if (extra) li.appendChild(extra);
    const x = el("button", "w-12 h-12 rounded-xl bg-slate-700 text-2xl font-black shrink-0", "×");
    x.type = "button";
    x.setAttribute("aria-label", `Remove ${code}`);
    x.addEventListener("click", onRemove);
    li.appendChild(x);
    return li;
  }

  function done(bodyId, title, lines, again, againLabel) {
    const body = $(bodyId);
    body.textContent = "";
    body.dataset.stage = "done";
    body.appendChild(el("div", "text-5xl text-center pt-8", "✓"));
    body.appendChild(el("div", "text-3xl font-black text-center", title));
    lines.filter(Boolean).forEach(t => body.appendChild(el("div", "text-center text-lg text-slate-300", t)));
    body.appendChild(button(againLabel, "w-full " + BIG, again));
    body.appendChild(button("Home", "w-full " + PLAIN, K.goHome));
  }

  // ================================================= TAKE OUT
  const take = { list: [], reason: null, order: "" };

  function startTakeOut(boxCode) {
    K.showScreen("takeOutScreen");
    take.list = []; take.reason = null; take.order = "";
    renderTake();
    if (typeof boxCode === "string" && boxCode) { window.Scanner.close(); addTakeBox(boxCode, (t, tone) => renderTake(t, tone)); }
    else scanTake();
  }

  async function addTakeBox(code, say) {
    if (take.list.some(i => i.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
    const b = await lookupBox(code);
    if (b.error) { say(b.error, "bad"); return; }
    if (b.state !== "IN_STOCK") { say(notInStock(b) + " Not added.", "bad"); return; }
    if (take.list.some(i => i.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
    take.list.push({ code, spot: b.location, pieces: b.pieces, text: b.text, lines: b.lines, some: null });
    renderTake();
    say(`Added ${code} · ${b.pieces} pcs`, "ok");
  }

  async function addTakeSpot(code, say) {
    const r = await api(`/api/floor/spot?code=${encodeURIComponent(code)}`);
    if (!r.ok) { say(detail(r), "bad"); return; }
    let n = 0, pcs = 0;
    for (const b of r.data.box_list) {
      if (take.list.some(i => i.code === b.code)) continue;
      const box = await lookupBox(b.code);
      if (box.error || box.state !== "IN_STOCK") continue;
      take.list.push({ code: b.code, spot: code, pieces: box.pieces, text: box.text, lines: box.lines, some: null });
      n += 1; pcs += box.pieces;
    }
    renderTake();
    if (!r.data.box_list.length) say(`No boxes in stock at ${code}. Loose pieces (not in a box) are not taken.`, "bad");
    else say(`Added ${plural(n, "box", "boxes")} from ${code} (${pcs} pcs).` + (n < r.data.box_list.length ? " The others were already in the list." : ""), "ok");
  }

  function scanTake() {
    handheld("Take out: scan boxes or a spot", acceptBoxOrSpot,
      (code, say) => (LOCATION_PATTERN.test(code) ? addTakeSpot(code, say) : addTakeBox(code, say)),
      () => { const t = takeTotals(take.list); return `In the list: ${plural(t.boxes, "box", "boxes")} · ${t.pcs} pcs. Scan the next one, or Close.`; },
      () => renderTake());
  }

  function renderTake(text, tone) {
    const body = $("takeOutBody");
    body.textContent = "";
    body.dataset.stage = "list";
    if (text) body.appendChild(messageBox(text, tone));
    const t = takeTotals(take.list);
    body.appendChild(el("div", "text-lg font-bold", `To take out: ${plural(t.boxes, "box", "boxes")} · ${t.pcs} pcs`));
    const ul = el("ul", "space-y-2");
    take.list.forEach((item, i) => {
      const sub = item.some ? `Some pcs: ${itemPieces(item)} of ${item.pieces}` : `${item.text} · ${item.pieces} pcs`;
      const some = el("button", "h-12 px-3 rounded-xl bg-slate-700 text-sm font-black shrink-0", item.some ? "Whole box" : "Some pcs");
      some.type = "button";
      some.addEventListener("click", () => { if (item.some) { item.some = null; renderTake(); } else renderSome(i); });
      ul.appendChild(listItem(item.code, `${item.spot || ""} · ${sub}`, () => { take.list.splice(i, 1); renderTake(); }, some));
    });
    if (!take.list.length) ul.appendChild(el("li", "text-slate-400", "Scan the boxes to take out, or a spot label to take all its boxes."));
    body.appendChild(ul);
    body.appendChild(button("Scan boxes or a spot", "w-full " + PLAIN, scanTake));

    body.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-slate-400 pt-2", "Reason"));
    const grid = el("div", "grid grid-cols-2 gap-2");
    TAKE_OUT_REASONS.forEach(r => {
      const b = button(r.label, take.reason === r.key ? BIG : PLAIN, () => { take.reason = r.key; renderTake(); });
      b.setAttribute("aria-pressed", take.reason === r.key ? "true" : "false");
      grid.appendChild(b);
    });
    body.appendChild(grid);
    if (take.reason === "PICKED") {
      const l = el("label", "flex flex-col gap-1");
      l.appendChild(el("span", "text-xs font-bold uppercase tracking-wider text-slate-400", "Order #"));
      const inp = el("input", "tap w-full bg-slate-900 border border-slate-600 focus:border-orange-500 focus:outline-none rounded-xl px-3 text-xl font-bold text-white uppercase");
      inp.id = "takeOrder";
      inp.value = take.order;
      inp.maxLength = 50;
      inp.autocomplete = "off";
      inp.addEventListener("input", () => { take.order = inp.value; updateGo(); });
      l.appendChild(inp);
      body.appendChild(l);
    }
    const go = button(`Take out ${plural(t.boxes, "box", "boxes")}`, "w-full text-2xl " + BIG, askTake);
    go.id = "takeGo";
    body.appendChild(go);
    const note = el("div", "text-center text-sm text-amber-300 min-h-[1.25rem]");
    note.id = "takeNote";
    body.appendChild(note);
    body.appendChild(button("Cancel (nothing changes)", "w-full " + PLAIN, K.goHome));
    function updateGo() {
      const why = takeOutBlocker(take.list, take.reason, take.order);
      go.disabled = !!why;
      go.classList.toggle("opacity-40", !!why);
      note.textContent = why || "";
    }
    updateGo();
  }

  function renderSome(index) {
    const item = take.list[index];
    const body = $("takeOutBody");
    body.textContent = "";
    body.dataset.stage = "some";
    body.appendChild(el("div", "text-2xl font-black font-mono", item.code));
    body.appendChild(el("div", "text-slate-300", "Some pcs: how many of each line come out of this box?"));
    const inputs = {};
    item.lines.forEach(l => {
      const row = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-3 flex items-center gap-3");
      const info = el("div", "flex-1");
      info.appendChild(el("div", "font-mono font-bold", `${l.style} · ${l.color} · ${l.size}`));
      info.appendChild(el("div", "text-sm text-slate-400", `In the box: ${l.qty} pcs`));
      row.appendChild(info);
      const inp = el("input", "tap w-24 bg-slate-900 border border-slate-600 focus:border-orange-500 focus:outline-none rounded-xl px-2 text-xl font-bold text-white text-center");
      inp.inputMode = "numeric";
      inp.pattern = "[0-9]*";
      inp.setAttribute("aria-label", `Pcs of ${l.style} ${l.color} ${l.size}`);
      const had = item.some && item.some.find(s => s.line_no === l.line_no);
      inp.value = had ? String(had.qty) : "";
      inputs[l.line_no] = inp;
      row.appendChild(inp);
      body.appendChild(row);
    });
    const err = el("div");
    body.appendChild(err);
    body.appendChild(button("Use these pcs", "w-full text-xl " + BIG, () => {
      const values = {};
      Object.keys(inputs).forEach(k => { values[k] = inputs[k].value; });
      const r = somePcs(item.lines, values);
      if (r.errors.length) { err.textContent = ""; err.appendChild(messageBox(r.errors.join(" "), "bad")); return; }
      const total = r.lines.reduce((n, l) => n + l.qty, 0);
      item.some = total === item.pieces ? null : r.lines;     // all of it = the whole box
      renderTake();
    }));
    body.appendChild(button("Back (whole box)", "w-full " + PLAIN, () => { item.some = null; renderTake(); }));
  }

  function takeBody() {
    return { items: take.list.map(i => ({ code: i.code, lines: i.some })), reason: take.reason, order: take.order };
  }

  async function askTake() {
    const why = takeOutBlocker(take.list, take.reason, take.order);
    if (why) { renderTake(why, "bad"); return; }
    let r;
    try { r = await api("/api/floor/take-out/preview", takeBody()); } catch (e) { renderTake(e.message, "bad"); return; }
    if (!r.ok) { renderTake(detail(r), "bad"); return; }
    const bad = r.data.boxes.filter(b => b.errors.length);
    if (bad.length || !r.data.can_apply) {
      renderTake(bad.map(b => `${b.code}: ${b.errors.join(" ")}`).join(" ") + " Fix or remove these boxes (×). Nothing was changed.", "bad");
      return;
    }
    const body = $("takeOutBody");
    body.textContent = "";
    body.dataset.stage = "confirm";
    const totals = { boxes: r.data.box_count, pcs: r.data.pieces };
    body.appendChild(el("div", "text-3xl font-black text-center pt-6", takeConfirmText(totals, take.reason, take.order)));
    body.appendChild(el("div", "text-center text-slate-300", "The pieces leave the stock. Whole boxes become empty."));
    if (r.data.needs_review) body.appendChild(el("div", "text-center text-amber-300 font-bold", "More than 10 pcs: the office will review this take out."));
    body.appendChild(button("Yes, take out", "w-full text-2xl " + BIG, () => applyTake(r.data.plan_hash)));
    body.appendChild(button("No, go back", "w-full " + PLAIN, () => renderTake()));
  }

  let takingOut = false;
  async function applyTake(planHash) {
    if (takingOut) return;
    takingOut = true;
    let r;
    try { r = await api("/api/floor/take-out/apply", { ...takeBody(), plan_hash: planHash }); }
    catch (e) { takingOut = false; renderTake(e.message, "bad"); return; }
    takingOut = false;
    if (!r.ok) { renderTake(detail(r), "bad"); return; }
    const d = r.data;
    K.toast(`Taken out: ${plural(d.boxes, "box", "boxes")} · ${d.pieces} pcs`);
    done("takeOutBody", `Taken out: ${d.pieces} pcs`, [
      `${plural(d.boxes, "box", "boxes")} · ${d.reason}` + (d.order ? ` · order ${d.order}` : ""),
      d.emptied.length ? `${plural(d.emptied.length, "box", "boxes")} now empty` : "",
      d.review_flags ? "Sent to the office for review (more than 10 pcs)." : "",
    ], () => startTakeOut(), "Take out more");
    take.list = [];
  }

  // ================================================= RECOUNT (blind)
  const rc = { spot: null, rows: [], boxes: [], loose: {}, found: [] };

  function startRecount(spotCode) {
    K.showScreen("recountScreen");
    Object.assign(rc, { spot: null, rows: [], boxes: [], loose: {}, found: [] });
    recountIdle("Scan the spot (shelf) label.");
    if (typeof spotCode === "string" && spotCode) { window.Scanner.close(); loadRecountSpot(spotCode); } else scanRecountSpot();
  }

  function recountIdle(text, tone) {
    const body = $("recountBody");
    body.textContent = "";
    body.dataset.stage = "spot";
    body.appendChild(messageBox(text, tone));
    body.appendChild(button("Scan a spot", "w-full " + BIG, scanRecountSpot));
  }

  function scanRecountSpot() {
    window.Scanner.open({ title: "Recount: scan the spot", accept: acceptSpotLabel, onResult: code => loadRecountSpot(code) });
  }

  async function loadRecountSpot(code) {
    recountIdle(`Checking ${code}…`);
    let r;
    try { r = await api(`/api/floor/recount/spot?code=${encodeURIComponent(code)}`); } catch (e) { recountIdle(e.message, "bad"); return; }
    if (!r.ok) { recountIdle(detail(r), "bad"); return; }
    rc.spot = r.data.code;
    rc.description = r.data.description;
    rc.rows = r.data.rows;
    renderRecount();
    scanRecountBoxes();
  }

  function scanRecountBoxes() {
    handheld(`Recount ${rc.spot}: scan every box`, acceptBlankLabel, async (code, say) => {
      if (rc.boxes.some(b => b.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
      const b = await lookupBox(code);
      if (b.error) { say(b.error, "bad"); return; }
      if (!["IN_STOCK", "MISSING"].includes(b.state)) { say(notInStock(b) + " Not added.", "bad"); return; }
      if (rc.boxes.some(x => x.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
      rc.boxes.push({ code, text: b.text });
      renderRecount();
      say(`Seen ${code}`, "ok");
    }, () => `Boxes seen: ${rc.boxes.length}. Scan the next one, or Close to count the loose pieces.`, () => renderRecount());
  }

  function readLoose() {
    document.querySelectorAll("#recountBody [data-row]").forEach(i => { rc.loose[i.dataset.row] = i.value; });
    rc.found = [...document.querySelectorAll("#recountBody [data-found]")].map(div => {
      const v = f => div.querySelector(`[data-f="${f}"]`).value;
      return { style: v("style"), color: v("color"), size: v("size"), quantity: v("qty") };
    });
  }

  function numberInput(value, label) {
    const inp = el("input", "tap w-24 bg-slate-900 border border-slate-600 focus:border-orange-500 focus:outline-none rounded-xl px-2 text-xl font-bold text-white text-center");
    inp.inputMode = "numeric";
    inp.pattern = "[0-9]*";
    inp.value = value === undefined || value === null ? "" : value;
    inp.setAttribute("aria-label", label);
    return inp;
  }

  function renderRecount(text, tone) {
    const body = $("recountBody");
    body.textContent = "";
    body.dataset.stage = "list";
    const head = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-4");
    head.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", "Recount spot"));
    head.appendChild(el("div", "text-3xl font-black font-mono", rc.spot));
    if (rc.description) head.appendChild(el("div", "text-sm text-slate-300", rc.description));
    body.appendChild(head);
    if (text) body.appendChild(messageBox(text, tone));

    body.appendChild(el("div", "text-lg font-bold", `Boxes seen: ${rc.boxes.length}`));
    const ul = el("ul", "space-y-2");
    rc.boxes.forEach((b, i) => ul.appendChild(listItem(b.code, b.text, () => { readLoose(); rc.boxes.splice(i, 1); renderRecount(); })));
    body.appendChild(ul);
    body.appendChild(button("Scan boxes", "w-full " + PLAIN, () => { readLoose(); scanRecountBoxes(); }));

    body.appendChild(el("div", "text-lg font-bold pt-2", "Loose pieces (not in a box)"));
    body.appendChild(el("div", "text-sm text-slate-400", "Count what you see. 0 if there are none."));
    rc.rows.forEach(r => {
      const row = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-3 flex items-center gap-3");
      row.appendChild(el("div", "flex-1 font-mono font-bold", `${r.style} · ${r.color} · ${r.size}`));
      const inp = numberInput(rc.loose[r.id], `Loose pcs of ${r.style} ${r.color} ${r.size}`);
      inp.dataset.row = String(r.id);
      row.appendChild(inp);
      body.appendChild(row);
    });
    if (!rc.rows.length) body.appendChild(el("div", "text-slate-400", "No items on record here."));
    if (rc.rows.length) body.appendChild(button("No loose pieces (all 0)", "w-full " + PLAIN, () => {
      readLoose(); rc.rows.forEach(r => { rc.loose[r.id] = "0"; }); renderRecount();
    }));

    rc.found.forEach((f, i) => {
      const div = el("div", "rounded-2xl bg-slate-800 border border-amber-500 p-3 space-y-2");
      div.dataset.found = String(i);
      const top = el("div", "flex justify-between items-center");
      top.appendChild(el("span", "text-sm font-bold text-amber-300", "Item not in the list"));
      const x = el("button", "w-11 h-11 rounded-xl bg-slate-700 text-xl font-black", "×");
      x.type = "button";
      x.setAttribute("aria-label", "Remove this item");
      x.addEventListener("click", () => { readLoose(); rc.found.splice(i, 1); renderRecount(); });
      top.appendChild(x);
      div.appendChild(top);
      const grid = el("div", "grid grid-cols-2 gap-2");
      [["style", "Style"], ["color", "Color"], ["size", "Size"], ["qty", "Loose pcs"]].forEach(([k, label]) => {
        const inp = el("input", "tap w-full bg-slate-900 border border-slate-600 rounded-xl px-3 text-lg font-bold text-white " + (k === "qty" ? "" : "uppercase"));
        inp.dataset.f = k;
        inp.placeholder = label;
        inp.setAttribute("aria-label", label);
        inp.value = (k === "qty" ? f.quantity : f[k]) || "";
        if (k === "qty") inp.inputMode = "numeric";
        grid.appendChild(inp);
      });
      div.appendChild(grid);
      body.appendChild(div);
    });
    body.appendChild(button("+ Item not in the list", "w-full " + PLAIN, () => { readLoose(); rc.found.push({ style: "", color: "", size: "", quantity: "" }); renderRecount(); }));
    body.appendChild(button("Spot done", "w-full text-2xl " + BIG, spotDone));
    body.appendChild(button("Cancel (nothing changes)", "w-full " + PLAIN, K.goHome));
  }

  let recounting = false;
  async function spotDone() {
    if (recounting) return;
    readLoose();
    const loose = looseCounts(rc.rows, rc.loose);
    if (loose.errors.length) { renderRecount(loose.errors.join(" "), "bad"); return; }
    if (loose.missing.length) { renderRecount(`Enter the loose pcs of every item (0 if none): ${loose.missing.join(", ")}.`, "bad"); return; }
    const body = { code: rc.spot, counts: loose.counts, boxes: rc.boxes.map(b => b.code),
                   found: rc.found.map(f => ({ style: f.style, color: f.color, size: f.size, quantity: f.quantity })) };
    recounting = true;
    try {
      const p = await api("/api/floor/recount/preview", body);
      if (!p.ok) { renderRecount(detail(p), "bad"); return; }
      const d = p.data;
      const problems = [...d.problems, ...d.lines.map(l => `${l.style || "Item"} ${l.color || ""} ${l.size || ""}: ${l.errors.join(" ")}`),
                        ...d.boxes.filter(b => b.errors.length).map(b => `${b.code}: ${b.errors.join(" ")}`)];
      if (problems.length || !d.ok) { renderRecount(problems.join(" ") + " Nothing was changed.", "bad"); return; }
      if (!d.changes && !d.confirm_only) {
        done("recountBody", `${rc.spot} matches`, ["Your count matches the records. Nothing to change."], () => startRecount(), "Recount another spot");
        return;
      }
      const r = await api("/api/floor/recount/apply", { ...body, plan_hash: d.plan_hash });
      if (!r.ok) { renderRecount(detail(r), "bad"); return; }
      const a = r.data;
      done("recountBody", `${a.code} recounted`, [
        a.confirmed ? "Matches the records. Boxes marked counted." : `Changes recorded: ${a.changes}`,
        a.boxes_missing.length ? `Not seen, now MISSING: ${a.boxes_missing.join(", ")}` : "",
        a.boxes_found ? `Found here again: ${plural(a.boxes_found, "box", "boxes")}` : "",
        a.boxes_moved ? `Moved here from another spot: ${plural(a.boxes_moved, "box", "boxes")}` : "",
        a.review_flag ? `Difference of ${a.difference} pcs: sent to the office for review.` : "",
      ], () => startRecount(), "Recount another spot");
    } catch (e) {
      renderRecount(e.message, "bad");
    } finally {
      recounting = false;
    }
  }

  // ================================================= MOVE
  const mv = { boxes: [], spot: null };

  function mvTotals() { return { boxes: mv.boxes.length, pcs: mv.boxes.reduce((n, b) => n + b.pieces, 0) }; }

  function startMove(boxCode) {
    K.showScreen("moveScreen");
    mv.boxes = []; mv.spot = null;
    renderMove();
    if (typeof boxCode === "string" && boxCode) { window.Scanner.close(); addMoveBox(boxCode, (t, tone) => renderMove(t, tone)).then(() => scanMove()); }
    else scanMove();
  }

  async function addMoveBox(code, say) {
    if (mv.boxes.some(b => b.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
    const b = await lookupBox(code);
    if (b.error) { say(b.error, "bad"); return; }
    if (b.state !== "IN_STOCK") { say(notInStock(b) + " Not added.", "bad"); return; }
    if (mv.boxes.some(x => x.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
    mv.boxes.push({ code, from: b.location, pieces: b.pieces, text: b.text });
    renderMove();
    say(`Added ${code} (at ${b.location}) · ${b.pieces} pcs. Scan more boxes, then the new spot.`, "ok");
  }

  function scanMove() {
    handheld("Move: scan boxes, then the new spot", acceptBoxOrSpot, async (code, say) => {
      if (BOX_PATTERN.test(code)) { await addMoveBox(code, say); return; }
      if (!mv.boxes.length) { say("Scan the boxes first, then the new spot.", "bad"); return; }
      window.Scanner.close();
      askMove(code);
    }, () => { const t = mvTotals(); return `To move: ${plural(t.boxes, "box", "boxes")} · ${t.pcs} pcs. Scan the new spot when done.`; },
    () => renderMove());
  }

  function renderMove(text, tone) {
    const body = $("moveBody");
    body.textContent = "";
    body.dataset.stage = "list";
    if (text) body.appendChild(messageBox(text, tone));
    const t = mvTotals();
    body.appendChild(el("div", "text-lg font-bold", `To move: ${plural(t.boxes, "box", "boxes")} · ${t.pcs} pcs`));
    const ul = el("ul", "space-y-2");
    mv.boxes.forEach((b, i) => ul.appendChild(listItem(b.code, `at ${b.from} · ${b.text} · ${b.pieces} pcs`, () => { mv.boxes.splice(i, 1); renderMove(); })));
    if (!mv.boxes.length) ul.appendChild(el("li", "text-slate-400", "Scan the boxes to move, then the new spot label."));
    body.appendChild(ul);
    body.appendChild(button("Scan boxes, then the new spot", "w-full " + (mv.boxes.length ? PLAIN : BIG), scanMove));
    if (mv.boxes.length) body.appendChild(button("Scan the new spot", "w-full text-xl " + BIG, () => window.Scanner.open({
      title: "Move: scan the new spot", accept: acceptSpotLabel, onResult: code => askMove(code),
    })));
    body.appendChild(button("Cancel (nothing changes)", "w-full " + PLAIN, K.goHome));
  }

  async function askMove(spot) {
    mv.spot = spot;
    renderMove(`Checking ${spot}…`);
    let r;
    try { r = await api("/api/floor/move/preview", { code: spot, boxes: mv.boxes.map(b => b.code) }); } catch (e) { renderMove(e.message, "bad"); return; }
    if (!r.ok) { renderMove(detail(r), "bad"); return; }
    const bad = r.data.boxes.filter(b => b.errors.length);
    if (bad.length || !r.data.can_apply) {
      renderMove(bad.map(b => `${b.code}: ${b.errors.join(" ")}`).join(" ") + " Remove these boxes (×) and try again. Nothing was changed.", "bad");
      return;
    }
    const totals = { boxes: r.data.boxes.length, pcs: r.data.pieces_moved };
    const body = $("moveBody");
    body.textContent = "";
    body.dataset.stage = "confirm";
    body.appendChild(el("div", "text-3xl font-black text-center pt-6", moveConfirmText(totals, r.data.code)));
    body.appendChild(button("Yes, move them", "w-full text-2xl " + BIG, () => applyMove(r.data.code, r.data.plan_hash, totals)));
    body.appendChild(button("No, go back", "w-full " + PLAIN, () => renderMove()));
  }

  let moving = false;
  async function applyMove(spot, planHash, totals) {
    if (moving) return;
    moving = true;
    let r;
    try { r = await api("/api/floor/move/apply", { code: spot, boxes: mv.boxes.map(b => b.code), plan_hash: planHash }); }
    catch (e) { moving = false; renderMove(e.message, "bad"); return; }
    moving = false;
    if (!r.ok) { renderMove(detail(r), "bad"); return; }
    K.toast(`Moved ${plural(r.data.boxes_moved, "box", "boxes")} to ${r.data.code}`);
    done("moveBody", `Moved to ${r.data.code}`, [`${plural(r.data.boxes_moved, "box", "boxes")} · ${totals.pcs} pcs`], () => startMove(), "Move more");
    mv.boxes = [];
  }

  // ------------------------------------------------ built-in scanner mode (floor_hardware.js)
  // A trigger scan on this screen while its scanner is closed: reopen the step's scanner and hand it the code.
  function resumeTakeOut(code) {
    const action = resumeAction($("takeOutBody").dataset.stage, takingOut);
    if (action === "hold") return "hold";
    if (action === "restart") startTakeOut(); else scanTake();
    window.Scanner.feed(code);
    return "ok";
  }

  function resumeRecount(code) {
    const action = resumeAction($("recountBody").dataset.stage, recounting);
    if (action === "hold") return "hold";
    if (action === "restart" || !rc.spot) startRecount();
    else { readLoose(); scanRecountBoxes(); }          // keep the loose pcs typed so far
    window.Scanner.feed(code);
    return "ok";
  }

  function resumeMove(code) {
    const action = resumeAction($("moveBody").dataset.stage, moving);
    if (action === "hold") return "hold";
    if (action === "restart") startMove(); else scanMove();
    window.Scanner.feed(code);
    return "ok";
  }

  // ------------------------------------------------ wiring
  $("takeOutBtn").addEventListener("click", () => startTakeOut());
  $("recountBtn").addEventListener("click", () => startRecount());
  $("moveBtn").addEventListener("click", () => startMove());
  ["takeOutDone", "recountDone", "moveDone"].forEach(id => $(id).addEventListener("click", K.goHome));
  window.FloorTasks = Object.assign(window.FloorTasks || {}, { startTakeOut, startRecount, startMove });
  window.FloorTasks.resume = Object.assign(window.FloorTasks.resume || {},
    { takeOutScreen: resumeTakeOut, recountScreen: resumeRecount, moveScreen: resumeMove });
}
