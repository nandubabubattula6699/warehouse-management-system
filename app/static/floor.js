// Floor app (/floor), F2: HOME + universal SCANNER + Search. READ ONLY: only GET requests to existing APIs.
// F3 "+ Add box" and "Map" are in floor_tasks.js.
// Plan: docs/plans/floor-app.md. Uses scanner.js (loaded first): normalizeScanText, LOCATION_PATTERN, BOX_PATTERN.
// Every value from the server or a scan is shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/floor.test.js)
const PRODUCT_PATTERN = /^[0-9]{8,14}$/;                         // UPC-A / EAN-13 / GTIN: not linked to styles yet
const STYLE_PATTERN = /^[A-Z0-9][A-Z0-9 ._\-/]{1,39}$/;

// What a scanned or typed text is: { kind: "spot" | "box" | "product" | "style" | "badge" | "unknown" | "empty", code }.
// A worker badge is caught first and its code is dropped: never looked up, never shown, never in a URL.
function classifyScan(raw) {
  const text = String(raw || "").trim();
  if (!text) return { kind: "empty", code: "" };
  if (hasWorkerBadge(text)) return { kind: "badge", code: "" };
  const code = normalizeScanText(text);
  if (LOCATION_PATTERN.test(code)) return { kind: "spot", code };
  if (BOX_PATTERN.test(code)) return { kind: "box", code };
  if (PRODUCT_PATTERN.test(code)) return { kind: "product", code };
  const style = text.toUpperCase().replace(/\s+/g, " ");
  if (STYLE_PATTERN.test(style) && !/^https?:/i.test(text)) return { kind: "style", code: style };
  return { kind: "unknown", code: text.slice(0, 60) };
}

// Box states in plain words. where = the spot code (or null).
function boxStateText(state, where) {
  return {
    IN_STOCK: { label: "In stock", tone: "ok", text: where ? `On spot ${where}` : "In stock" },
    MISSING: { label: "Missing", tone: "bad", text: where ? `Not found at the last count. Last seen at ${where}.` : "Not found at the last count." },
    BLANK: { label: "Blank label", tone: "warn", text: "Label printed, nothing recorded in this box yet. Not in stock." },
    WAITING: { label: "Waiting to be mapped", tone: "warn", text: "Filled, not on a shelf yet. Not in stock until it is mapped." },
    EMPTY: { label: "Empty", tone: "bad", text: "This box is empty (used up). Its number is never used again." },
    VOID: { label: "Voided label", tone: "bad", text: "This label was voided (spoiled or lost). Its number is never used." },
  }[state] || { label: String(state || "Unknown"), tone: "bad", text: "" };
}

// /api/styles/{style} -> { style, total, spots: [{ location, part, pcs, lines: ["BLACK M 8", ...] }] }, biggest first.
function styleSummary(detail) {
  const spots = new Map();
  (detail.items || []).forEach(i => {
    const key = i.location || "(no location)";
    if (!spots.has(key)) spots.set(key, { location: key, part: i.warehouse_part === "PART_1" ? "Part 1" : "Part 2", pcs: 0, lines: [] });
    const s = spots.get(key);
    s.pcs += i.quantity || 0;
    s.lines.push(`${i.color || "STANDARD"} ${i.size || "OS"} ${i.quantity || 0}`);
  });
  const list = [...spots.values()].sort((a, b) => b.pcs - a.pcs || a.location.localeCompare(b.location));
  return { style: detail.style, total: list.reduce((n, s) => n + s.pcs, 0), spots: list };
}

