// Part 2 locations: row-size workbook -> preview (read only) -> apply exactly that preview.
// Every value from the file is shown with textContent (never innerHTML), so a cell can't inject markup.

let fileData = null;      // { filename, data_base64 }
let lastPlanHash = null;  // apply only what was previewed
let lastPreview = null;   // the import preview (its warnings go into the confirm dialog)

function el(tag, cls, txt) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (txt !== undefined && txt !== null) e.textContent = String(txt);
  return e;
}

function showToast(msg, kind) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.className = "fixed bottom-4 right-4 max-w-md px-4 py-3 rounded-xl text-sm font-semibold shadow-xl " +
    (kind === "error" ? "bg-red-600 text-white" : "bg-emerald-500 text-slate-950");
  t.hidden = false;
  setTimeout(() => { t.hidden = true; }, 6000);
}

async function loadSummary() {
  const box = document.getElementById("summary");
  try {
    const res = await fetch("/api/locations/summary");
    const data = await res.json();
    if (!res.ok) { box.textContent = data.detail || "Could not load"; return; }
    if (!data.length) { box.textContent = "No Part 2 locations yet."; return; }
    box.textContent = "";
    data.forEach(r => box.appendChild(el("div", "", `${r.type}${r.area ? " / " + r.area : ""}: ${r.count} ${r.active ? "active" : "deactivated"}`)));
  } catch (e) {
    box.textContent = "Could not load";
  }
}

function countBox(label, n, cls) {
  const d = el("div", "rounded-xl border border-slate-800 p-3 " + (cls || ""));
  d.appendChild(el("div", "text-2xl font-black", n));
  d.appendChild(el("div", "text-[10px] uppercase text-slate-400", label));
  return d;
}

function listBlock(title, items, cls) {
  const wrap = el("div", "rounded-xl border p-3 " + cls);
  wrap.appendChild(el("div", "font-bold mb-1", `${title} (${items.length})`));
  const ul = el("ul", "list-disc pl-5 space-y-0.5 max-h-48 overflow-y-auto");
  items.forEach(i => ul.appendChild(el("li", "", i)));
  wrap.appendChild(ul);
  return wrap;
}

