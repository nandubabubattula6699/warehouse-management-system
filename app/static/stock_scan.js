// Map location / Count location (/stock-scan, admin or manager). Scan a Part 2 spot, then add stock (Map) or count
// it blind (Count). Preview first; Apply sends exactly what was previewed (any edit needs a new preview).
// The server decides everything (app/stock_scan.py); this page only collects input. Values shown with textContent.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/stock_scan.test.js)
const ACTION_TEXT = {
  ADD_TO_ROW: "add to row", NEW_ROW: "new row", SET: "set to count", NO_CHANGE: "no change",
  SET_ZERO_DEACTIVATE: "set to 0 + hide row", DEACTIVATE: "hide row (0 pcs)",
};

function signedDiff(n) {
  if (n === null || n === undefined) return "";
  return n > 0 ? `+${n}` : String(n);
}

// Lines the person left completely empty are dropped; anything partly filled goes to the server to be checked.
function stockLinesFrom(rows) {
  return rows.filter(r => ["style", "color", "size", "pcs_per_box", "quantity"].some(k => String(r[k] || "").trim()))
    .map(r => ({ style: r.style.trim(), color: r.color.trim(), size: r.size.trim(),
                 pcs_per_box: r.pcs_per_box.trim(), quantity: r.quantity.trim() }));
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { ACTION_TEXT, signedDiff, stockLinesFrom };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("locForm")) {
  const $ = id => document.getElementById(id);
  let mode = "map";
  let spot = null;           // last loaded spot (code + rows)
  let previewed = null;      // JSON of the payload that was previewed and may be applied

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
    document.querySelectorAll(".mode-btn").forEach(b => {
      b.className = "mode-btn px-4 py-2 rounded-xl text-sm font-black " +
        (b.dataset.mode === m ? "bg-amber-500 text-slate-950" : "bg-slate-800 text-slate-200 border border-slate-700");
    });
    $("modeHelp").textContent = m === "map"
      ? "Map: put stock into a spot. The same style, color, size and pcs/box already there gets the pieces added; otherwise a new row."
      : "Count: count every row without seeing the records. The preview then shows before → counted; " +
        "a manager can apply differences up to 10 pcs per line, bigger ones need an admin.";
    if (spot) load(spot.code);
  }

  // A typed stock line (Map lines and Count's found lines).
  function lineEditor(box) {
    const row = el("div", "flex flex-wrap gap-2 items-center");
    const fields = {};
    [["style", "Style", "w-36"], ["color", "Color", "w-28"], ["size", "Size", "w-20"],
     ["pcs_per_box", "Pcs/box", "w-20"], ["quantity", "Qty", "w-20"]].forEach(([k, ph, w]) => {
      const i = el("input", `${inputCls} ${w}`);
      i.placeholder = ph;
      if (k === "pcs_per_box" || k === "quantity") { i.inputMode = "numeric"; i.classList.remove("uppercase"); }
      i.addEventListener("input", invalidate);
      fields[k] = i;
      row.appendChild(i);
    });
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

  async function load(raw) {
    message("");
    invalidate();
    $("preview").hidden = true;
    const code = window.Scanner.acceptLocation(raw);
    if (!code.value) { message(code.hint); return; }
    const res = await fetch(`/api/stock-scan/location?code=${encodeURIComponent(code.value)}&mode=${mode}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { $("spot").hidden = true; spot = null; message(data.detail || "Could not open the location"); return; }
    spot = data;
    $("spotCode").textContent = data.code;
    $("spotDesc").textContent = data.description;
    $("mapPane").hidden = mode !== "map";
    $("countPane").hidden = mode !== "count";
    $("note").value = "";
    if (mode === "map") {
      $("mapRows").textContent = "";
      $("mapRows").appendChild(data.rows.length
        ? table([["Style", r => r.style], ["Color", r => r.color], ["Size", r => r.size],
                 ["Pcs/box", r => r.pcs_per_box, true], ["Qty", r => r.quantity, true]], data.rows)
        : el("div", "text-sm text-slate-400", "No active stock here."));
      $("mapLines").textContent = "";
      lineEditor($("mapLines"));
    } else {
      const box = $("countRows");
      box.textContent = "";
      if (!data.rows.length) box.appendChild(el("div", "text-sm text-slate-400", "No rows on record here. Add what you find below."));
      data.rows.forEach(r => {
        const line = el("div", "flex flex-wrap items-center gap-2");
        line.appendChild(el("div", "flex-1 min-w-[12rem] font-mono text-sm",
          `${r.style} · ${r.color} · ${r.size}${r.pcs_per_box ? ` · ${r.pcs_per_box}/box` : ""}`));
        const i = el("input", `${inputCls} w-24 text-right`);
        i.inputMode = "numeric"; i.placeholder = "count"; i.dataset.itemId = r.id;
        i.addEventListener("input", invalidate);
        line.appendChild(i);
        box.appendChild(line);
      });
      $("foundLines").textContent = "";
    }
    $("spot").hidden = false;
  }

  function payload() {
    const base = { code: spot.code, note: $("note").value.trim() || null };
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
    const rows = p.lines.map(x => ({ ...x, _cls: x.errors.length ? "text-red-300" : x.goes_down ? "text-amber-300" : "" }));
    const cols = mode === "map"
      ? [["Action", x => ACTION_TEXT[x.action] || "fix", false], ["Style", x => x.style], ["Color", x => x.color],
         ["Size", x => x.size], ["Pcs/box", x => x.pcs_per_box, true], ["Before", x => x.before, true],
         ["After", x => x.after, true], ["", x => x.errors.join(" ")]]
      : [["Action", x => ACTION_TEXT[x.action] || "fix"], ["Style", x => x.style], ["Color", x => x.color],
         ["Size", x => x.size], ["Before", x => x.before, true], ["Counted", x => x.counted, true],
         ["Diff", x => signedDiff(x.diff) + (x.goes_down ? " ▼" : "") + (x.big ? " (admin)" : ""), true],
         ["", x => x.errors.join(" ")]];
    box.appendChild(el("div", "overflow-x-auto")).appendChild(table(cols, rows));
    if (mode === "map") {
      box.appendChild(el("div", "font-semibold", `${p.pieces_added} pcs to add in ${p.lines.length} line(s)`));
    } else {
      box.appendChild(el("div", "font-semibold",
        `Before ${p.pieces_before} pcs → counted ${p.pieces_counted} pcs · ${p.changes} change(s)`));
      const down = p.lines.filter(x => x.goes_down).length;
      if (down) box.appendChild(el("div", "text-amber-300 font-semibold", `▼ Pieces go down on ${down} line(s).`));
      if (p.needs_admin) {
        box.appendChild(el("div", "text-amber-300 font-semibold",
          `A line differs by more than ${p.limit} pcs: only an admin can apply this count.`));
      }
    }
    if (p.errors) box.appendChild(el("div", "text-red-300 font-semibold", `${p.errors} line(s) to fix. Nothing can be applied yet.`));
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
    const done = mode === "map" ? `Saved: ${data.pieces_added} pcs added at ${data.code}.`
      : `Saved: ${data.changes} change(s) at ${data.code} (${data.pieces_before} → ${data.pieces_counted} pcs).`;
    await load(data.code);
    const ok = el("div", "text-emerald-300 font-semibold", done);
    $("preview").textContent = "";
    $("preview").appendChild(ok);
    $("preview").hidden = false;
  });

  $("locForm").addEventListener("submit", ev => {
    ev.preventDefault();
    const v = $("locInput").value;
    $("locInput").value = "";
    load(v);
  });
  $("cameraBtn").addEventListener("click", () => window.Scanner.open({
    title: "Scan the location label", accept: window.Scanner.acceptLocation, onResult: code => load(code) }));
  $("mapAddLine").addEventListener("click", () => { lineEditor($("mapLines")); invalidate(); });
  $("countAddFound").addEventListener("click", () => { lineEditor($("foundLines")); invalidate(); });
  $("note").addEventListener("input", invalidate);
  document.querySelectorAll(".mode-btn").forEach(b => b.addEventListener("click", () => setMode(b.dataset.mode)));
  setMode("map");
}