// /api/locations/lookup -> { code, description, pcs, boxes, boxCount, styles: ["VDA · BLACK: 24 pcs", ...] }.
function spotSummary(data) {
  const per = new Map();
  (data.items || []).forEach(i => {
    const key = `${i.style} · ${i.color || "STANDARD"}`;
    per.set(key, (per.get(key) || 0) + (i.quantity || 0));
  });
  const boxes = data.boxes || [];
  return {
    code: data.code, description: data.description || "", pcs: data.pieces || 0, active: data.active !== false,
    boxCount: boxes.filter(b => b.state === "IN_STOCK").length, missing: boxes.filter(b => b.state === "MISSING").length,
    styles: [...per.entries()].map(([k, n]) => `${k}: ${n} pcs`),
    boxes: boxes.map(b => ({ code: b.code, state: b.state,
      text: (b.summary.mixed ? `MIXED · ${b.summary.line_count} lines` : `${b.summary.style} · ${b.summary.color}`) +
            ` · ${b.summary.total} pcs` })),
  };
}

// Keyboard-wedge scanners type a whole code in a few ms, then Enter. times = keydown timestamps (ms) of the text.
function isFastEntry(times, maxAvgMs = 35) {
  if (!times || times.length < 4) return false;
  return (times[times.length - 1] - times[0]) / (times.length - 1) <= maxAvgMs;
}