function renderPreview(p) {
  document.getElementById("previewSection").hidden = false;
  const counts = document.getElementById("counts");
  counts.textContent = "";
  counts.appendChild(countBox("spots in the table", p.target_total));
  counts.appendChild(countBox("active now", p.existing_active));
  counts.appendChild(countBox("to create", p.create_count, "text-emerald-300"));
  counts.appendChild(countBox("to reactivate", p.reactivate.length, "text-sky-300"));
  counts.appendChild(countBox("to deactivate", p.deactivate.length, "text-amber-300"));

  const problems = document.getElementById("problems");
  problems.textContent = "";
  if ((p.warnings || []).length) problems.appendChild(listBlock("WARNING: this file undoes changes made on this page", p.warnings, "border-amber-400 bg-amber-500/10 text-amber-100"));
  if (p.errors.length) problems.appendChild(listBlock("Errors in the file: fix them in the workbook", p.errors, "border-red-500/50 text-red-200"));
  if (p.unconfirmed.length) problems.appendChild(listBlock("Lines not marked OK: check them, then write OK in the last column", p.unconfirmed, "border-amber-500/50 text-amber-200"));
  if (p.blocked.length) problems.appendChild(listBlock("Spots that would be deactivated but still hold stock: refused", p.blocked, "border-red-500/50 text-red-200"));
  if (p.stock_outside_table.length) problems.appendChild(listBlock("Stock today at spots outside this table (not changed; handled when rows are linked)", p.stock_outside_table, "border-slate-600 text-slate-300"));

  const tbody = document.getElementById("perRow");
  tbody.textContent = "";
  p.per_row.forEach(r => {
    const tr = el("tr", "border-t border-slate-800");
    [r.row, r.shelf_sections ?? "", r.shelf_levels ?? r.levels ?? "", r.ground_front ?? "", r.ground_back ?? "", r.spots]
      .forEach((v, i) => tr.appendChild(el("td", i === 0 ? "py-1 pr-3" : "text-right pr-3", v)));
    tbody.appendChild(tr);
  });
  const specials = Object.entries(p.specials || {}).map(([c, keep]) => `${c}: ${keep ? "keep" : "not wanted"}`);

  const lists = document.getElementById("lists");
  lists.textContent = "";
  if (specials.length) lists.appendChild(el("div", "text-slate-300", "Special spots: " + specials.join(", ")));
  if (p.create.length) lists.appendChild(el("div", "text-slate-400", `First codes to create: ${p.create.join(", ")}${p.create_count > p.create.length ? " …" : ""}`));
  if ((p.switched_off || []).length) lists.appendChild(listBlock("Switched off in this file (stay off)", p.switched_off, "border-slate-600 text-slate-300"));
  if ((p.create_off || []).length) lists.appendChild(listBlock("Created switched off (new spots listed as switched off)", p.create_off, "border-slate-600 text-slate-300"));
  if (p.reactivate.length) lists.appendChild(listBlock("To reactivate", p.reactivate, "border-sky-500/40 text-sky-200"));
  if (p.deactivate.length) lists.appendChild(listBlock("To deactivate", p.deactivate, "border-amber-500/40 text-amber-200"));

  lastPlanHash = p.can_apply ? p.plan_hash : null;
  document.getElementById("applyBtn").disabled = !p.can_apply;
  document.getElementById("applyHint").textContent = p.can_apply
    ? "Applies exactly the counts above, in one step. Each change is recorded with your name."
    : (p.errors.length || p.unconfirmed.length || p.blocked.length ? "Not possible until the problems above are fixed." : "Nothing to change.");
}

async function post(url, body) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  return { res, data };
}

document.getElementById("fileInput").addEventListener("change", (ev) => {
  const f = ev.target.files[0];
  fileData = null;
  lastPlanHash = null;
  lastPreview = null;
  document.getElementById("previewSection").hidden = true;
  document.getElementById("applyBtn").disabled = true;
  document.getElementById("previewBtn").disabled = !f;
  if (!f) return;
  const reader = new FileReader();
  reader.onload = () => { fileData = { filename: f.name, data_base64: String(reader.result) }; };
  reader.readAsDataURL(f);
});

document.getElementById("previewBtn").addEventListener("click", async () => {
  if (!fileData) { showToast("Choose the workbook first", "error"); return; }
  const { res, data } = await post("/api/locations/import/preview", fileData);
  if (!res.ok) { showToast(data.detail || "Preview failed", "error"); return; }
  lastPreview = data;
  renderPreview(data);
});

document.getElementById("applyBtn").addEventListener("click", async () => {
  if (!fileData || !lastPlanHash) return;
  const n = document.getElementById("counts").innerText.replace(/\s+/g, " ");
  const warn = (lastPreview && lastPreview.warnings && lastPreview.warnings.length)
    ? "\n\nWARNING: this file undoes changes made on this page:\n- " + lastPreview.warnings.join("\n- ") : "";
  if (!confirm("Apply this preview to the live locations?\n\n" + n + warn + "\n\nSpots are never deleted; every change is recorded with your name.")) return;
  const { res, data } = await post("/api/locations/import/apply", { ...fileData, plan_hash: lastPlanHash });
  if (!res.ok) { showToast(data.detail || "Apply failed: nothing was changed", "error"); return; }
  showToast(`Done: ${data.created} created, ${data.reactivated} reactivated, ${data.deactivated} deactivated`, "success");
  lastPlanHash = null;
  document.getElementById("applyBtn").disabled = true;
  loadSummary();
});

// ---- D0: deactivate empty Part 2 rows
let emptyPlan = null;

