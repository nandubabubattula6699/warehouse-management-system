// Lookup: /loc/<code> (from an old label QR), the Scan button (camera), or a scanner gun / typed code. Read only.
// A location code shows the spot, its stock rows and its boxes; a box number (LPN + 8 digits) shows that box.
// Accepts a plain code or a link ending with the code. All values are shown with textContent.

const BOX_RE = /^LPN[0-9]{8}$/;

function codeFrom(raw) {
  const v = String(raw || "").trim().replace(/\/+$/, "");
  return v.split("/").pop().trim().toUpperCase();
}

function cell(tag, cls, txt) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.textContent = txt === null || txt === undefined ? "" : String(txt);
  return e;
}

// Inline display (not the hidden attribute): a Tailwind display class would override `hidden`.
function show(id, on) {
  const el = document.getElementById(id);
  el.hidden = false;
  el.style.display = on ? "" : "none";
}

function fail(text) {
  show("result", false);
  show("boxResult", false);
  const msg = document.getElementById("message");
  msg.textContent = text;
  show("message", true);
}

// Where a box is, in words (node tests: tests/js/loc_box.test.js).
function boxWhereText(data) {
  if (data.location) {
    return `${data.state === "MISSING" ? "Last seen at" : "At"} ${data.location} · ${data.location_description}`;
  }
  return {
    BLANK: "Blank label: nothing is recorded in this box yet (not in stock, no spot).",
    WAITING: "Waiting to be mapped: filled, not on a shelf yet. Not in stock until it is mapped.",
    VOID: "Voided label (spoiled or lost): this number is never used.",
  }[data.state] || "No location (empty box).";
}

function boxHead(summary) {
  if (!summary.line_count) return "Nothing recorded in this box";
  return summary.mixed ? `MIXED · ${summary.line_count} lines` : `${summary.style} · ${summary.color}`;
}

// A box's story (server: app/activity.py box_story): the newest few, or all of them; the EMPTY box's banner.
function boxStoryView(data, full) {
  const story = data.story || [];
  const shown = full ? story : story.slice(-(data.story_shown || 3));
  return {
    banner: data.used_up ? [data.used_up.text, data.used_up.note].filter(Boolean) : [],
    lines: shown.map(e => `${e.at} · ${e.text}`),
    total: story.length,
    hidden: story.length - shown.length,
  };
}

function sizesText(summary) {
  return `${summary.size_parts.join(" · ")}  (total ${summary.total} pcs)`;
}

function renderLocation(data) {
  document.getElementById("locCode").textContent = data.code;
  const state = document.getElementById("locState");
  state.textContent = data.active ? "Active" : "Deactivated";
  state.className = "text-xs font-bold uppercase " + (data.active ? "text-emerald-400" : "text-red-400");
  document.getElementById("locDesc").textContent = data.description;
  const inBoxes = data.pieces_in_boxes ? `, ${data.pieces_in_boxes} of them in ${data.boxes.filter(b => b.state === "IN_STOCK").length} box(es)` : "";
  document.getElementById("locTotals").textContent = data.rows
    ? `${data.pieces} pcs in ${data.rows} row(s)${inBoxes}` : "No active stock rows at this location.";
  const tbody = document.getElementById("locItems");
  tbody.textContent = "";
  data.items.forEach(i => {
    const tr = cell("tr", "border-t border-slate-800" + (i.quantity === 0 ? " text-slate-500" : ""));
    tr.appendChild(cell("td", "py-1 pr-3 font-mono", i.style));
    tr.appendChild(cell("td", "pr-3", i.color));
    tr.appendChild(cell("td", "pr-3", i.size));
    tr.appendChild(cell("td", "text-right pr-3", i.pcs_per_box));
    tr.appendChild(cell("td", "text-right pr-3 font-bold", i.quantity));
    tr.appendChild(cell("td", "text-right", i.in_boxes || ""));
    tbody.appendChild(tr);
  });
  const boxes = document.getElementById("locBoxes");
  boxes.textContent = "";
  (data.boxes || []).forEach(b => {
    const row = cell("button", "block w-full text-left bg-slate-950 border border-slate-800 rounded-lg px-3 py-2 hover:border-amber-500");
    row.type = "button";
    row.appendChild(cell("span", "font-mono font-black text-amber-400 mr-2", b.code));
    if (b.state !== "IN_STOCK") row.appendChild(cell("span", "text-xs font-bold text-red-400 mr-2", b.state));
    row.appendChild(cell("span", "font-semibold mr-2", boxHead(b.summary)));
    row.appendChild(cell("span", "text-slate-400", sizesText(b.summary)));
    row.addEventListener("click", () => lookup(b.code));
    boxes.appendChild(row);
  });
  show("locBoxesWrap", (data.boxes || []).length > 0);
  show("boxResult", false);
  show("result", true);
}

