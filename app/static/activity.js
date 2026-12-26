// Office report "Activity" (/activity): tiles, then Spots / Boxes / Stock movements / People, each paged by the server.
// Server: app/activity_api.py (ADMIN / MANAGER, office login, read only). Values are shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/activity.test.js)
const SECTION_NAMES = ["spots", "boxes", "movements", "people"];
const PRESET_TEXT = { today: "Today", yesterday: "Yesterday", "7d": "Last 7 days", range: "Date range" };

// Filters -> the query string every call uses (and the download). Empty filters are left out.
function buildQuery(f, extra) {
  const q = new URLSearchParams();
  const preset = f.preset || "today";
  q.set("preset", preset);
  if (preset === "range") {
    if (f.from) q.set("from", f.from);
    if (f.to) q.set("to", f.to);
  }
  for (const key of ["user", "spot", "style", "device"]) {
    const v = String(f[key] === undefined || f[key] === null ? "" : f[key]).trim();
    if (v) q.set(key, v);
  }
  for (const [k, v] of Object.entries(extra || {})) q.set(k, String(v));
  return q.toString();
}

function periodText(filters) {
  if (!filters) return "";
  const days = filters.from === filters.to ? filters.from : `${filters.from} to ${filters.to}`;
  return `${PRESET_TEXT[filters.preset] || ""}: ${days} (California time)`;
}

function signed(n) {
  const v = Number(n) || 0;
  return v > 0 ? `+${v}` : String(v);
}

function pagerText(page, size, total) {
  if (!total) return "No rows";
  const first = (page - 1) * size + 1;
  const last = Math.min(total, page * size);
  return `Rows ${first}-${last} of ${total}`;
}

function pageCount(size, total) {
  return Math.max(1, Math.ceil((Number(total) || 0) / size));
}