function rowLine(r) {
  return `${r.style} · ${r.color || ""} · ${r.size || ""} · ${r.location} → ${r.code} · ${r.quantity} pcs`;
}

async function getJson(url) {
  const res = await fetch(url);
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  return { res, data };
}

document.getElementById("emptyPreviewBtn").addEventListener("click", async () => {
  const { res, data } = await getJson("/api/locations/empty-rows/preview");
  if (!res.ok) { showToast(data.detail || "Preview failed", "error"); return; }
  emptyPlan = data;
  const box = document.getElementById("emptyResult");
  box.textContent = "";
  box.appendChild(listBlock("Always deactivated: spot no longer exists", data.outside.map(rowLine), "border-amber-500/40 text-amber-200"));
  const wrap = el("div", "rounded-xl border border-sky-500/40 p-3 text-sky-200");
  wrap.appendChild(el("div", "font-bold mb-1", `At spots that still exist, only if ticked (${data.inside.length})`));
  const list = el("div", "space-y-0.5 max-h-48 overflow-y-auto");
  data.inside.forEach(r => {
    const label = el("label", "flex items-center gap-2");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.className = "empty-include";
    cb.value = String(r.id);
    label.appendChild(cb);
    label.appendChild(el("span", "", rowLine(r)));
    list.appendChild(label);
  });
  wrap.appendChild(list);
  box.appendChild(wrap);
  box.hidden = false;
  const can = data.outside.length > 0 || data.inside.length > 0;
  document.getElementById("emptyApplyBtn").disabled = !can;
  document.getElementById("emptyHint").textContent = can ? "" : "No empty Part 2 rows.";
});

document.getElementById("emptyApplyBtn").addEventListener("click", async () => {
  if (!emptyPlan) return;
  const include = [...document.querySelectorAll(".empty-include:checked")].map(cb => parseInt(cb.value, 10));
  const n = emptyPlan.outside.length + include.length;
  if (!n) { showToast("Nothing selected", "error"); return; }
  if (!confirm(`Deactivate ${n} Part 2 row(s) at qty 0 (${emptyPlan.outside.length} at old spots + ${include.length} ticked)?\n\nEach one is recorded with your name. Rows are never deleted.`)) return;
  const { res, data } = await post("/api/locations/empty-rows/apply", { plan_hash: emptyPlan.plan_hash, include_ids: include });
  if (!res.ok) { showToast(data.detail || "Nothing was changed", "error"); return; }
  showToast(`Deactivated ${data.deactivated} row(s)`, "success");
  emptyPlan = null;
  document.getElementById("emptyApplyBtn").disabled = true;
  document.getElementById("emptyResult").hidden = true;
});

// ---- D1 / D2: link Part 2 stock to locations
let linkPlan = null;

document.getElementById("linkPreviewBtn").addEventListener("click", async () => {
  const { res, data } = await getJson("/api/locations/link/preview");
  if (!res.ok) { showToast(data.detail || "Report failed", "error"); return; }
  linkPlan = data;
  const box = document.getElementById("linkResult");
  box.textContent = "";
  const counts = el("div", "grid grid-cols-2 md:grid-cols-5 gap-3 text-center");
  counts.appendChild(countBox("will be linked", data.counts.will_link, "text-emerald-300"));
  counts.appendChild(countBox("pieces in them", data.will_link_pieces, "text-emerald-300"));
  counts.appendChild(countBox("already linked", data.counts.linked_ok));
  counts.appendChild(countBox("no spot, with stock", data.counts.unmatched_stock, data.counts.unmatched_stock ? "text-red-300" : ""));
  counts.appendChild(countBox("no spot, at qty 0", data.counts.unmatched_empty));
  box.appendChild(counts);
  box.appendChild(el("div", "text-slate-300", `After linking: ${data.linked_after.rows} rows / ${data.linked_after.pieces} pcs linked. ` +
    "Per row: " + data.per_row.map(r => `Row ${r.row}: ${r.rows} / ${r.pieces}`).join(" · ")));
  if (data.unmatched_stock.length) box.appendChild(listBlock("Rows WITH STOCK and no active spot: fix these first (refused)", data.unmatched_stock.map(rowLine), "border-red-500/50 text-red-200"));
  if (data.linked_other.length) box.appendChild(listBlock("Linked to a different spot: check these first (refused)", data.linked_other.map(r => rowLine(r) + ` · linked to ${r.linked_to}`), "border-red-500/50 text-red-200"));
  if (data.unmatched_empty.length) box.appendChild(listBlock("At qty 0 with no spot (skipped; see step 4)", data.unmatched_empty.map(rowLine), "border-slate-600 text-slate-300"));
  box.hidden = false;
  document.getElementById("linkApplyBtn").disabled = !data.can_apply;
  document.getElementById("linkHint").textContent = data.can_apply ? "" :
    (data.counts.will_link ? "Not possible until the red lists are empty." : "Nothing to link.");
});