function renderBox(data) {
  document.getElementById("boxCode").textContent = data.code;
  const state = document.getElementById("boxState");
  state.textContent = data.state.replace("_", " ");
  state.className = "text-xs font-bold uppercase " + (data.state === "IN_STOCK" ? "text-emerald-400"
    : (data.state === "BLANK" || data.state === "WAITING") ? "text-amber-300" : "text-red-400");
  document.getElementById("boxWhere").textContent = boxWhereText(data);
  document.getElementById("boxHead").textContent = `${boxHead(data.summary)} · ${data.summary.total} pcs`;
  const check = document.getElementById("boxCheck");
  check.textContent = "";
  data.check.forEach(t => check.appendChild(cell("div", "", "Check: " + t)));
  show("boxCheck", data.check.length > 0);
  const lines = document.getElementById("boxLines");
  lines.textContent = "";
  data.lines.forEach(l => {
    const tr = cell("tr", "border-t border-slate-800");
    tr.appendChild(cell("td", "py-1 pr-3 font-mono", l.style));
    tr.appendChild(cell("td", "pr-3", l.color));
    tr.appendChild(cell("td", "pr-3", l.size));
    tr.appendChild(cell("td", "text-right font-bold", l.qty));
    lines.appendChild(tr);
  });
  const banner = document.getElementById("boxUsedUp");
  banner.textContent = "";
  boxStoryView(data, false).banner.forEach((t, i) => banner.appendChild(cell("div", i ? "text-sm text-red-200" : "text-sm font-black text-white", t)));
  show("boxUsedUp", !!data.used_up);
  renderStory(data, false);
  show("result", false);
  show("boxResult", true);
}

function renderStory(data, full) {
  const view = boxStoryView(data, full);
  const events = document.getElementById("boxEvents");
  events.textContent = "";
  view.lines.forEach(t => events.appendChild(cell("div", "", t)));
  if (!view.total) events.appendChild(cell("div", "text-slate-500", "No history recorded."));
  const btn = document.getElementById("boxHistoryBtn");
  btn.textContent = full ? "Show less" : `Full history (${view.total})`;
  btn.onclick = () => renderStory(data, !full);
  show("boxHistoryBtn", full || view.hidden > 0);
}

async function lookup(raw) {
  const code = codeFrom(raw);
  show("message", false);
  if (!code) return;
  if (hasWorkerBadge(raw)) return fail("That is a worker badge, not a label. It was not looked up.");   // never in a URL
  if (window.location.pathname !== `/loc/${code}`) history.replaceState(null, "", `/loc/${encodeURIComponent(code)}`);
  const isBox = BOX_RE.test(code);
  const url = isBox ? `/api/boxes/lookup?q=${encodeURIComponent(code)}` : `/api/locations/lookup?q=${encodeURIComponent(code)}`;
  try {
    const res = await fetch(url);
    const data = await res.json();
    if (!res.ok) return fail(data.detail || "Lookup failed");
    if (isBox) renderBox(data); else renderLocation(data);
  } catch (e) {
    fail("Lookup failed");
  }
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { codeFrom, boxWhereText, boxHead, boxStoryView };
}

if (typeof document !== "undefined") {
document.getElementById("scanForm").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const input = document.getElementById("scanInput");
  lookup(input.value);
  input.value = "";
  input.focus();
});

// Camera: the shared scanner (scanner.js) reads a location label (plain code or old link QR) or a box label.
document.getElementById("cameraBtn").addEventListener("click", () => {
  window.Scanner.open({
    title: "Scan a location or box label",
    accept: window.Scanner.acceptLocationOrBox,
    onResult: code => lookup(code),
  });
});

const fromPath = window.location.pathname.replace(/^\/loc\/?/, "");
if (fromPath) lookup(decodeURIComponent(fromPath));
}
