// Floor app (/floor), F3: "+ Add box" and "Map" for floor workers. Plan: docs/plans/floor-app.md.
// Add box: scan 1 or many BLANK box labels -> type what is in them once (style + color, a size grid) -> Save: every box
// WAITING with the same lines and its own FILLED event, all or nothing (no stock yet) -> next batch.
// Map: scan a spot -> scan WAITING boxes -> "Map N boxes" -> confirm -> the pieces become stock at the spot.
// The server checks everything again (app/boxes.py fill_blank_box, app/box_stock.py Floor Map) and refuses with the
// reason; nothing changes on an error. Uses scanner.js (loaded first). Values are shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/floor_tasks.test.js)
const MAX_PCS = 100000;
const MAX_BOX_LINES = 50;

function cleanText(v) {
  return String(v === undefined || v === null ? "" : v).trim().replace(/\s+/g, " ").toUpperCase();
}

// One typed line -> { line: { style, color, size, qty } | null, errors: [...] }. Same rules as the server.
function cleanBoxLine(raw) {
  const style = cleanText(raw.style), color = cleanText(raw.color), size = cleanText(raw.size);
  const errors = [];
  if (!style) errors.push("Style is empty");
  if (!color) errors.push("Color is empty");
  if (!size) errors.push("Size is empty");
  const t = String(raw.qty === undefined || raw.qty === null ? "" : raw.qty).trim();
  const qty = /^[0-9]+$/.test(t) ? Number(t) : NaN;
  if (!(qty >= 1 && qty <= MAX_PCS)) errors.push(`Pcs must be a whole number from 1 to ${MAX_PCS}`);
  return { line: errors.length ? null : { style, color, size, qty }, errors };
}

// The size grid of the contents form. Any other size can be added ("+ add size").
const GRID_SIZES = ["XS", "S", "M", "L", "XL", "2XL", "3XL"];

function emptyGroup() {
  return { style: "", color: "", sizes: GRID_SIZES.map(size => ({ size, qty: "", fixed: true })) };
}

function isBlank(v) { return String(v === undefined || v === null ? "" : v).trim() === ""; }

// The contents form (style + color once, a qty per size = pcs per box) -> { lines, errors, perBox }.
// Sizes with no qty are skipped; an extra style/color group left completely empty is ignored.
function checkGrid(groups) {
  const lines = [], errors = [], seen = new Set();
  (groups || []).forEach((g, gi) => {
    const filled = (g.sizes || []).filter(s => !isBlank(s.qty) || (!s.fixed && !isBlank(s.size)));
    const style = cleanText(g.style), color = cleanText(g.color);
    const name = style ? `${style}${color ? " " + color : ""}` : `Style ${gi + 1}`;
    if (!style && !color && !filled.length && groups.length > 1) return;
    const problems = [];
    if (!style) problems.push("Style is empty");
    if (!color) problems.push("Color is empty");
    if (!filled.length) problems.push("enter the pcs of at least one size");
    if (problems.length) { errors.push(`${name}: ${problems.join("; ")}.`); return; }
    filled.forEach(s => {
      const r = cleanBoxLine({ style, color, size: s.size, qty: s.qty });
      const size = cleanText(s.size) || "(no size)";
      if (r.errors.length) { errors.push(`${name} ${size}: ${r.errors.join("; ")}.`); return; }
      const key = `${style}|${color}|${r.line.size}`;
      if (seen.has(key)) { errors.push(`${name} ${size} is entered twice; put the pcs in one place.`); return; }
      seen.add(key);
      lines.push(r.line);
    });
  });
  if (!errors.length && !lines.length) errors.push("Enter style, color and the pcs of at least one size.");
  if (lines.length > MAX_BOX_LINES) errors.push(`At most ${MAX_BOX_LINES} lines in one box.`);
  const ok = !errors.length;
  return { lines: ok ? lines : [], errors, perBox: ok ? lines.reduce((n, l) => n + l.qty, 0) : 0 };
}