document.getElementById("linkApplyBtn").addEventListener("click", async () => {
  if (!linkPlan) return;
  if (!confirm(`Link ${linkPlan.counts.will_link} Part 2 row(s) (${linkPlan.will_link_pieces} pcs) to their locations?\n\nQuantities do not change. Each link is recorded with your name.`)) return;
  const { res, data } = await post("/api/locations/link/apply", { plan_hash: linkPlan.plan_hash });
  if (!res.ok) { showToast(data.detail || "Nothing was changed", "error"); return; }
  showToast(`Linked ${data.linked} row(s), ${data.pieces} pcs. Linked in total: ${data.linked_after.rows} rows / ${data.linked_after.pieces} pcs`, "success");
  linkPlan = null;
  document.getElementById("linkApplyBtn").disabled = true;
  loadLinkRuns();
});

// ---- D2 undo: unlink a whole link run (default: the last one) or every row at one location
let unlinkPlan = null;

async function loadLinkRuns() {
  const sel = document.getElementById("unlinkRun");
  const { res, data } = await getJson("/api/locations/unlink/runs");
  if (!res.ok) return;
  sel.textContent = "";
  sel.appendChild(el("option", "", data.length ? "Link run…" : "No link runs yet"));
  sel.firstChild.value = "";
  data.forEach((r, i) => {
    const o = el("option", "", `${i === 0 ? "Last run: " : ""}${r.run} · ${r.rows} rows · ${r.by} · ${String(r.at).replace("T", " ").slice(0, 16)}`);
    o.value = r.run;
    sel.appendChild(o);
  });
  if (data.length) sel.value = data[0].run;
}

document.getElementById("unlinkPreviewBtn").addEventListener("click", async () => {
  const run = document.getElementById("unlinkRun").value;
  const code = document.getElementById("unlinkCode").value.trim();
  if (!!run === !!code) { showToast("Choose a link run OR type one location code", "error"); return; }
  const qs = run ? `run=${encodeURIComponent(run)}` : `code=${encodeURIComponent(code)}`;
  const { res, data } = await getJson(`/api/locations/unlink/preview?${qs}`);
  if (!res.ok) { showToast(data.detail || "Preview failed", "error"); return; }
  unlinkPlan = data;
  const box = document.getElementById("unlinkResult");
  box.textContent = "";
  box.appendChild(listBlock(`Will be unlinked (${data.pieces} pcs; quantities unchanged)`, data.will_unlink.map(rowLine), "border-red-500/40 text-red-200"));
  if (data.skipped.length) box.appendChild(listBlock("Skipped: changed since that run", data.skipped.map(r => rowLine(r) + ` · now: ${r.now}`), "border-slate-600 text-slate-300"));
  box.hidden = false;
  document.getElementById("unlinkApplyBtn").disabled = !data.can_apply;
});

