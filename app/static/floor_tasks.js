// Floor app (/floor), F3: "+ Add box" and "Map" for floor workers. Plan: docs/plans/floor-app.md.
// Add box: scan a BLANK box label -> type what is in it -> Save (box WAITING, FILLED event, no stock yet) -> next box.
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

// All lines of a box -> { lines, errors: ["Line 2: Color is empty.", ...], total }.
function checkBoxLines(rawLines) {
  const lines = [], errors = [], seen = new Set();
  const list = rawLines || [];
  if (!list.length) errors.push("Add at least one line (style, color, size, pcs).");
  if (list.length > MAX_BOX_LINES) errors.push(`At most ${MAX_BOX_LINES} lines in one box.`);
  list.forEach((raw, i) => {
    const r = cleanBoxLine(raw);
    if (r.line) {
      const key = `${r.line.style}|${r.line.color}|${r.line.size}`;
      if (seen.has(key)) r.errors.push(`${r.line.style} ${r.line.color} ${r.line.size} is listed twice; put the pcs on one line`);
      seen.add(key);
    }
    if (r.errors.length) errors.push(`Line ${i + 1}: ${r.errors.join("; ")}.`);
    else lines.push(r.line);
  });
  return { lines: errors.length ? [] : lines, errors, total: errors.length ? 0 : lines.reduce((n, l) => n + l.qty, 0) };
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
  module.exports = { cleanBoxLine, checkBoxLines, acceptBlankLabel, acceptSpotLabel, fillRefusal, mapTotals,
    confirmText, spotNowText, MAX_PCS };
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
    if (res.status === 401) { window.location.href = "/login?next=/floor"; throw new Error("Please log in again."); }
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
    ["home", "addBoxScreen", "mapScreen"].forEach(s => { $(s).style.display = s === id ? "" : "none"; });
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

  // ================================================= ADD BOX
  const add = { code: null, rows: [] };

  function lastBox() {
    try { return JSON.parse(sessionStorage.getItem(LAST_BOX_KEY) || "null"); } catch (e) { return null; }
  }

  function startAddBox() {
    showScreen("addBoxScreen");
    add.code = null;
    renderAddIdle("Scan the blank box label.");
    scanBlank();
  }

  function scanBlank() {
    window.Scanner.open({
      title: "Add box: scan a blank label",
      accept: acceptBlankLabel,
      onResult: code => checkBlank(code),
    });
  }

  function renderAddIdle(text, tone) {
    const body = $("addBoxBody");
    body.textContent = "";
    body.appendChild(messageBox(text, tone));
    body.appendChild(button("Scan a blank label", "w-full " + BIG, scanBlank));
  }

  async function checkBlank(code) {
    renderAddIdle(`Checking ${code}…`);
    let r;
    try { r = await api(`/api/boxes/lookup?q=${encodeURIComponent(code)}`); } catch (e) { renderAddIdle(e.message, "bad"); return; }
    const why = r.status === 200 ? fillRefusal(r.data) : r.status === 404 ? "This box number is not in the system. Nothing was saved." : detail(r);
    if (why) { renderAddIdle(why, "bad"); return; }
    add.code = code;
    add.rows = [{ style: "", color: "", size: "", qty: "" }];
    renderAddForm();
  }

  function readRows() {
    add.rows = [...document.querySelectorAll("#addBoxLines [data-line]")].map(div => {
      const v = name => div.querySelector(`[data-f="${name}"]`).value;
      return { style: v("style"), color: v("color"), size: v("size"), qty: v("qty") };
    });
  }

  function field(name, label, value, numeric) {
    const wrap = el("label", "flex flex-col gap-1 " + (name === "style" ? "col-span-2" : ""));
    wrap.appendChild(el("span", "text-xs font-bold uppercase tracking-wider text-slate-400", label));
    const input = el("input", "tap w-full bg-slate-900 border border-slate-600 focus:border-orange-500 focus:outline-none rounded-xl px-3 text-xl font-bold text-white " + (numeric ? "" : "uppercase"));
    input.dataset.f = name;
    input.value = value || "";
    input.autocomplete = "off";
    input.spellcheck = false;
    if (numeric) { input.inputMode = "numeric"; input.pattern = "[0-9]*"; input.enterKeyHint = "done"; }
    else { input.autocapitalize = "characters"; input.enterKeyHint = "next"; }
    wrap.appendChild(input);
    return wrap;
  }

  function renderAddForm(errorText) {
    const body = $("addBoxBody");
    body.textContent = "";
    const head = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-4");
    head.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", "Blank box"));
    head.appendChild(el("div", "text-3xl font-black font-mono", add.code));
    body.appendChild(head);

    const list = el("div", "space-y-3");
    list.id = "addBoxLines";
    add.rows.forEach((row, i) => {
      const div = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-3 space-y-2");
      div.dataset.line = String(i);
      const top = el("div", "flex justify-between items-center");
      top.appendChild(el("span", "text-sm font-bold text-slate-300", add.rows.length > 1 ? `Style ${i + 1}` : "What is in the box"));
      if (add.rows.length > 1) {
        const x = el("button", "w-11 h-11 rounded-xl bg-slate-700 text-xl font-black", "×");
        x.type = "button";
        x.setAttribute("aria-label", `Remove style ${i + 1}`);
        x.addEventListener("click", () => { readRows(); add.rows.splice(i, 1); renderAddForm(); });
        top.appendChild(x);
      }
      div.appendChild(top);
      const grid = el("div", "grid grid-cols-2 gap-2");
      grid.append(field("style", "Style", row.style), field("color", "Color", row.color),
                  field("size", "Size", row.size), field("qty", "Pcs", row.qty, true));
      div.appendChild(grid);
      list.appendChild(div);
    });
    body.appendChild(list);

    if (errorText) body.appendChild(messageBox(errorText, "bad"));
    const total = el("div", "text-center text-lg font-bold text-slate-200");
    total.id = "addBoxTotal";
    body.appendChild(total);
    const updateTotal = () => {
      readRows();
      const n = add.rows.reduce((s, r) => s + (/^[0-9]+$/.test(String(r.qty).trim()) ? Number(r.qty) : 0), 0);
      total.textContent = `Total: ${n} pcs`;
    };
    list.addEventListener("input", updateTotal);
    updateTotal();

    const grid = el("div", "grid grid-cols-2 gap-3");
    grid.appendChild(button("+ Another style", PLAIN, () => { readRows(); add.rows.push({ style: "", color: "", size: "", qty: "" }); renderAddForm(); }));
    const last = lastBox();
    const same = button("Same as last box", PLAIN, () => { add.rows = last.map(l => ({ ...l, qty: String(l.qty) })); renderAddForm(); });
    if (!last) { same.disabled = true; same.classList.add("opacity-40"); }
    grid.appendChild(same);
    body.appendChild(grid);
    body.appendChild(button("Save", "w-full text-2xl " + BIG, saveBox));
    body.appendChild(button("Cancel (nothing saved)", "w-full " + PLAIN, () => renderAddIdle("Not saved. Scan the next blank box label.")));
    const first = list.querySelector("input");
    if (first && !first.value) first.focus();
  }

  let saving = false;
  async function saveBox() {
    if (saving) return;
    readRows();
    const check = checkBoxLines(add.rows);
    if (check.errors.length) { renderAddForm(check.errors.join(" ") + " Nothing was saved."); return; }
    saving = true;
    let r;
    try { r = await api("/api/floor/add-box", { code: add.code, lines: check.lines }); }
    catch (e) { saving = false; renderAddForm(e.message); return; }
    saving = false;
    if (!r.ok) {
      if (r.status === 409 || r.status === 404) { renderAddIdle(detail(r), "bad"); return; }   // box changed: scan again
      renderAddForm(detail(r));
      return;
    }
    try { sessionStorage.setItem(LAST_BOX_KEY, JSON.stringify(check.lines)); } catch (e) { /* private mode */ }
    toast(`Saved ${r.data.code} · ${r.data.pieces} pcs`);
    add.code = null;
    renderAddIdle(`Saved ${r.data.code} · ${r.data.pieces} pcs. Waiting to be mapped. Scan the next blank label.`, "ok");
    scanBlank();                                       // camera ready for the next box
  }

  // ================================================= MAP
  const map = { spot: null, boxes: [] };

  function startMap() {
    showScreen("mapScreen");
    map.spot = null;
    map.boxes = [];
    renderMapIdle("Scan the spot (shelf) label.");
    scanSpot();
  }

  function scanSpot() {
    window.Scanner.open({ title: "Map: scan the spot", accept: acceptSpotLabel, onResult: code => checkSpot(code) });
  }

  function renderMapIdle(text, tone) {
    const body = $("mapBody");
    body.textContent = "";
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
    body.appendChild(el("div", "text-5xl text-center pt-8", "✓"));
    body.appendChild(el("div", "text-3xl font-black text-center", `Added to ${r.data.code}`));
    body.appendChild(el("div", "text-center text-lg text-slate-300", `${r.data.boxes_mapped} box(es) · ${totals.pcs} pcs`));
    body.appendChild(button("Map another spot", "w-full " + BIG, startMap));
    body.appendChild(button("Home", "w-full " + PLAIN, goHome));
    map.boxes = [];
  }

  // ------------------------------------------------ wiring
  $("addBoxBtn").addEventListener("click", startAddBox);
  $("mapBtn").addEventListener("click", startMap);
  $("addBoxDone").addEventListener("click", goHome);
  $("mapDone").addEventListener("click", goHome);
}
