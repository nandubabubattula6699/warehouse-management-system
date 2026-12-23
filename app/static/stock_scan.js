// Map location / Count location (/stock-scan, admin or manager). Scan a Part 2 spot, then add stock (Map) or count
// it blind (Count). Both can scan boxes (LPN labels). Preview first; Apply sends exactly what was previewed (any edit
// needs a new preview). The server decides everything (app/box_stock.py); this page only collects input.
// Values are shown with textContent.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/stock_scan.test.js)
const ACTION_TEXT = {
  ADD_TO_ROW: "add to row", NEW_ROW: "new row", SET: "set to count", NO_CHANGE: "no change",
  SET_ZERO_DEACTIVATE: "set to 0 + hide row", DEACTIVATE: "hide row (0 pcs)",
};
const BOX_ACTION_TEXT = {
  ALREADY_HERE: "already here (no change)", MOVE: "move here", FOUND: "found (was missing): pieces come back",
  COUNTED: "counted here",
};
const BOX_RE = /^LPN[0-9]{8}$/;

function signedDiff(n) {
  if (n === null || n === undefined) return "";
  return n > 0 ? `+${n}` : String(n);
}

// Lines the person left completely empty are dropped; anything partly filled goes to the server to be checked.
function stockLinesFrom(rows) {
  return rows.filter(r => ["style", "color", "size", "pcs_per_box", "boxes", "quantity"].some(k => String(r[k] || "").trim()))
    .map(r => {
      const line = { style: r.style.trim(), color: r.color.trim(), size: r.size.trim(),
                     pcs_per_box: r.pcs_per_box.trim(), quantity: r.quantity.trim() };
      if (r.boxes !== undefined) line.boxes = r.boxes.trim();
      return line;
    });
}

// Boxes x Pcs/box when both are whole numbers above 0 (the Qty field fills in; the person can still raise it for loose
// pieces). Anything else: null (Qty is left as typed).
function qtyFromBoxes(boxes, pcs) {
  const b = String(boxes || "").trim(), p = String(pcs || "").trim();
  if (!/^[0-9]+$/.test(b) || !/^[0-9]+$/.test(p)) return null;
  const n = Number(b) * Number(p);
  return n > 0 ? String(n) : null;
}

// A scanned / typed box number joins the list once. -> { list, hint }
function addScannedBox(list, raw) {
  const code = String(raw || "").trim().replace(/\/+$/, "").split("/").pop().trim().toUpperCase();
  if (!BOX_RE.test(code)) return { list, hint: "That is not a box label (LPN + 8 digits)." };
  if (list.includes(code)) return { list, hint: `${code} is already in the list.` };
  return { list: [...list, code], hint: "" };
}

function boxSummaryText(summary) {
  if (!summary) return "";
  const head = summary.mixed ? `MIXED · ${summary.line_count} lines` : `${summary.style} · ${summary.color}`;
  return `${head} · ${summary.size_parts.join(" · ")}`;
}

// Preview card for a Map / Count line: { title, badge, tone, fields, errors } (rendered by preview_cards.js).
function lineCard(x, mode) {
  const title = [x.style, x.color, x.size].filter(Boolean).join(" · ");
  const badge = x.errors.length ? "fix" : ACTION_TEXT[x.action] || "";
  const tone = x.errors.length ? "error" : x.goes_down || x.big ? "warn" : "ok";
  const fields = mode === "map"
    ? [["Pcs/box", x.pcs_per_box], ["Boxes", x.boxes], ["Qty", x.quantity], ["Row", x.before === null ? "" : `${x.before} → ${x.after}`]]
    : [["Before", x.before], ["Boxes in", x.boxes_in || ""], ["Loose", x.loose], ["In boxes", x.in_boxes || ""],
       ["Counted", x.counted], ["Difference", x.diff === null ? "" : signedDiff(x.diff) + (x.goes_down ? " ▼" : "") + (x.big ? " (admin)" : "")]];
  return { title, badge, tone, fields, errors: x.errors };
}

// Preview card for a scanned box.
function boxCard(b) {
  return {
    title: b.code, badge: b.errors.length ? "fix" : BOX_ACTION_TEXT[b.action] || "",
    tone: b.errors.length ? "error" : b.action === "MOVE" || b.action === "FOUND" ? "info" : "ok",
    fields: [["From", b.from || ""], ["Contents", boxSummaryText(b.summary)], ["Pcs", b.summary ? b.pieces : ""]],
    errors: b.errors,
  };
}