document.getElementById("unlinkApplyBtn").addEventListener("click", async () => {
  if (!unlinkPlan) return;
  if (!confirm(`Unlink ${unlinkPlan.will_unlink.length} row(s)?\n\nQuantities do not change. Each unlink is recorded with your name.`)) return;
  const body = { plan_hash: unlinkPlan.plan_hash, run: unlinkPlan.run, code: unlinkPlan.code };
  const { res, data } = await post("/api/locations/unlink/apply", body);
  if (!res.ok) { showToast(data.detail || "Nothing was changed", "error"); return; }
  showToast(`Unlinked ${data.unlinked} row(s)${data.skipped ? `, ${data.skipped} skipped` : ""}`, "success");
  unlinkPlan = null;
  document.getElementById("unlinkApplyBtn").disabled = true;
  document.getElementById("unlinkResult").hidden = true;
  loadLinkRuns();
});

// Admin-only sections (workbook import, empty rows, link, unlink): shown to admins only; their APIs refuse others.
(async () => {
  const { res, data } = await getJson("/api/auth/me");
  const isAdmin = res.ok && data.user && String(data.user.role || "").toUpperCase() === "ADMIN";
  document.querySelectorAll(".admin-only").forEach(s => { s.hidden = !isAdmin; });
  if (isAdmin) loadLinkRuns();
})();

// Size, and for Avery 6240 sheets the first label position (1 = top left), for every print button.
function labelSize() {
  const size = document.getElementById("labelSize").value;
  const start = document.getElementById("labelStart").value.trim() || "1";
  return `size=${encodeURIComponent(size)}` + (size === "6240" ? `&start=${encodeURIComponent(start)}` : "");
}
document.getElementById("labelSize").addEventListener("change", () => {
  document.getElementById("labelStartWrap").style.display =
    document.getElementById("labelSize").value === "6240" ? "flex" : "none";
});

document.querySelectorAll(".label-btn").forEach(btn => btn.addEventListener("click", () => {
  const kind = btn.dataset.label;
  let qs = "all=true";
  if (kind === "code" || kind === "row") {
    const v = document.getElementById(kind === "code" ? "labelCode" : "labelRow").value.trim();
    if (!v) { showToast(kind === "code" ? "Type a code first" : "Type a row number, WALL or SPECIAL", "error"); return; }
    qs = `${kind}=${encodeURIComponent(v)}`;
  }
  window.open(`/api/locations/labels.pdf?${qs}&${labelSize()}`, "_blank");
}));

document.getElementById("testLabelBtn").addEventListener("click", () => {
  window.open(`/api/locations/labels/test.pdf?${labelSize()}`, "_blank");
});

// ---------------------------------------------------------------- print many: check first, then print exactly that
let checkedCodes = null;   // the text that was checked; printing needs a fresh check after any change

function manyText() { return document.getElementById("manyCodes").value.trim(); }

function resetMany() {
  checkedCodes = null;
  document.getElementById("manyPrintBtn").disabled = true;
}
document.getElementById("manyCodes").addEventListener("input", resetMany);

document.getElementById("tickLoadBtn").addEventListener("click", async () => {
  const row = document.getElementById("tickRow").value.trim();
  if (!row) { showToast("Type a row number, WALL or SPECIAL", "error"); return; }
  const res = await fetch(`/api/locations/codes?row=${encodeURIComponent(row)}`);
  const data = await res.json().catch(() => ({}));
  const box = document.getElementById("tickList");
  box.textContent = "";
  if (!res.ok) { showToast(data.detail || "Could not load the spots", "error"); box.hidden = true; return; }
  if (!data.length) { box.textContent = "No spots in this row."; box.hidden = false; return; }
  const chosen = new Set(manyText().toUpperCase().split(/[\s,;]+/).filter(Boolean));
  data.forEach(spot => {
    const label = el("label", "flex items-center gap-1" + (spot.active ? "" : " text-slate-500 line-through"));
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.disabled = !spot.active;
    cb.checked = chosen.has(spot.code);
    cb.addEventListener("change", () => {
      const parts = manyText().split(/[\s,;]+/).filter(Boolean).filter(c => c.toUpperCase() !== spot.code);
      if (cb.checked) parts.push(spot.code);
      document.getElementById("manyCodes").value = parts.join(", ");
      resetMany();
    });
    label.title = spot.description + (spot.active ? "" : " (deactivated)");
    label.appendChild(cb);
    label.appendChild(el("span", "", spot.code));
    box.appendChild(label);
  });
  box.hidden = false;
});