// Summary tiles: [{label, value, sub}]
function tileList(t) {
  const reasons = Object.entries(t.taken_out.by_reason).filter(([, v]) => v).map(([k, v]) => `${k} ${v}`);
  return [
    { label: "Spots added", value: t.spots.added, sub: `switched off ${t.spots.switched_off} · on ${t.spots.switched_on}` },
    { label: "Blank labels printed", value: t.blank_labels.printed, sub: t.blank_labels.reprinted ? `reprinted ${t.blank_labels.reprinted}` : "" },
    { label: "Boxes filled", value: t.filled.boxes, sub: `${t.filled.pcs} pcs` },
    { label: "Boxes mapped", value: t.mapped.boxes, sub: `${t.mapped.pcs} pcs` },
    { label: "Pcs taken out", value: t.taken_out.pcs, sub: reasons.join(" · ") || "none" },
    { label: "Boxes moved", value: t.moved.boxes, sub: `${t.moved.pcs} pcs` },
    { label: "Recounts", value: t.recounts.count,
      sub: `difference ${t.recounts.difference_pcs} pcs · missing ${t.recounts.boxes_missing} · found ${t.recounts.boxes_found}` },
    { label: "Review flags opened", value: t.review_flags.opened, sub: `reviewed ${t.review_flags.reviewed}` },
    { label: "Other stock out", value: t.taken_out.other_stock_out, sub: "office edits, sheets, picks" },
  ];
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { buildQuery, periodText, signed, pagerText, pageCount, tileList, SECTION_NAMES, PRESET_TEXT };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("tiles")) {
  const $ = id => document.getElementById(id);
  const show = (node, on) => { node.style.display = on ? "" : "none"; };
  const SMALL = "px-3 py-2 rounded-lg text-xs font-bold border border-slate-700 bg-slate-800 hover:bg-slate-700 disabled:opacity-40";
  const state = { filters: { preset: "today" }, pages: { spots: 1, boxes: 1, movements: 1, people: 1 }, size: 50, loaded: false };

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  }

  function message(txt) {
    const m = $("message");
    m.textContent = txt || "";
    m.className = "text-sm font-semibold rounded-xl border px-3 py-2 border-red-500 text-red-300";
    show(m, !!txt);
  }

  async function getJson(url) {
    const res = await fetch(url, { cache: "no-store" });
    if (res.status === 401) { window.location.href = "/login?next=/activity"; throw new Error("Please log in again."); }
    if (!res.ok) {
      let txt = `Something went wrong (HTTP ${res.status}).`;
      try { const d = (await res.json()).detail; if (typeof d === "string") txt = d; } catch (e) { /* not JSON */ }
      throw new Error(txt);
    }
    return res.json();
  }

  // cols: [header, key or function(row), "num" | "when" | ""]
  function table(cols, rows, totalRow) {
    const t = el("table", "report");
    const head = el("tr");
    cols.forEach(c => head.appendChild(el("th", c[2] === "num" ? "num" : "", c[0])));
    t.appendChild(el("thead")).appendChild(head);
    const body = el("tbody");
    rows.forEach(r => {
      const tr = el("tr");
      cols.forEach(c => {
        const v = typeof c[1] === "function" ? c[1](r) : r[c[1]];
        tr.appendChild(el("td", c[2] || "", v === null || v === undefined ? "" : v));
      });
      body.appendChild(tr);
    });
    if (totalRow) {
      const tr = el("tr", "total");
      totalRow.forEach((v, i) => tr.appendChild(el("td", cols[i] && cols[i][2] === "num" ? "num" : "", v)));
      body.appendChild(tr);
    }
    t.appendChild(body);
    return t;
  }

  function part(section, name) {
    return document.querySelector(`[data-section="${section}"] [data-part="${name}"]`);
  }

  function pager(section, data) {
    const box = part(section, "pager");
    box.replaceChildren();
    const pages = pageCount(data.size, data.total);
    const prev = el("button", SMALL, "Newer");
    prev.type = "button";
    prev.disabled = data.page <= 1;
    prev.addEventListener("click", () => { state.pages[section] = data.page - 1; loadSection(section); });
    const next = el("button", SMALL, "Older");
    next.type = "button";
    next.disabled = data.page >= pages;
    next.addEventListener("click", () => { state.pages[section] = data.page + 1; loadSection(section); });
    box.append(prev, el("span", "text-slate-300", `${pagerText(data.page, data.size, data.total)} · page ${data.page} of ${pages}`), next);
  }

  const COLUMNS = {
    spots: [["When (PT)", "at", "when"], ["Action", "action"], ["Spot", "spot"], ["Who", "who"], ["Device", "device"],
      ["Reason / source", "reason"]],
    boxes: [["When (PT)", "at", "when"], ["Event", "event"], ["Box", "box"], ["Who", "who"], ["Device", "device"],
      ["From", "from"], ["To", "to"], ["Pcs", "pcs", "num"],
      ["What / why", r => [r.contents, r.reason, r.order ? `order ${r.order}` : ""].filter(Boolean).join(" · ")]],
    movements: [["When (PT)", "at", "when"], ["Type", "type"], ["Spot", "spot"], ["Style", "style"], ["Color", "color"],
      ["Size", "size"], ["Qty", r => signed(r.qty), "num"], ["After", "qty_after", "num"], ["Who", "who"],
      ["Device", "device"], ["Reason", "reason"]],
    people: [["Who", "who"], ["Actions", "actions", "num"], ["Movements", "movements", "num"], ["Box events", "box_events", "num"],
      ["Spot changes", "spot_changes", "num"], ["Flags", "flags", "num"], ["Pcs in", "pcs_in", "num"],
      ["Pcs out", "pcs_out", "num"], ["Pcs moved", "pcs_moved", "num"], ["Devices", r => r.devices.join(", ")],
      ["First (PT)", "first", "when"], ["Last (PT)", "last", "when"]],
  };

  function groupTable(title, groups, extraNote) {
    const wrap = el("div", "space-y-1");
    wrap.appendChild(el("h3", "text-xs font-black uppercase text-slate-400", title));
    const cols = [["", "key"], ["Movements", "movements", "num"], ["Pcs in", "pcs_in", "num"], ["Pcs out", "pcs_out", "num"],
      ["Net", g => signed(g.net), "num"]];
    const box = el("div", "overflow-x-auto");
    box.appendChild(table(cols, groups));
    wrap.appendChild(box);
    if (extraNote) wrap.appendChild(el("p", "text-xs text-slate-400", extraNote));
    return wrap;
  }

  function totals(section, data) {
    const box = part(section, "totals");
    box.replaceChildren();
    const t = data.totals;
    if (section === "spots") {
      box.appendChild(el("p", "font-bold", "Totals: " + Object.entries(t).map(([k, v]) => `${k} ${v}`).join(" · ")));
    } else if (section === "boxes") {
      const rows = Object.entries(t).map(([k, v]) => ({ k, ...v }));
      box.appendChild(table([["Totals", "k"], ["Events", "events", "num"], ["Boxes", "boxes", "num"], ["Pcs", "pcs", "num"]], rows));
    } else if (section === "movements") {
      const a = t.all;
      box.appendChild(el("p", "font-bold", `Totals: ${a.movements} movements · ${a.pcs_in} pcs in · ${a.pcs_out} pcs out · net ${signed(a.net)}`));
      box.appendChild(groupTable("Per type", t.by_type));
      box.appendChild(groupTable("Per spot", t.by_spot, t.spots > t.by_spot.length ? `Top ${t.by_spot.length} of ${t.spots} spots; the download has them all.` : ""));
      box.appendChild(groupTable("Per style", t.by_style, t.styles > t.by_style.length ? `Top ${t.by_style.length} of ${t.styles} styles; the download has them all.` : ""));
    } else if (section === "people") {
      box.appendChild(el("p", "font-bold", `Totals: ${t.people} people · ${t.actions} actions · ${t.pcs_in} pcs in · ${t.pcs_out} pcs out · ${t.pcs_moved} pcs moved`));
    }
  }

  async function loadSection(section) {
    const query = buildQuery(state.filters, { page: state.pages[section], size: state.size });
    const data = await getJson(`/api/activity/${section}?${query}`).catch(e => { message(e.message); return null; });
    if (!data) return;
    const box = part(section, "table");
    box.replaceChildren(data.rows.length ? table(COLUMNS[section], data.rows) : el("p", "text-sm text-slate-400", "Nothing in this period."));
    pager(section, data);
    totals(section, data);
  }

  function fillSelect(select, items, keep, label) {
    const first = select.options[0];
    select.replaceChildren(first);
    items.forEach(it => {
      const o = el("option", "", label(it));
      o.value = typeof it === "object" ? String(it.id) : it;
      select.appendChild(o);
    });
    select.value = keep;
    if (select.value !== keep) select.value = "";
  }

  function renderTiles(tiles) {
    const box = $("tiles");
    box.replaceChildren();
    tileList(tiles).forEach(t => {
      const card = el("div", "bg-slate-900 border border-slate-800 rounded-2xl p-3");
      card.append(el("div", "text-xs text-slate-400 font-bold", t.label), el("div", "text-2xl font-black", t.value),
        el("div", "text-xs text-slate-400", t.sub));
      box.appendChild(card);
    });
  }

  function readFilters() {
    state.filters.from = $("dateFrom").value;
    state.filters.to = $("dateTo").value;
    state.filters.user = $("userFilter").value;
    state.filters.spot = $("spotFilter").value;
    state.filters.style = $("styleFilter").value;
    state.filters.device = $("deviceFilter").value;
  }

  async function loadAll() {
    message("");
    readFilters();
    SECTION_NAMES.forEach(s => { state.pages[s] = 1; });
    const query = buildQuery(state.filters);
    let s;
    try {
      s = await getJson(`/api/activity/summary?${query}`);
    } catch (e) {
      message(e.message);
      return;
    }
    $("periodText").textContent = periodText(s.filters);
    $("downloadLink").href = `/api/activity.xlsx?${query}`;
    fillSelect($("userFilter"), s.options.users, state.filters.user || "", u => u.name);
    fillSelect($("deviceFilter"), s.options.devices, state.filters.device || "", d => d);
    if (!$("dateFrom").value) $("dateFrom").value = s.filters.from;
    if (!$("dateTo").value) $("dateTo").value = s.filters.to;
    renderTiles(s.tiles);
    SECTION_NAMES.forEach(name => loadSection(name));
  }

  document.querySelectorAll(".preset").forEach(b => b.addEventListener("click", () => {
    state.filters.preset = b.dataset.preset;
    document.querySelectorAll(".preset").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
    show($("rangeBox"), b.dataset.preset === "range");
    if (b.dataset.preset !== "range") loadAll();
  }));
  $("showBtn").addEventListener("click", loadAll);
  ["spotFilter", "styleFilter"].forEach(id => $(id).addEventListener("keydown", e => { if (e.key === "Enter") loadAll(); }));
  loadAll();
}