// Running pcs per box while typing (only whole numbers count).
function gridPcs(groups) {
  let n = 0;
  (groups || []).forEach(g => (g.sizes || []).forEach(s => { const t = String(s.qty === undefined || s.qty === null ? "" : s.qty).trim(); if (/^[0-9]+$/.test(t)) n += Number(t); }));
  return n;
}

// "12 pcs per box · 10 boxes · total 120 pcs"
function batchSummary(perBox, boxes) {
  return `${perBox} pcs per box · ${boxes} box${boxes === 1 ? "" : "es"} · total ${perBox * boxes} pcs`;
}

// "10 boxes saved · 12 pcs each · 120 total"
function savedText(r) {
  return `${r.count} box${r.count === 1 ? "" : "es"} saved · ${r.pieces_per_box} pcs each · ${r.total} total`;
}

// Saved lines ("Same as last box") -> grid groups, one per style + color, in order; other sizes become added rows.
function linesToGroups(lines) {
  const groups = [], byKey = new Map();
  (lines || []).forEach(l => {
    const key = `${l.style}|${l.color}`;
    if (!byKey.has(key)) { const g = emptyGroup(); g.style = l.style; g.color = l.color; byKey.set(key, g); groups.push(g); }
    const g = byKey.get(key);
    const cell = g.sizes.find(s => s.fixed && s.size === l.size);
    if (cell) cell.qty = String(l.qty); else g.sizes.push({ size: l.size, qty: String(l.qty), fixed: false });
  });
  return groups.length ? groups : [emptyGroup()];
}

// Camera accept rules: anything that is not the right Alexander label keeps the camera open with a plain hint.
function acceptBlankLabel(text) {
  const code = normalizeScanText(text);
  return BOX_PATTERN.test(code) ? { value: code } : { hint: "Not an Alexander box label. Scan the LPN box label." };
}

function acceptSpotLabel(text) {
  const code = normalizeScanText(text);
  if (LOCATION_PATTERN.test(code)) return { value: code };
  if (BOX_PATTERN.test(code)) return { hint: "That is a box label. Scan the spot (shelf) label first." };
  return { hint: "Not an Alexander spot label. Scan the shelf label." };
}

// Why a scanned box cannot be filled (Add box), from /api/boxes/lookup. null = it is BLANK (can be filled).
function fillRefusal(box) {
  if (!box) return "This box number is not in the system.";
  if (box.state === "BLANK") return null;
  const words = {
    WAITING: "already filled (waiting to be mapped)",
    IN_STOCK: "already in stock" + (box.location ? ` at ${box.location}` : ""),
    MISSING: "a box marked MISSING" + (box.location ? ` (last at ${box.location})` : ""),
    EMPTY: "an empty box (final)",
    VOID: "a voided label (spoiled or lost)",
  }[box.state] || String(box.state);
  return `${box.code} is not a blank label: it is ${words}. Nothing was saved.`;
}

// The boxes in the Map list -> { boxes, pcs }.
function mapTotals(list) {
  return { boxes: list.length, pcs: list.reduce((n, b) => n + (b.pieces || 0), 0) };
}

function confirmText(spot, totals) {
  return `Add ${totals.boxes} box${totals.boxes === 1 ? "" : "es"} (${totals.pcs} pcs) to ${spot}?`;
}