document.getElementById("manyCheckBtn").addEventListener("click", async () => {
  const text = manyText();
  const out = document.getElementById("manyResult");
  resetMany();
  if (!text) { showToast("Type codes or ranges, or tick spots", "error"); return; }
  const res = await fetch(`/api/locations/labels/selection?codes=${encodeURIComponent(text)}`);
  const data = await res.json().catch(() => ({}));
  out.textContent = "";
  out.hidden = false;
  if (!res.ok) { out.appendChild(el("div", "text-red-300", data.detail || "Check failed")); return; }
  out.appendChild(el("div", "font-bold " + (data.can_print ? "text-emerald-300" : "text-amber-300"),
    `${data.count} label(s) to print` + (data.count > data.max ? ` - more than ${data.max}: split the selection` : "")));
  if (data.errors.length) out.appendChild(listBlock("Not understood: fix these first", data.errors, "border-red-500/50 text-red-200"));
  if (data.missing.length) out.appendChild(listBlock("No such spot (not printed)", data.missing, "border-amber-500/50 text-amber-200"));
  if (data.inactive.length) out.appendChild(listBlock("Deactivated (not printed)", data.inactive, "border-slate-600 text-slate-300"));
  if (data.print.length) out.appendChild(el("div", "text-slate-400 font-mono", data.print.slice(0, 60).join(", ") + (data.print.length > 60 ? " …" : "")));
  if (data.can_print) {
    checkedCodes = text;
    document.getElementById("manyPrintBtn").disabled = false;
  }
});

document.getElementById("manyPrintBtn").addEventListener("click", () => {
  if (checkedCodes === null || checkedCodes !== manyText()) { resetMany(); showToast("Check again first", "error"); return; }
  window.open(`/api/locations/labels.pdf?codes=${encodeURIComponent(checkedCodes)}&${labelSize()}`, "_blank");
});

// ---------------------------------------------------------------- spots: layout, add (bigger rectangle), switch off / on
let layout = null;
const $id = id => document.getElementById(id);

async function loadLayout() {
  const { res, data } = await getJson("/api/locations/layout");
  if (!res.ok) { showToast(data.detail || "Could not load the layout", "error"); return null; }
  layout = data;
  return data;
}

$id("layoutBtn").addEventListener("click", async () => {
  const d = await loadLayout();
  if (!d) return;
  const box = $id("layoutBox");
  box.textContent = "";
  const table = el("table", "w-full text-xs");
  const head = el("tr", "text-slate-400 uppercase");
  ["Row", "Shelf sections", "Shelf levels", "Ground front", "Ground back", "Spots", "Switched off"]
    .forEach((h, i) => head.appendChild(el("th", i ? "text-right pr-3" : "text-left py-1 pr-3", h)));
  table.appendChild(head);
  d.rows.forEach(r => {
    const tr = el("tr", "border-t border-slate-800");
    [r.row, r.shelf_sections, r.shelf_levels, r.ground_front, r.ground_back, r.spots, r.switched_off]
      .forEach((v, i) => tr.appendChild(el("td", i ? "text-right pr-3" : "py-1 pr-3", v)));
    table.appendChild(tr);
  });
  const wall = el("tr", "border-t border-slate-800");
  ["Wall", "", "", `front ${d.wall.front}`, `back ${d.wall.back}`, d.wall.front + d.wall.back, d.wall.switched_off]
    .forEach((v, i) => wall.appendChild(el("td", i ? "text-right pr-3" : "py-1 pr-3", v)));
  table.appendChild(wall);
  box.appendChild(table);
  box.appendChild(el("div", "text-slate-300", `${d.active} of ${d.total} spots switched on. Special spots: ` +
    d.specials.map(s => `${s.code} ${s.active ? "on" : (s.exists ? "off" : "not made")}`).join(", ")));
  if (d.switched_off.length) box.appendChild(listBlock("Switched off", d.switched_off, "border-slate-600 text-slate-300"));
  if (d.gaps.length) box.appendChild(listBlock("Missing inside a row's rectangle (the next add or import creates them)", d.gaps, "border-amber-500/50 text-amber-200"));
  box.hidden = false;
});