// "No loose pieces": the value every loose-pcs field gets (the person taps the button; nothing is filled otherwise).
const NO_LOOSE = "0";

if (typeof module !== "undefined" && module.exports) {
  module.exports = { ACTION_TEXT, BOX_ACTION_TEXT, signedDiff, stockLinesFrom, qtyFromBoxes, addScannedBox, lineCard,
                     boxCard, boxSummaryText, NO_LOOSE };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("locForm")) {
  const $ = id => document.getElementById(id);
  let mode = "map";
  let spot = null;           // last loaded spot (code + rows)
  let previewed = null;      // JSON of the payload that was previewed and may be applied
  let scanned = [];          // box numbers scanned at this spot

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  }
  const inputCls = "bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-sm font-mono uppercase";

  function message(text) { $("message").textContent = text || ""; $("message").hidden = !text; }
  function invalidate() { previewed = null; $("applyBtn").disabled = true; }

  function setMode(m) {
    mode = m;
    const banner = $("modeBanner");
    banner.textContent = m === "map" ? "MAP · add stock" : "COUNT · blind count";
    banner.className = "rounded-2xl px-4 py-3 text-center text-2xl font-black tracking-widest " +
      (m === "map" ? "bg-amber-500 text-slate-950" : "bg-sky-600 text-white");
    document.querySelectorAll(".mode-btn").forEach(b => {
      b.className = "mode-btn px-4 py-2 rounded-xl text-sm font-black " +
        (b.dataset.mode === m ? "bg-amber-500 text-slate-950" : "bg-slate-800 text-slate-200 border border-slate-700");
    });
    $("modeHelp").textContent = m === "map"
      ? "Map: put stock into a spot. Typed lines add pieces (same style, color, size and pcs/box → that row; otherwise a new row). " +
        "Scanned boxes from another spot are moved here; a missing box that turns up brings its pieces back."
      : "Count: scan every box at the spot and type the loose pieces of every row, without seeing the records. " +
        "The preview then shows before → counted; boxes not scanned become MISSING. " +
        "A manager can apply differences up to 10 pcs per line, bigger ones need an admin.";
    $("boxHelp").textContent = m === "map"
      ? "Boxes already here change nothing. Boxes from another spot are moved here with their pieces."
      : "Scan EVERY box here. A box recorded here that is not scanned becomes MISSING and its pieces come off the count.";
    if (spot) load(spot.code);
  }

  // A typed stock line (Map lines with a Boxes field, and Count's found lines).
  function lineEditor(box, withBoxes) {
    const row = el("div", "flex flex-wrap gap-2 items-center");
    const fields = {};
    const cols = [["style", "Style", "w-36"], ["color", "Color", "w-28"], ["size", "Size", "w-20"],
                  ["pcs_per_box", "Pcs/box", "w-20"]];
    if (withBoxes) cols.push(["boxes", "Boxes", "w-20"]);
    cols.push(["quantity", "Qty", "w-20"]);
    cols.forEach(([k, ph, w]) => {
      const i = el("input", `${inputCls} ${w}`);
      i.placeholder = ph;
      if (["pcs_per_box", "boxes", "quantity"].includes(k)) { i.inputMode = "numeric"; i.classList.remove("uppercase"); }
      i.addEventListener("input", invalidate);
      fields[k] = i;
      row.appendChild(i);
    });
    if (withBoxes) {
      const fill = () => {
        const q = qtyFromBoxes(fields.boxes.value, fields.pcs_per_box.value);
        if (q !== null) fields.quantity.value = q;
      };
      fields.boxes.addEventListener("input", fill);
      fields.pcs_per_box.addEventListener("input", fill);
    }
    const del = el("button", "text-xs text-red-300 underline", "remove");
    del.type = "button";
    del.addEventListener("click", () => { row.remove(); invalidate(); });
    row.appendChild(del);
    row._fields = fields;
    box.appendChild(row);
    fields.style.focus();
  }
  function readLines(box) {
    return stockLinesFrom([...box.children].map(r => Object.fromEntries(
      Object.entries(r._fields).map(([k, i]) => [k, i.value]))));
  }

  function table(cols, rows) {
    const t = el("table", "w-full text-sm");
    const h = t.createTHead().insertRow();
    cols.forEach(([label, , right]) => h.appendChild(el("th", `py-1 pr-3 text-[11px] uppercase text-slate-400 ${right ? "text-right" : "text-left"}`, label)));
    const body = t.createTBody();
    rows.forEach(r => {
      const tr = body.insertRow();
      tr.className = "border-t border-slate-800 " + (r._cls || "");
      cols.forEach(([, get, right]) => tr.appendChild(el("td", `py-1 pr-3 ${right ? "text-right" : ""}`, get(r))));
    });
    return t;
  }

  const boxText = boxSummaryText;

  // ---------------------------------------------------------------- scanned boxes
  function renderScanned() {
    const list = $("boxList");
    list.textContent = "";
    scanned.forEach(code => {
      const chip = el("span", "inline-flex items-center gap-2 bg-slate-800 border border-slate-700 rounded-lg px-2 py-1 font-mono text-sm");
      chip.appendChild(el("span", "", code));
      const x = el("button", "text-xs text-red-300", "✕");
      x.type = "button";
      x.title = "Remove";
      x.addEventListener("click", () => { scanned = scanned.filter(c => c !== code); renderScanned(); invalidate(); });
      chip.appendChild(x);
      list.appendChild(chip);
    });
    if (!scanned.length) list.appendChild(el("span", "text-xs text-slate-500", "No boxes scanned."));
  }
  function addBox(raw) {
    const r = addScannedBox(scanned, raw);
    $("boxHint").textContent = r.hint;
    if (r.list !== scanned) { scanned = r.list; renderScanned(); invalidate(); }
  }
  function scanBoxes() {   // keeps scanning: one box after the other, until Cancel
    window.Scanner.open({
      title: `Scan box labels (${scanned.length} so far)`, accept: window.Scanner.acceptBox,
      onResult: code => { addBox(code); setTimeout(scanBoxes, 350); },
    });
  }

  async function load(raw) {
    message("");
    invalidate();
    $("preview").hidden = true;
    const code = window.Scanner.acceptLocation(raw);
    if (!code.value) { message(code.hint); return; }
    const res = await fetch(`/api/stock-scan/location?code=${encodeURIComponent(code.value)}&mode=${mode}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { $("spot").hidden = true; spot = null; message(data.detail || "Could not open the location"); return; }
    if (!spot || spot.code !== data.code) scanned = [];
    spot = data;
    $("spotCode").textContent = data.code;
    $("spotDesc").textContent = data.description;
    $("mapPane").hidden = mode !== "map";
    $("countPane").hidden = mode !== "count";
    $("note").value = "";
    $("boxHint").textContent = "";
    renderScanned();
    if (mode === "map") {
      $("mapRows").textContent = "";
      $("mapRows").appendChild(data.rows.length
        ? table([["Style", r => r.style], ["Color", r => r.color], ["Size", r => r.size],
                 ["Pcs/box", r => r.pcs_per_box, true], ["Qty", r => r.quantity, true],
                 ["In boxes", r => r.in_boxes || "", true]], data.rows)
        : el("div", "text-sm text-slate-400", "No active stock here."));
      const boxes = $("mapBoxes");
      boxes.textContent = "";
      (data.boxes || []).forEach(b => {
        const line = el("div", "font-mono");
        line.appendChild(el("span", "font-black text-amber-400 mr-2", b.code));
        if (b.state !== "IN_STOCK") line.appendChild(el("span", "text-xs font-bold text-red-400 mr-2", b.state));
        line.appendChild(el("span", "text-slate-300", `${boxText(b.summary)} (${b.summary.total} pcs)`));
        boxes.appendChild(line);
      });
      $("mapLines").textContent = "";
      lineEditor($("mapLines"), true);
    } else {
      const box = $("countRows");
      box.textContent = "";
      if (!data.rows.length) box.appendChild(el("div", "text-sm text-slate-400", "No rows on record here. Scan boxes and add loose pieces you find below."));
      data.rows.forEach(r => {
        const line = el("div", "flex flex-wrap items-center gap-2");
        line.appendChild(el("div", "flex-1 min-w-[12rem] font-mono text-sm",
          `${r.style} · ${r.color} · ${r.size}${r.pcs_per_box ? ` · ${r.pcs_per_box}/box` : ""}`));
        const i = el("input", `${inputCls} w-24 text-right`);
        i.inputMode = "numeric"; i.placeholder = "loose pcs"; i.dataset.itemId = r.id;
        i.addEventListener("input", invalidate);
        line.appendChild(i);
        box.appendChild(line);
      });
      $("foundLines").textContent = "";
    }
    $("spot").hidden = false;
  }

  function payload() {
    const base = { code: spot.code, note: $("note").value.trim() || null, boxes: [...scanned] };
    if (mode === "map") return { ...base, lines: readLines($("mapLines")) };
    const counts = [...$("countRows").querySelectorAll("input[data-item-id]")]
      .map(i => ({ item_id: Number(i.dataset.itemId), counted: i.value.trim() }));
    return { ...base, counts, found: readLines($("foundLines")) };
  }

  function showPreview(p) {
    const box = $("preview");
    box.textContent = "";
    box.hidden = false;
    (p.problems || []).forEach(t => box.appendChild(el("div", "text-red-300 font-semibold", t)));
    const cards = el("div", "grid gap-2 sm:grid-cols-2");
    p.lines.forEach(x => cards.appendChild(window.PreviewCards.makeCard(lineCard(x, mode))));
    (p.boxes || []).forEach(b => cards.appendChild(window.PreviewCards.makeCard(boxCard(b))));
    if (cards.children.length) box.appendChild(cards);
    if ((p.not_scanned || []).length) {
      box.appendChild(el("h3", "text-xs font-bold uppercase text-amber-300 pt-2",
        `Recorded here, not scanned: ${p.not_scanned.length} box(es) will become MISSING`));
      p.not_scanned.forEach(b => box.appendChild(el("div", "text-amber-300 font-mono",
        `${b.code} · ${boxText(b.summary)} (${b.pieces} pcs)`)));
    }
    if ((p.still_missing || []).length) {
      box.appendChild(el("div", "text-slate-400 text-xs", `Already missing from here: ${p.still_missing.join(", ")}`));
    }
    if (mode === "map") {
      const parts = [`${p.pieces_added} pcs to add`];
      if (p.pieces_moved) parts.push(`${p.pieces_moved} pcs moved here in boxes`);
      if (p.new_boxes) parts.push(`${p.new_boxes} new box label(s)`);
      box.appendChild(el("div", "font-semibold", parts.join(" · ")));
    } else {
      box.appendChild(el("div", "font-semibold",
        `Before ${p.pieces_before} pcs${p.pieces_moved_in ? ` + ${p.pieces_moved_in} in boxes found from elsewhere` : ""}` +
        ` → counted ${p.pieces_counted} pcs · ${p.changes} change(s)`));
      const down = p.lines.filter(x => x.goes_down).length;
      if (down) box.appendChild(el("div", "text-amber-300 font-semibold", `▼ Pieces go down on ${down} line(s).`));
      if (p.needs_admin) {
        box.appendChild(el("div", "text-amber-300 font-semibold",
          `A line differs by more than ${p.limit} pcs: only an admin can apply this count.`));
      }
      if (p.confirm_only) {
        box.appendChild(el("div", "text-emerald-300 font-semibold",
          "Everything matches. Confirm count records the count on every scanned box (no stock change)."));
      }
    }
    if (p.errors) box.appendChild(el("div", "text-red-300 font-semibold", `${p.errors} line(s) or box(es) to fix. Nothing can be applied yet.`));
  }

  async function printLabels(codes, btn, size, start) {
    const win = window.open("", "_blank");   // opened on the tap, so phones don't block it
    try {
      const res = await fetch("/api/boxes/labels.pdf", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ codes, size, start: size === "6240" ? start : null }) });
      if (!res.ok) {
        let detail = `Printing failed (${res.status})`;
        try { detail = (await res.json()).detail || detail; } catch (e) { /* not JSON */ }
        throw new Error(detail);
      }
      const url = URL.createObjectURL(await res.blob());
      if (win) win.location.href = url; else window.location.href = url;
      btn.disabled = true;
      btn.textContent = "Printed (a reprint is on the Label boxes page, with a reason)";
    } catch (e) {
      if (win) win.close();
      message(e.message);
    }
  }

  $("previewBtn").addEventListener("click", async () => {
    if (!spot) return;
    invalidate();
    const body = payload();
    const res = await fetch(`/api/stock-scan/${mode}/preview`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { message(data.detail || "Preview failed"); return; }
    message("");
    showPreview(data);
    $("applyBtn").textContent = data.confirm_only ? "Confirm count" : "Apply";
    if (data.can_apply) {
      previewed = JSON.stringify({ ...body, plan_hash: data.plan_hash });
      $("applyBtn").disabled = false;
    }
  });

  $("applyBtn").addEventListener("click", async () => {
    if (!previewed) return;
    const sent = JSON.parse(previewed);
    const { plan_hash, ...now } = sent;
    if (JSON.stringify(payload()) !== JSON.stringify(now)) { invalidate(); message("Changed since the preview: preview again."); return; }
    $("applyBtn").disabled = true;
    const res = await fetch(`/api/stock-scan/${mode}/apply`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: previewed });
    const data = await res.json().catch(() => ({}));
    invalidate();
    if (!res.ok) { message(data.detail || "Apply failed. Nothing was changed."); return; }
    const extra = [];
    if (data.boxes_moved) extra.push(`${data.boxes_moved} box(es) moved here`);
    if (data.boxes_found) extra.push(`${data.boxes_found} missing box(es) found`);
    if ((data.boxes_missing || []).length) extra.push(`now MISSING: ${data.boxes_missing.join(", ")}`);
    $("applyBtn").textContent = "Apply";
    const done = (mode === "map" ? `Saved: ${data.pieces_added} pcs added at ${data.code}.`
      : data.confirmed ? `Count confirmed at ${data.code}: ${data.boxes_counted} box(es) recorded as counted, no stock change.`
      : `Saved: ${data.changes} change(s) at ${data.code} (${data.pieces_before} → ${data.pieces_counted} pcs).`) +
      (extra.length ? ` ${extra.join(" · ")}.` : "");
    scanned = [];
    await load(data.code);
    $("preview").textContent = "";
    $("preview").appendChild(el("div", "text-emerald-300 font-semibold", done));
    if ((data.new_boxes || []).length) {
      const codes = data.new_boxes;
      $("preview").appendChild(el("div", "text-sm", `New boxes: ${codes.join(", ")}`));
      const btn = el("button", "bg-amber-500 hover:bg-amber-400 text-slate-950 font-black px-4 py-2 rounded-lg text-sm disabled:opacity-40",
        `Print ${codes.length} box label(s)`);
      btn.type = "button";
      // Label size: 4 x 2 in thermal, or an Avery 6240 sheet starting at position 1-30 (1 = top left).
      const size = el("select", "bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-sm mr-2");
      [["4x2", "4 x 2 in (thermal)"], ["6240", "Avery 6240 sheet"]].forEach(([v, t]) => {
        const o = el("option", "", t);
        o.value = v;
        size.appendChild(o);
      });
      const start = el("input", "w-16 bg-slate-950 border border-slate-700 rounded-lg px-2 py-2 text-sm mr-2");
      Object.assign(start, { type: "number", min: 1, max: 30, value: 1, title: "Start at position (1 = top left)" });
      start.style.display = "none";
      size.addEventListener("change", () => { start.style.display = size.value === "6240" ? "" : "none"; });
      btn.addEventListener("click", () => printLabels(codes, btn, size.value, start.value));
      const row = el("div", "flex flex-wrap items-center gap-1");
      row.append(size, start, btn);
      $("preview").appendChild(row);
    }
    $("preview").hidden = false;
  });

  $("locForm").addEventListener("submit", ev => {
    ev.preventDefault();
    const v = $("locInput").value;
    $("locInput").value = "";
    load(v);
  });
  $("boxForm").addEventListener("submit", ev => {
    ev.preventDefault();
    addBox($("boxInput").value);
    $("boxInput").value = "";
  });
  $("cameraBtn").addEventListener("click", () => window.Scanner.open({
    title: "Scan the location label", accept: window.Scanner.acceptLocation, onResult: code => load(code) }));
  $("boxCameraBtn").addEventListener("click", scanBoxes);
  $("mapAddLine").addEventListener("click", () => { lineEditor($("mapLines"), true); invalidate(); });
  $("noLooseBtn").addEventListener("click", () => {
    $("countRows").querySelectorAll("input[data-item-id]").forEach(i => { i.value = NO_LOOSE; });
    invalidate();
  });
  $("countAddFound").addEventListener("click", () => { lineEditor($("foundLines"), false); invalidate(); });
  $("note").addEventListener("input", invalidate);
  document.querySelectorAll(".mode-btn").forEach(b => b.addEventListener("click", () => setMode(b.dataset.mode)));
  // Opened from the floor app: /stock-scan?mode=count&code=R3-S5-L2 (the spot is loaded, nothing else is filled in).
  const params = new URLSearchParams(window.location.search);
  setMode(params.get("mode") === "count" ? "count" : "map");
  if (params.get("code")) load(params.get("code"));
}