// "R91-S1-L1: empty" / "R91-S1-L1: has 24 pcs / 2 boxes".
function spotNowText(spot) {
  if (spot.empty) return "Empty: nothing recorded here.";
  let t = `Has ${spot.pieces} pcs / ${spot.boxes} box${spot.boxes === 1 ? "" : "es"}`;
  if (spot.missing) t += ` (${spot.missing} missing)`;
  return t;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { cleanBoxLine, checkGrid, gridPcs, batchSummary, savedText, linesToGroups, emptyGroup, GRID_SIZES,
    acceptBlankLabel, acceptSpotLabel, fillRefusal, mapTotals, confirmText, spotNowText, MAX_PCS };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("addBoxScreen")) {
  const $ = id => document.getElementById(id);
  const LAST_BOX_KEY = "floorLastBox";

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  }

  function button(label, cls, onClick) {
    const b = el("button", "tap rounded-2xl font-black text-lg px-4 " + cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  const BIG = "bg-orange-500 active:bg-orange-600 text-slate-950";
  const PLAIN = "bg-slate-800 border border-slate-700 text-slate-100";

  async function api(url, body) {
    const opts = body === undefined ? { headers: { Accept: "application/json" } }
      : { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify(body) };
    const res = await fetch(url, opts);
    // Signed out meanwhile: the sign-in screen covers the page and the list below it stays. Nothing was changed.
    if (res.status === 401) { window.FloorSignIn.required(); throw new Error("You were signed out. Nothing was changed. Try again."); }
    window.FloorSignIn.active();
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    return { status: res.status, ok: res.ok, data };
  }

  function detail(r) {
    const d = r.data && r.data.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) return "Some fields are not valid. Nothing was changed.";
    return `Something went wrong (HTTP ${r.status}). Nothing was changed.`;
  }

  // ------------------------------------------------ screens
  function showScreen(id) {
    document.querySelectorAll("[data-screen]").forEach(s => { s.style.display = s.id === id ? "" : "none"; });
    window.scrollTo(0, 0);
  }

  function goHome() {
    window.Scanner.close();
    showScreen("home");
  }

  let toastTimer = null;
  function toast(text) {
    const t = $("floorToast");
    t.textContent = text;
    t.style.display = "";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.style.display = "none"; }, 3500);
  }

  function messageBox(text, tone) {
    const cls = tone === "bad" ? "border-red-500 text-red-200" : tone === "ok" ? "border-emerald-500 text-emerald-200" : "border-slate-600 text-slate-200";
    return el("div", "rounded-2xl bg-slate-800 border-2 p-4 text-base font-semibold " + cls, text);
  }

  // ================================================= ADD BOX (1 or many blank labels, the same contents)
  const add = { codes: [], groups: [emptyGroup()] };

  function lastBox() {
    try { return JSON.parse(sessionStorage.getItem(LAST_BOX_KEY) || "null"); } catch (e) { return null; }
  }

  function startAddBox() {
    showScreen("addBoxScreen");
    add.codes = [];
    add.groups = [emptyGroup()];
    renderAddList();
    scanBlanks();
  }

  // Camera stays open: every blank label scanned joins the list (each one checked: it must be BLANK).
  function scanBlanks() {
    let seq = 0;
    window.Scanner.open({
      title: "Add box: scan blank labels",
      continuous: true,
      accept: acceptBlankLabel,
      onCancel: () => renderAddList(),
      onResult: async code => {
        const mine = ++seq;
        const panel = window.Scanner.card();
        const say = (text, tone) => {
          if (mine !== seq) return;
          panel.textContent = "";
          panel.appendChild(messageBox(text, tone));
          const n = add.codes.length;
          panel.appendChild(el("div", "text-center text-sm text-slate-300 pt-2", `In the list: ${n} blank label${n === 1 ? "" : "s"}. Scan the next one, or Close to enter the contents.`));
          window.Scanner.showCard(true);
        };
        if (add.codes.includes(code)) { say(`${code} is already in the list.`, "bad"); return; }
        say(`Checking ${code}…`);
        let r;
        try { r = await api(`/api/boxes/lookup?q=${encodeURIComponent(code)}`); } catch (e) { say(e.message, "bad"); return; }
        const why = r.status === 200 ? fillRefusal(r.data) : r.status === 404 ? `${code}: this box number is not in the system.` : detail(r);
        if (why) { say(`${why.replace(" Nothing was saved.", "")} Not added.`, "bad"); return; }
        if (add.codes.includes(code)) { say(`${code} is already in the list.`, "bad"); return; }
        add.codes.push(code);
        renderAddList();
        say(`Added ${code}`, "ok");
      },
    });
  }

  function renderAddList(text, tone) {
    const body = $("addBoxBody");
    body.textContent = "";
    body.dataset.stage = "list";
    if (text) body.appendChild(messageBox(text, tone));
    const n = add.codes.length;
    body.appendChild(el("div", "text-lg font-bold", `Blank labels scanned: ${n}`));
    const ul = el("ul", "space-y-2");
    ul.id = "addBoxList";
    add.codes.forEach((code, i) => {
      const li = el("li", "rounded-2xl bg-slate-800 border border-slate-700 p-3 flex items-center gap-3");
      li.appendChild(el("div", "flex-1 font-mono font-black text-lg text-orange-300", code));
      const x = el("button", "w-12 h-12 rounded-xl bg-slate-700 text-2xl font-black", "×");
      x.type = "button";
      x.setAttribute("aria-label", `Remove ${code}`);
      x.addEventListener("click", () => { add.codes.splice(i, 1); renderAddList(); });
      li.appendChild(x);
      ul.appendChild(li);
    });
    if (!n) ul.appendChild(el("li", "text-slate-400", "Scan the blank box labels (one or many). They all get the same contents."));
    body.appendChild(ul);
    body.appendChild(button("Scan blank labels", "w-full " + (n ? PLAIN : BIG), scanBlanks));
    const go = button(`Enter contents for ${n === 1 ? "this box" : `these ${n} boxes`}`, "w-full text-xl " + BIG, () => renderContents());
    if (!n) { go.disabled = true; go.classList.add("opacity-40"); }
    body.appendChild(go);
    if (n) body.appendChild(button("Clear the list (nothing saved)", "w-full " + PLAIN, () => { add.codes = []; renderAddList("Not saved. Scan the next blank labels."); }));
  }

  function input(cls, value, numeric) {
    const i = el("input", "tap w-full bg-slate-900 border border-slate-600 focus:border-orange-500 focus:outline-none rounded-xl px-3 font-bold text-white " + cls);
    i.value = value || "";
    i.autocomplete = "off";
    i.spellcheck = false;
    if (numeric) { i.inputMode = "numeric"; i.pattern = "[0-9]*"; i.enterKeyHint = "next"; }
    else { i.autocapitalize = "characters"; i.classList.add("uppercase"); i.enterKeyHint = "next"; }
    return i;
  }

  function readGroups() {
    add.groups = [...document.querySelectorAll("#contentGroups [data-group]")].map((div, gi) => ({
      warn: (add.groups[gi] || {}).warn,                     // Photo: values that are not one of ours
      style: div.querySelector('[data-f="style"]').value,
      color: div.querySelector('[data-f="color"]').value,
      sizes: [...div.querySelectorAll("[data-size-row]")].map(row => ({
        fixed: row.dataset.fixed === "1",
        size: row.dataset.fixed === "1" ? row.dataset.size : row.querySelector('[data-f="size"]').value,
        qty: row.querySelector('[data-f="qty"]').value,
      })),
    }));
  }

  function renderContents(errorText) {
    const n = add.codes.length;
    const body = $("addBoxBody");
    body.textContent = "";
    body.dataset.stage = "contents";
    const head = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-4 space-y-1");
    head.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", `Contents of ${n === 1 ? "this box" : `each of these ${n} boxes`}`));
    head.appendChild(el("div", "font-mono text-sm text-slate-300 break-words", add.codes.join(" · ")));
    body.appendChild(head);

    const wrap = el("div", "space-y-3");
    wrap.id = "contentGroups";
    add.groups.forEach((g, gi) => {
      const div = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-3 space-y-3");
      div.dataset.group = String(gi);
      const top = el("div", "flex justify-between items-center");
      top.appendChild(el("span", "text-sm font-bold text-slate-300", add.groups.length > 1 ? `Style / color ${gi + 1}` : "Style / color"));
      const right = el("div", "flex items-center gap-2");
      right.appendChild(photoButton(gi));
      if (add.groups.length > 1) {
        const x = el("button", "w-11 h-11 rounded-xl bg-slate-700 text-xl font-black", "×");
        x.type = "button";
        x.setAttribute("aria-label", `Remove style ${gi + 1}`);
        x.addEventListener("click", () => { readGroups(); add.groups.splice(gi, 1); renderContents(); });
        right.appendChild(x);
      }
      top.appendChild(right);
      div.appendChild(top);
      const sc = el("div", "grid grid-cols-2 gap-2");
      [["style", "Style"], ["color", "Color"]].forEach(([f, label]) => {
        const l = el("label", "flex flex-col gap-1");
        l.appendChild(el("span", "text-xs font-bold uppercase tracking-wider text-slate-400", label));
        const i = input("text-xl", g[f]);
        i.dataset.f = f;
        l.appendChild(i);
        if (window.FloorPhoto) markPhotoWarning(l, i, g.warn, f);
        sc.appendChild(l);
      });
      div.appendChild(sc);
      div.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-slate-400", "Pcs per box, by size"));
      const grid = el("div", "grid grid-cols-4 gap-2");
      g.sizes.forEach(s => {
        const cell = el("div", "flex flex-col gap-1");
        cell.dataset.sizeRow = "1";
        cell.dataset.fixed = s.fixed ? "1" : "0";
        if (s.fixed) {
          cell.dataset.size = s.size;
          cell.appendChild(el("span", "text-center text-sm font-black text-orange-300", s.size));
        } else {
          const si = input("text-sm text-center px-1", s.size);
          si.dataset.f = "size";
          si.placeholder = "size";
          si.setAttribute("aria-label", "Size");
          cell.appendChild(si);
        }
        const q = input("text-xl text-center px-1", s.qty, true);
        q.dataset.f = "qty";
        q.setAttribute("aria-label", `Pcs of size ${s.size || "(new)"}`);
        cell.appendChild(q);
        grid.appendChild(cell);
      });
      const more = el("button", "tap rounded-xl bg-slate-700 text-sm font-black", "+ add size");
      more.type = "button";
      more.addEventListener("click", () => { readGroups(); add.groups[gi].sizes.push({ size: "", qty: "", fixed: false }); renderContents(); });
      grid.appendChild(more);
      div.appendChild(grid);
      wrap.appendChild(div);
    });
    body.appendChild(wrap);

    const total = el("div", "text-center text-lg font-black text-white rounded-2xl bg-slate-900 py-3");
    total.id = "addBoxTotal";
    const update = () => { readGroups(); total.textContent = batchSummary(gridPcs(add.groups), n); };
    wrap.addEventListener("input", update);
    body.appendChild(total);
    update();
    if (errorText) body.appendChild(messageBox(errorText, "bad"));

    const two = el("div", "grid grid-cols-2 gap-3");
    two.appendChild(button("+ Another style/color", PLAIN, () => { readGroups(); add.groups.push(emptyGroup()); renderContents(); }));
    const last = lastBox();
    const same = button("Same as last box", PLAIN, () => { add.groups = linesToGroups(last); renderContents(); });
    if (!last) { same.disabled = true; same.classList.add("opacity-40"); }
    two.appendChild(same);
    body.appendChild(two);
    body.appendChild(button(n === 1 ? "Save" : `Save ${n} boxes`, "w-full text-2xl " + BIG, saveBoxes));
    body.appendChild(button("Back to the list", "w-full " + PLAIN, () => { readGroups(); renderAddList(); }));
    const first = wrap.querySelector("input");
    if (first && !first.value) first.focus();
  }

  // ------------------------------------------------ Photo (floor_photo.js): fills ONLY Style and Color of one block
  function photoButton(gi) {
    const b = el("button", "h-11 px-3 rounded-xl bg-slate-700 text-base font-black", "📷 Photo");
    b.type = "button";
    b.dataset.photo = String(gi);
    b.setAttribute("aria-label", "Photo: read style and color from the carton");
    if (!window.FloorPhoto) { b.style.display = "none"; return b; }
    b.addEventListener("click", async () => {
      readGroups();
      const r = await window.FloorPhoto.take(on => { b.disabled = on; b.textContent = on ? "Reading…" : "📷 Photo"; });
      if (!r) return;                                        // no photo taken: nothing changes
      readGroups();
      if (!r.ok) { renderContents(r.message); return; }
      const g = add.groups[gi];
      if (!g) return;
      if (r.style) g.style = r.style;
      if (r.color) g.color = r.color;
      g.warn = r.warn;
      renderContents();
    });
    return b;
  }

  // Yellow field + "not one of your styles - check" while it still holds the value the photo read.
  function markPhotoWarning(label, field, warn, f) {
    const note = el("span", "text-sm font-bold text-yellow-300", PHOTO_NOT_OURS);
    label.appendChild(note);
    const update = () => {
      const on = photoWarned(warn, f, field.value);
      field.classList.toggle("border-yellow-400", on);
      field.classList.toggle("bg-yellow-900", on);
      field.dataset.photoWarn = on ? "1" : "0";
      note.style.display = on ? "" : "none";
    };
    field.addEventListener("input", update);
    update();
  }

  let saving = false;
  async function saveBoxes() {
    if (saving) return;
    readGroups();
    const check = checkGrid(add.groups);
    if (check.errors.length) { renderContents(check.errors.join(" ") + " Nothing was saved."); return; }
    saving = true;
    let r;
    try { r = await api("/api/floor/add-box", { codes: add.codes, lines: check.lines }); }
    catch (e) { saving = false; renderContents(e.message); return; }
    saving = false;
    if (!r.ok) {
      const text = detail(r);
      // a bad label (not BLANK any more, unknown, twice): back to the list, where it can be removed with ×
      if (r.status === 409 || r.status === 404 || /label|Scanned twice/.test(text)) { renderAddList(text, "bad"); return; }
      renderContents(text);
      return;
    }
    try { sessionStorage.setItem(LAST_BOX_KEY, JSON.stringify(check.lines)); } catch (e) { /* private mode */ }
    const done = savedText(r.data);
    toast(done);
    add.codes = [];
    add.groups = [emptyGroup()];
    renderAddList(`${done}. Waiting to be mapped. Scan the next blank labels.`, "ok");
    scanBlanks();                                      // camera ready for the next batch
  }

  // ================================================= MAP
  const map = { spot: null, boxes: [] };

  function startMap(spotCode) {
    showScreen("mapScreen");
    map.spot = null;
    map.boxes = [];
    renderMapIdle("Scan the spot (shelf) label.");
    if (typeof spotCode === "string" && spotCode) { window.Scanner.close(); checkSpot(spotCode); } else scanSpot();
  }

  function scanSpot() {
    window.Scanner.open({ title: "Map: scan the spot", accept: acceptSpotLabel, onResult: code => checkSpot(code) });
  }

  function renderMapIdle(text, tone) {
    const body = $("mapBody");
    body.textContent = "";
    body.dataset.stage = "spot";
    body.appendChild(messageBox(text, tone));
    body.appendChild(button("Scan a spot", "w-full " + BIG, scanSpot));
  }

  async function checkSpot(code) {
    renderMapIdle(`Checking ${code}…`);
    let r;
    try { r = await api(`/api/floor/spot?code=${encodeURIComponent(code)}`); } catch (e) { renderMapIdle(e.message, "bad"); return; }
    if (!r.ok) { renderMapIdle(detail(r), "bad"); return; }
    map.spot = r.data;
    map.boxes = [];
    renderMapList();
    scanBoxes();
  }

  async function preview(codes) {
    return api("/api/floor/map/preview", { code: map.spot.code, boxes: codes });
  }

  function boxText(b) {
    const s = b.summary;
    if (!s) return "";
    return s.mixed ? `MIXED · ${s.line_count} lines` : `${s.style} · ${s.color} · ${s.size_parts.join(" · ")}`;
  }

  function scanBoxes() {
    let seq = 0;
    window.Scanner.open({
      title: `Map to ${map.spot.code}: scan boxes`,
      continuous: true,
      accept: acceptBlankLabel,
      onCancel: () => renderMapList(),
      onResult: async code => {
        const mine = ++seq;
        const panel = window.Scanner.card();
        const say = (text, tone) => {
          if (mine !== seq) return;
          panel.textContent = "";
          panel.appendChild(messageBox(text, tone));
          const t = mapTotals(map.boxes);
          panel.appendChild(el("div", "text-center text-sm text-slate-300 pt-2", `In the list: ${t.boxes} box(es) · ${t.pcs} pcs. Ready for the next box.`));
          window.Scanner.showCard(true);
        };
        if (map.boxes.some(b => b.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
        say(`Checking ${code}…`);
        let r;
        try { r = await preview([...map.boxes.map(b => b.code), code]); } catch (e) { say(e.message, "bad"); return; }
        if (!r.ok) { say(detail(r), "bad"); return; }
        const entry = r.data.boxes.find(b => b.code === code);
        if (!entry || entry.errors.length) { say(`${code}: ${entry ? entry.errors.join(" ") : "refused."} Not added.`, "bad"); return; }
        if (map.boxes.some(b => b.code === code)) { say(`${code} is already in the list.`, "bad"); return; }
        map.boxes.push({ code, pieces: entry.pieces, text: boxText(entry) });
        renderMapList();
        say(`Added ${code} · ${entry.pieces} pcs`, "ok");
      },
    });
  }

  function renderMapList(errorText) {
    const body = $("mapBody");
    body.textContent = "";
    body.dataset.stage = "list";
    const head = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-4 space-y-1");
    head.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", "Spot"));
    head.appendChild(el("div", "text-3xl font-black font-mono", map.spot.code));
    if (map.spot.description) head.appendChild(el("div", "text-sm text-slate-300", map.spot.description));
    head.appendChild(el("div", "text-base font-bold", spotNowText(map.spot)));
    body.appendChild(head);

    const t = mapTotals(map.boxes);
    body.appendChild(el("div", "text-lg font-bold", `Boxes to map: ${t.boxes} · ${t.pcs} pcs`));
    const ul = el("ul", "space-y-2");
    ul.id = "mapList";
    map.boxes.forEach((b, i) => {
      const li = el("li", "rounded-2xl bg-slate-800 border border-slate-700 p-3 flex items-center gap-3");
      const info = el("div", "flex-1 min-w-0");
      info.appendChild(el("div", "font-mono font-black text-lg text-orange-300", b.code));
      info.appendChild(el("div", "text-sm text-slate-300 truncate", `${b.text} · ${b.pieces} pcs`));
      li.appendChild(info);
      const x = el("button", "w-12 h-12 rounded-xl bg-slate-700 text-2xl font-black", "×");
      x.type = "button";
      x.setAttribute("aria-label", `Remove ${b.code}`);
      x.addEventListener("click", () => { map.boxes.splice(i, 1); renderMapList(); });
      li.appendChild(x);
      ul.appendChild(li);
    });
    if (!map.boxes.length) ul.appendChild(el("li", "text-slate-400", "No boxes yet. Scan the boxes waiting to be mapped."));
    body.appendChild(ul);
    if (errorText) body.appendChild(messageBox(errorText, "bad"));

    body.appendChild(button("Scan boxes", "w-full " + PLAIN, scanBoxes));
    const go = button(`Map ${t.boxes} box${t.boxes === 1 ? "" : "es"}`, "w-full text-2xl " + BIG, askConfirm);
    if (!t.boxes) { go.disabled = true; go.classList.add("opacity-40"); }
    body.appendChild(go);
    body.appendChild(button("Cancel (nothing changes)", "w-full " + PLAIN, goHome));
  }

  async function askConfirm() {
    let r;
    try { r = await preview(map.boxes.map(b => b.code)); } catch (e) { renderMapList(e.message); return; }
    if (!r.ok) { renderMapList(detail(r)); return; }
    const bad = r.data.boxes.filter(b => b.errors.length);
    if (bad.length || !r.data.can_apply) {
      renderMapList(bad.map(b => `${b.code}: ${b.errors.join(" ")}`).join(" ") + " Remove these boxes (×) and try again. Nothing was changed.");
      return;
    }
    const totals = { boxes: r.data.boxes.length, pcs: r.data.pieces_added };
    const body = $("mapBody");
    body.textContent = "";
    body.dataset.stage = "confirm";
    body.appendChild(el("div", "text-3xl font-black text-center pt-6", confirmText(map.spot.code, totals)));
    body.appendChild(el("div", "text-center text-slate-300", "The pieces become stock at this spot."));
    body.appendChild(button("Yes, map them", "w-full text-2xl " + BIG, () => applyMap(r.data.plan_hash, totals)));
    body.appendChild(button("No, go back", "w-full " + PLAIN, () => renderMapList()));
  }

  let applying = false;
  async function applyMap(planHash, totals) {
    if (applying) return;
    applying = true;
    let r;
    try { r = await api("/api/floor/map/apply", { code: map.spot.code, boxes: map.boxes.map(b => b.code), plan_hash: planHash }); }
    catch (e) { applying = false; renderMapList(e.message); return; }
    applying = false;
    if (!r.ok) { renderMapList(detail(r)); return; }
    const body = $("mapBody");
    body.textContent = "";
    body.dataset.stage = "done";
    body.appendChild(el("div", "text-5xl text-center pt-8", "✓"));
    body.appendChild(el("div", "text-3xl font-black text-center", `Added to ${r.data.code}`));
    body.appendChild(el("div", "text-center text-lg text-slate-300", `${r.data.boxes_mapped} box(es) · ${totals.pcs} pcs`));
    body.appendChild(button("Map another spot", "w-full " + BIG, startMap));
    body.appendChild(button("Home", "w-full " + PLAIN, goHome));
    map.boxes = [];
  }

  // ------------------------------------------------ built-in scanner mode (floor_hardware.js)
  // A trigger scan on this screen while its scanner is closed: reopen the step's scanner and hand it the code.
  function resumeAddBox(code) {
    if (resumeAction($("addBoxBody").dataset.stage, saving) === "hold") return "hold";
    if ($("contentGroups")) readGroups();              // keep what was typed in the contents form
    scanBlanks();
    window.Scanner.feed(code);
    return "ok";
  }

  function resumeMap(code) {
    const action = resumeAction($("mapBody").dataset.stage, applying);
    if (action === "hold") return "hold";
    if (action === "restart" || !map.spot) startMap(); else scanBoxes();
    window.Scanner.feed(code);
    return "ok";
  }

  // ------------------------------------------------ wiring
  $("addBoxBtn").addEventListener("click", startAddBox);
  $("mapBtn").addEventListener("click", () => startMap());

  // Shared with floor_more.js (Take out, Recount, Move) and floor.js (the scan card buttons).
  window.FloorKit = { $, el, button, api, detail, toast, messageBox, showScreen, goHome, BIG, PLAIN };
  window.FloorTasks = Object.assign(window.FloorTasks || {}, { startAddBox, startMap });
  window.FloorTasks.resume = Object.assign(window.FloorTasks.resume || {}, { addBoxScreen: resumeAddBox, mapScreen: resumeMap });
  $("addBoxDone").addEventListener("click", goHome);
  $("mapDone").addEventListener("click", goHome);
}