// Add: row number or WALL, then the new (bigger) size.
let addPlan = null, addBody = null;
function isWall() { return $id("addRow").value.trim().toUpperCase() === "WALL"; }
function syncAddFields() {
  $id("addRowFields").style.display = isWall() ? "none" : "flex";
  $id("addWallFields").style.display = isWall() ? "flex" : "none";
}
function resetAdd() { addPlan = null; addBody = null; $id("addApplyBtn").disabled = true; }
$id("addRow").addEventListener("input", () => { syncAddFields(); resetAdd(); });
["addSections", "addLevels", "addGf", "addGb", "addWf", "addWb"].forEach(id => $id(id).addEventListener("input", resetAdd));

$id("addLoadBtn").addEventListener("click", async () => {
  const row = $id("addRow").value.trim().toUpperCase();
  if (!row) { showToast("Type a row number or WALL", "error"); return; }
  const d = await loadLayout();
  if (!d) return;
  syncAddFields();
  if (row === "WALL") {
    $id("addWf").value = d.wall.front;
    $id("addWb").value = d.wall.back;
  } else {
    const r = d.rows.find(x => String(x.row) === row) || { shelf_sections: 0, shelf_levels: 0, ground_front: 0, ground_back: 0 };
    $id("addSections").value = r.shelf_sections;
    $id("addLevels").value = r.shelf_levels;
    $id("addGf").value = r.ground_front;
    $id("addGb").value = r.ground_back;
    if (!d.rows.find(x => String(x.row) === row)) showToast(`Row ${row} has no spots yet: type its size`, "success");
  }
  resetAdd();
});

$id("addPreviewBtn").addEventListener("click", async () => {
  resetAdd();
  const row = $id("addRow").value.trim().toUpperCase();
  if (!row) { showToast("Type a row number or WALL", "error"); return; }
  const body = isWall()
    ? { row, wall_front: $id("addWf").value, wall_back: $id("addWb").value }
    : { row, shelf_sections: $id("addSections").value, shelf_levels: $id("addLevels").value,
        ground_front: $id("addGf").value, ground_back: $id("addGb").value };
  body.note = $id("addNote").value.trim() || null;
  const { res, data } = await post("/api/locations/spots/add/preview", body);
  const out = $id("addResult");
  out.textContent = "";
  out.hidden = false;
  if (!res.ok) { out.appendChild(el("div", "text-red-300", data.detail || "Preview failed")); return; }
  const names = isWall() ? ["wall front", "wall back"] : ["shelf sections", "shelf levels", "ground front", "ground back"];
  out.appendChild(el("div", "text-slate-300", (isWall() ? "Wall" : `Row ${data.row}`) + ": " +
    names.map((n, i) => `${n} ${data.before[i]} → ${data.after[i]}`).join(" · ")));
  if (data.errors.length) out.appendChild(listBlock("Not possible", data.errors, "border-red-500/50 text-red-200"));
  if (data.create.length) out.appendChild(listBlock("New spots to create", data.create, "border-emerald-500/40 text-emerald-200"));
  if (data.switched_off_stay_off.length) out.appendChild(listBlock("Switched off, stay off", data.switched_off_stay_off, "border-slate-600 text-slate-300"));
  if (data.can_apply) { addPlan = data; addBody = body; $id("addApplyBtn").disabled = false; }
});