// "Filled by Ana on 12/23/2026, 9:14 AM" (Add box). at = ISO time from the server.
function filledText(by, at) {
  let when = "";
  if (at) { const d = new Date(at); when = isNaN(d) ? String(at) : d.toLocaleString([], { dateStyle: "short", timeStyle: "short" }); }
  return "Filled" + (by ? ` by ${by}` : "") + (when ? ` on ${when}` : "");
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

// The scan card buttons open the floor flows (floor_tasks.js, floor_more.js) with the spot / box filled in.
const actionTasks = { mapHere: "startMap", recount: "startRecount", move: "startMove", takeOut: "startTakeOut" };

if (typeof module !== "undefined" && module.exports) {
  module.exports = { classifyScan, boxStateText, styleSummary, spotSummary, isFastEntry, actionTasks, filledText,
    boxStoryView };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("home")) {
  const $ = id => document.getElementById(id);

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  }

  async function getJson(url) {
    const res = await fetch(url, { headers: { Accept: "application/json" } });
    if (res.status === 401) { window.FloorSignIn.required(); throw new Error("You were signed out. Sign in, then try again."); }
    window.FloorSignIn.active();
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    return { status: res.status, data };
  }

  // ------------------------------------------------ look up what a code is (never changes anything)
  async function identify(raw, fromScan) {
    const res = await lookup(classifyScan(raw), fromScan);
    if (res.kind === "unknown") res.scan = fromScan;
    return res;
  }

  async function lookup(c, fromScan) {
    if (c.kind === "badge") return { kind: "badge" };        // no request
    if (c.kind === "spot") {
      const r = await getJson(`/api/locations/lookup?q=${encodeURIComponent(c.code)}`);
      if (r.status === 200) return { kind: "spot", data: spotSummary(r.data) };
      return { kind: "unknown", code: c.code, why: "This spot is not in the system." };
    }
    if (c.kind === "box") {
      const r = await getJson(`/api/boxes/lookup?q=${encodeURIComponent(c.code)}`);
      if (r.status === 200) return { kind: "box", data: r.data };
      return { kind: "unknown", code: c.code, why: "This box number is not in the system." };
    }
    if (c.kind === "product") {
      return { kind: "unknown", code: c.code, why: "Product barcodes (UPC / EAN) are not linked to styles yet. Search the style instead." };
    }
    if (c.kind === "style") {
      const r = await getJson(`/api/styles/${encodeURIComponent(c.code)}`);
      if (r.status === 200) return { kind: "style", data: styleSummary(r.data) };
      if (!fromScan) {                    // typed: offer close matches
        const m = await getJson(`/api/styles?q=${encodeURIComponent(c.code)}&limit=20`);
        if (m.status === 200 && m.data && m.data.length) return { kind: "matches", code: c.code, data: m.data };
      }
      return { kind: "unknown", code: c.code, why: fromScan ? "" : "No style, box or spot found." };
    }
    return { kind: "unknown", code: c.code, why: "" };
  }

  // ------------------------------------------------ cards
  const toneCls = { ok: "bg-emerald-500 text-slate-950", warn: "bg-amber-400 text-slate-950", bad: "bg-red-600 text-white" };

  function actionButton(label, task, code, enabled) {
    const b = el("button", "tap flex-1 rounded-xl font-black flex items-center justify-center text-lg " +
      (enabled ? "bg-orange-500 active:bg-orange-600 text-slate-950" : "bg-slate-800 text-slate-500"), label);
    b.type = "button";
    if (!enabled) { b.disabled = true; return b; }
    b.addEventListener("click", () => {
      const start = window.FloorTasks && window.FloorTasks[actionTasks[task]];
      if (start) start(code);
    });
    return b;
  }

  // History (California time, newest last): the newest few; "Full history" shows every step.
  function storyBlock(d) {
    const wrap = el("div", "border-t border-slate-700 pt-2 space-y-1");
    wrap.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-slate-400", "History (California time, newest last)"));
    const list = el("ul", "text-sm space-y-1");
    const btn = el("button", "tap w-full rounded-xl bg-slate-900 border border-slate-700 font-bold text-sm");
    btn.type = "button";
    function draw(full) {
      const view = boxStoryView(d, full);
      list.replaceChildren(...view.lines.map(t => el("li", "text-slate-200", t)));
      btn.textContent = full ? "Show less" : `Full history (${view.total})`;
      btn.style.display = full || view.hidden > 0 ? "" : "none";
      btn.onclick = () => draw(!full);
    }
    draw(false);
    wrap.append(list, btn);
    return wrap;
  }

  function card(result) {
    const box = el("div", "rounded-2xl bg-slate-800 border border-slate-700 p-4 space-y-3");
    if (result.kind === "spot") {
      const d = result.data;
      box.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", "Spot"));
      box.appendChild(el("div", "text-3xl font-black font-mono", d.code));
      if (d.description) box.appendChild(el("div", "text-sm text-slate-300", d.description));
      if (!d.active) box.appendChild(el("div", "text-sm font-bold text-red-300", "This spot is switched off."));
      box.appendChild(el("div", "text-lg font-bold", `${d.pcs} pcs · ${d.boxCount} box(es)` + (d.missing ? ` · ${d.missing} missing` : "")));
      if (!d.styles.length && !d.boxes.length) box.appendChild(el("div", "text-slate-400", "Empty: nothing recorded here."));
      if (d.styles.length) {
        const ul = el("ul", "text-sm space-y-1");
        d.styles.forEach(t => ul.appendChild(el("li", "font-mono", t)));
        box.appendChild(ul);
      }
      if (d.boxes.length) {
        const ul = el("ul", "text-sm space-y-1 border-t border-slate-700 pt-2");
        d.boxes.forEach(b => {
          const li = el("li", "flex gap-2 items-baseline");
          li.appendChild(el("span", "font-mono font-bold text-orange-300", b.code));
          if (b.state !== "IN_STOCK") li.appendChild(el("span", "text-xs font-bold text-red-300", boxStateText(b.state).label));
          li.appendChild(el("span", "text-slate-300", b.text));
          ul.appendChild(li);
        });
        box.appendChild(ul);
      }
      const row = el("div", "flex gap-2");
      row.append(actionButton("Map here", "mapHere", d.code, d.active),
                 actionButton("Recount", "recount", d.code, d.active));
      box.appendChild(row);
    } else if (result.kind === "box") {
      const d = result.data;
      const st = boxStateText(d.state, d.location);
      box.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", "Box"));
      const head = el("div", "flex items-center gap-3 flex-wrap");
      head.appendChild(el("span", "text-3xl font-black font-mono", d.code));
      head.appendChild(el("span", "px-2 py-1 rounded-lg text-xs font-black uppercase " + toneCls[st.tone], st.label));
      box.appendChild(head);
      if (d.used_up) {
        const banner = el("div", "rounded-xl border-2 border-red-500 bg-red-950/40 px-3 py-2 space-y-1");
        boxStoryView(d, false).banner.forEach((t, i) => banner.appendChild(el("div", i ? "text-sm text-red-200" : "font-black", t)));
        box.appendChild(banner);
      } else if (st.text) box.appendChild(el("div", "text-sm text-slate-300", st.text));
      if (d.filled_by || d.filled_at) box.appendChild(el("div", "text-sm text-slate-300", filledText(d.filled_by, d.filled_at)));
      if (d.lines && d.lines.length) {
        box.appendChild(el("div", "text-lg font-bold", `${d.summary.total} pcs`));
        const ul = el("ul", "text-sm font-mono space-y-1");
        d.lines.forEach(l => ul.appendChild(el("li", "", `${l.style} · ${l.color} · ${l.size} · ${l.qty}`)));
        box.appendChild(ul);
      }
      (d.check || []).forEach(t => box.appendChild(el("div", "text-sm text-amber-300", "Check: " + t)));
      if (d.state === "IN_STOCK") {
        const row = el("div", "flex gap-2");
        row.append(actionButton("Move", "move", d.code, true), actionButton("Take out", "takeOut", d.code, true));
        box.appendChild(row);
      }
      if ((d.story || []).length) box.appendChild(storyBlock(d));
    } else if (result.kind === "style") {
      const d = result.data;
      box.appendChild(el("div", "text-xs font-bold uppercase tracking-wider text-orange-400", "Style"));
      box.appendChild(el("div", "text-3xl font-black font-mono break-all", d.style));
      box.appendChild(el("div", "text-lg font-bold", `${d.total} pcs in ${d.spots.length} spot(s)`));
      const ul = el("ul", "space-y-2");
      d.spots.forEach(s => {
        const li = el("li", "rounded-xl bg-slate-900 px-3 py-2");
        const top = el("div", "flex justify-between gap-2");
        top.appendChild(el("span", "font-mono font-bold text-orange-300", s.location));
        top.appendChild(el("span", "font-bold", `${s.pcs} pcs`));
        li.appendChild(top);
        li.appendChild(el("div", "text-xs text-slate-400 font-mono", `${s.part} · ${s.lines.join(" · ")}`));
        ul.appendChild(li);
      });
      box.appendChild(ul);
    } else if (result.kind === "matches") {
      box.appendChild(el("div", "text-sm text-slate-300", `No style "${result.code}". Did you mean:`));
      result.data.forEach(m => {
        const b = el("button", "tap w-full text-left rounded-xl bg-slate-900 px-3 font-mono font-bold", `${m.style} · ${m.total_qty} pcs`);
        b.type = "button";
        b.addEventListener("click", () => showResult(m.style, false));
        box.appendChild(b);
      });
    } else if (result.kind === "badge") {
      box.className = "rounded-2xl bg-slate-800 border-2 border-amber-400 p-4 space-y-2";
      box.appendChild(el("div", "text-2xl font-black text-amber-300", "That is a worker badge"));
      box.appendChild(el("div", "text-sm text-slate-300", "It was not looked up or sent. To change worker, tap \"Not you? Sign out\" and scan the badge there."));
    } else {
      box.className = "rounded-2xl bg-slate-800 border-2 border-red-500 p-4 space-y-2";
      box.appendChild(el("div", "text-2xl font-black text-red-300", result.scan === false ? "Nothing found" : "Not an Alexander label"));
      if (result.code) box.appendChild(el("div", "font-mono text-sm text-slate-300 break-all", result.code));
      box.appendChild(el("div", "text-sm text-slate-400", result.why || "Nothing was changed."));
    }
    return box;
  }

  function errorCard(text) {
    return card({ kind: "unknown", code: "", why: text });
  }

  // ------------------------------------------------ home: search + Bluetooth scanners
  async function showResult(raw, fromScan) {
    const out = $("results");
    if (hasWorkerBadge(raw)) $("searchInput").value = "";     // don't leave the code on screen
    out.textContent = "";
    out.style.display = "";
    out.appendChild(el("div", "text-sm text-slate-400", "Looking up…"));
    let res;
    try { res = await identify(raw, fromScan); } catch (e) { res = null; out.textContent = ""; out.appendChild(errorCard(e.message)); return; }
    out.textContent = "";
    out.appendChild(card(res));
    const clear = el("button", "tap w-full rounded-xl text-slate-400 text-sm", "Clear");
    clear.type = "button";
    clear.addEventListener("click", () => { out.textContent = ""; out.style.display = "none"; $("searchInput").value = ""; });
    out.appendChild(clear);
  }

  let keyTimes = [];
  $("searchInput").addEventListener("keydown", ev => {
    if (ev.key === "Enter") return;
    if (ev.key && ev.key.length === 1) keyTimes.push(performance.now()); else keyTimes = [];
  });
  $("searchForm").addEventListener("submit", ev => {
    ev.preventDefault();
    const input = $("searchInput");
    const v = input.value.trim();
    const scanned = isFastEntry(keyTimes);
    keyTimes = [];
    if (!v) return;
    showResult(v, scanned);
    if (scanned) input.select(); else input.blur();     // a trigger scanner can send the next code right away
  });

  // A Bluetooth scanner typing while nothing is focused: collect the keys, Enter = a scan.
  let wedge = "", wedgeTimes = [];
  document.addEventListener("keydown", ev => {
    const t = ev.target;
    if (window.FloorSignIn.visible()) { wedge = ""; wedgeTimes = []; return; }      // the sign-in screen reads badges itself
    if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA")) return;
    if (document.getElementById("scannerOverlay") && document.getElementById("scannerOverlay").style.display !== "none") return;
    if (ev.key === "Enter") {
      if (wedge && isFastEntry(wedgeTimes)) { $("searchInput").value = wedge; showResult(wedge, true); }
      wedge = ""; wedgeTimes = [];
    } else if (ev.key && ev.key.length === 1) {
      wedge += ev.key; wedgeTimes.push(performance.now());
    }
  });

  // ------------------------------------------------ SCANNER: handheld mode, camera stays open
  $("scannerBtn").addEventListener("click", () => {
    let seq = 0;
    window.Scanner.open({
      title: "Scanner",
      continuous: true,
      onResult: async (value) => {
        const mine = ++seq;
        const panel = window.Scanner.card();
        panel.textContent = "";
        panel.appendChild(el("div", "text-sm text-slate-400", hasWorkerBadge(value) ? "…" : `Looking up ${String(value).slice(0, 40)}…`));
        window.Scanner.showCard(true);
        let res;
        try { res = await identify(value, true); } catch (e) { res = { kind: "unknown", code: "", why: e.message }; }
        if (mine !== seq) return;          // a newer scan is already showing
        panel.textContent = "";
        panel.appendChild(card(res));
        panel.appendChild(el("div", "text-center text-xs text-slate-500 pt-2", "Ready for the next scan"));
        window.Scanner.showCard(true);
      },
    });
  });

  // Scan icon in the search bar: one read, the code goes into the search.
  $("searchScanBtn").addEventListener("click", () => window.Scanner.open({
    title: "Scan into search",
    onResult: value => { $("searchInput").value = value; showResult(value, true); },
  }));

  // Built-in scanner mode (floor_hardware.js): a trigger scan on Home. A badge never goes into the search field.
  window.FloorHome = {
    scan: code => { $("searchInput").value = hasWorkerBadge(code) ? "" : String(code).trim(); showResult(code, true); },
  };

  window.FloorSignIn.start();        // who is signed in? (floor_signin.js); nobody -> the sign-in screen stays
}