$id("addApplyBtn").addEventListener("click", async () => {
  if (!addPlan) return;
  if (!confirm(`Create ${addPlan.create.length} new spot(s)?\n\n${addPlan.create.slice(0, 40).join(", ")}${addPlan.create.length > 40 ? " …" : ""}\n\nEach is recorded with your name. Spots that are not really there can be switched off afterwards.`)) return;
  const { res, data } = await post("/api/locations/spots/add/apply",
    { ...addBody, note: $id("addNote").value.trim() || null, plan_hash: addPlan.plan_hash });
  if (!res.ok) { showToast(data.detail || "Nothing was changed", "error"); resetAdd(); return; }
  showToast(`Created ${data.created} spot(s). Print their labels above; download the layout again before the next import.`, "success");
  $id("manyCodes").value = data.codes.join(", ");
  resetMany();
  resetAdd();
  $id("addResult").hidden = true;
  loadSummary();
});

// Switch off / on: codes and ranges, a reason, preview first.
let switchPlan = null, switchBody = null;
function resetSwitch() { switchPlan = null; switchBody = null; $id("switchApplyBtn").disabled = true; }
$id("switchCodes").addEventListener("input", resetSwitch);
$id("switchOn").addEventListener("change", resetSwitch);

$id("switchPreviewBtn").addEventListener("click", async () => {
  resetSwitch();
  const codes = $id("switchCodes").value.trim();
  if (!codes) { showToast("Type codes or ranges", "error"); return; }
  const body = { codes, on: $id("switchOn").value === "on" };
  const { res, data } = await post("/api/locations/spots/switch/preview", body);
  const out = $id("switchResult");
  out.textContent = "";
  out.hidden = false;
  if (!res.ok) { out.appendChild(el("div", "text-red-300", data.detail || "Preview failed")); return; }
  const verb = data.on ? "switched on" : "switched off";
  out.appendChild(el("div", "font-bold " + (data.can_apply ? "text-emerald-300" : "text-amber-300"), `${data.switch.length} spot(s) to be ${verb}`));
  if (data.errors.length) out.appendChild(listBlock("Not possible", data.errors, "border-red-500/50 text-red-200"));
  if (data.blocked.length) out.appendChild(listBlock("Still holds stock or boxes: refused (move or deactivate them first)", data.blocked, "border-red-500/50 text-red-200"));
  if (data.missing.length) out.appendChild(listBlock("No such spot", data.missing, "border-amber-500/50 text-amber-200"));
  if (data.already.length) out.appendChild(listBlock(`Already ${verb}`, data.already, "border-slate-600 text-slate-300"));
  if (data.switch.length) out.appendChild(el("div", "text-slate-400 font-mono", data.switch.slice(0, 80).join(", ") + (data.switch.length > 80 ? " …" : "")));
  if (data.can_apply) { switchPlan = data; switchBody = body; $id("switchApplyBtn").disabled = false; }
});

$id("switchApplyBtn").addEventListener("click", async () => {
  if (!switchPlan) return;
  const reason = $id("switchReason").value.trim();
  if (reason.length < 3) { showToast("Type a reason first", "error"); return; }
  const verb = switchPlan.on ? "ON" : "OFF";
  if (!confirm(`Switch ${verb} ${switchPlan.switch.length} spot(s)?\n\nReason: ${reason}\n\nEach is recorded with your name. Nothing is deleted.`)) return;
  const { res, data } = await post("/api/locations/spots/switch/apply", { ...switchBody, reason, plan_hash: switchPlan.plan_hash });
  if (!res.ok) { showToast(data.detail || "Nothing was changed", "error"); resetSwitch(); return; }
  showToast(`Switched ${verb} ${data.switched} spot(s). Download the layout again before the next import.`, "success");
  resetSwitch();
  $id("switchResult").hidden = true;
  loadSummary();
});

loadSummary();
