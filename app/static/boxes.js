// Label boxes (/boxes, ADMIN or MANAGER): scan a spot, make boxes from the rows already there, preview, save, print.
// The server checks everything again (app/boxes.py); this page only helps build the list. textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/boxes.test.js)
// Pieces of each row not in a box yet, minus what the unsaved boxes on this page already take.
function freeAfterPending(rows, pending) {
  const free = {};
  rows.forEach(r => { free[r.id] = r.free; });
  pending.forEach(b => b.lines.forEach(l => { free[l.item_id] = (free[l.item_id] || 0) - l.qty; }));
  return free;
}

// "Whole row = one box": every piece of the row not in a box yet.
function wholeRowBox(row, free) {
  return free > 0 ? [{ lines: [{ item_id: row.id, qty: free }] }] : [];
}

// "Split by pcs/box": full boxes of pcs_per_box; the rest stays unboxed (loose).
function splitByPack(row, free) {
  const pack = Number(row.pcs_per_box);
  if (!Number.isInteger(pack) || pack < 1 || free < pack) return { boxes: [], loose: Math.max(free, 0) };
  const n = Math.floor(free / pack);
  return { boxes: Array.from({ length: n }, () => ({ lines: [{ item_id: row.id, qty: pack }] })), loose: free - n * pack };
}

// One mixed box from typed pieces per row: { box } or { error }.
function mixedBox(rows, entered, free) {
  const lines = [];
  for (const r of rows) {
    const raw = String(entered[r.id] === undefined ? "" : entered[r.id]).trim();
    if (!raw) continue;
    const n = Number(raw);
    if (!/^[0-9]+$/.test(raw) || !Number.isInteger(n) || n < 1) return { error: `${r.style} ${r.color} ${r.size}: enter whole pieces (1 or more).` };
    if (n > (free[r.id] || 0)) return { error: `${r.style} ${r.color} ${r.size}: only ${Math.max(free[r.id] || 0, 0)} pcs are not in a box.` };
    lines.push({ item_id: r.id, qty: n });
  }
  if (!lines.length) return { error: "Type the pieces for the mixed box in the \"Mixed box pcs\" column first." };
  return { box: { lines } };
}

// Box numbers typed for reprint / void: "LPN10000101, LPN10000102" or a range "LPN10000101..LPN10000130"
// (or "LPN10000101-LPN10000130"). Returns { codes } or { error }; nothing is guessed.
const BOX_RE = /^LPN[0-9]{8}$/;
function expandBoxCodes(text, max = 1000) {
  const codes = [];
  const tokens = String(text || "").toUpperCase().split(/[\s,;]+/).filter(Boolean);
  for (const t of tokens) {
    const m = t.match(/^(LPN[0-9]{8})(?:\.\.|-)(LPN[0-9]{8})$/);
    if (m) {
      const a = Number(m[1].slice(3)), b = Number(m[2].slice(3));
      if (b < a) return { error: `${t}: the range must go from low to high.` };
      if (codes.length + (b - a + 1) > max) return { error: `At most ${max} numbers at a time.` };
      for (let n = a; n <= b; n++) codes.push("LPN" + String(n).padStart(8, "0"));
      continue;
    }
    if (!BOX_RE.test(t)) return { error: `'${t.slice(0, 40)}' is not a box number (LPN + 8 digits).` };
    codes.push(t);
    if (codes.length > max) return { error: `At most ${max} numbers at a time.` };
  }
  const unique = [...new Set(codes)];
  if (!unique.length) return { error: "Type at least one box number." };
  return { codes: unique };
}

// Exact numbers as short runs: ["LPN10000001", "LPN10000002", "LPN10000005"] -> "LPN10000001–LPN10000002, LPN10000005".
function numberRuns(codes) {
  const nums = codes.map(c => Number(c.slice(3))).sort((a, b) => a - b);
  const fmt = n => "LPN" + String(n).padStart(8, "0");
  const runs = [];
  nums.forEach(n => {
    const last = runs[runs.length - 1];
    if (last && n === last[1] + 1) last[1] = n; else runs.push([n, n]);
  });
  return runs.map(([a, b]) => (a === b ? fmt(a) : `${fmt(a)}–${fmt(b)}`)).join(", ");
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { freeAfterPending, wholeRowBox, splitByPack, mixedBox, expandBoxCodes, numberRuns };
}

// ---------------------------------------------------------------- browser part
if (typeof window !== "undefined" && typeof document !== "undefined") {
  const $ = id => document.getElementById(id);
  let spot = null, pending = [], planHash = null;

  const show = (id, on) => { const el = $(id); el.hidden = false; el.style.display = on ? "" : "none"; };
  const cell = (tag, cls, txt) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    e.textContent = txt === null || txt === undefined ? "" : String(txt);
    return e;
  };
  const button = (label, cls, onClick) => {
    const b = cell("button", cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  };
  const rowName = id => { const r = spot.rows.find(x => x.id === id); return r ? `${r.style} ${r.color} ${r.size}` : `row ${id}`; };
  const message = text => { $("message").textContent = text || ""; show("message", !!text); };

  async function api(url, body) {
    const res = await fetch(url, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    let data = {};
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    return data;
  }

  function changed() {           // the list changed: an old preview no longer applies
    planHash = null;
    $("applyBtn").disabled = true;
    show("preview", false);
    renderRows();
    renderPending();
  }

  function renderRows() {
    const free = freeAfterPending(spot.rows, pending);
    const tbody = $("rows");
    tbody.textContent = "";
    spot.rows.forEach(r => {
      const tr = cell("tr", "border-t border-slate-800 align-middle");
      tr.appendChild(cell("td", "py-1 pr-2 font-mono", r.style));
      tr.appendChild(cell("td", "pr-2", r.color));
      tr.appendChild(cell("td", "pr-2", r.size));
      tr.appendChild(cell("td", "text-right pr-2", r.pcs_per_box));
      tr.appendChild(cell("td", "text-right pr-2 font-bold", r.quantity));
      tr.appendChild(cell("td", "text-right pr-2", r.boxed || ""));
      tr.appendChild(cell("td", "text-right pr-2 font-bold text-amber-300", Math.max(free[r.id], 0)));
      const make = cell("td", "pl-2 py-1 space-x-1 whitespace-nowrap");
      const btn = "bg-slate-800 hover:bg-slate-700 border border-slate-700 px-2 py-1 rounded text-[11px] font-semibold disabled:opacity-40";
      const whole = button("Whole row = 1 box", btn, () => { pending.push(...wholeRowBox(r, free[r.id])); changed(); });
      whole.disabled = free[r.id] < 1;
      make.appendChild(whole);
      const split = splitByPack(r, free[r.id]);
      if (split.boxes.length) {
        make.appendChild(button(`${split.boxes.length} box(es) of ${r.pcs_per_box}` + (split.loose ? ` (+${split.loose} loose)` : ""),
          btn, () => { pending.push(...split.boxes); changed(); }));
      }
      tr.appendChild(make);
      const mix = cell("td", "text-right");
      const input = document.createElement("input");
      input.type = "text"; input.inputMode = "numeric"; input.dataset.item = r.id;
      input.className = "mixed-pcs w-16 bg-slate-950 border border-slate-700 rounded px-2 py-1 text-right text-sm";
      mix.appendChild(input);
      tr.appendChild(mix);
      tbody.appendChild(tr);
    });
  }

  function renderPending() {
    const box = $("pending");
    box.textContent = "";
    if (!pending.length) {
      box.appendChild(cell("div", "text-xs text-slate-400", "None yet. Use the buttons in the table."));
      return;
    }
    pending.forEach((b, i) => {
      const row = cell("div", "flex items-center gap-2 bg-slate-950 border border-slate-800 rounded-lg px-3 py-2");
      const total = b.lines.reduce((s, l) => s + l.qty, 0);
      const text = b.lines.length === 1 ? `${rowName(b.lines[0].item_id)}: ${total} pcs`
        : `MIXED · ${b.lines.length} lines: ` + b.lines.map(l => `${rowName(l.item_id)} ${l.qty}`).join(" · ") + ` (${total} pcs)`;
      row.appendChild(cell("span", "font-black text-slate-400", `Box ${i + 1}`));
      row.appendChild(cell("span", "flex-1", text));
      row.appendChild(button("Remove", "text-xs text-red-300 hover:text-red-200", () => { pending.splice(i, 1); changed(); }));
      box.appendChild(row);
    });
  }

  function renderBoxes() {
    const list = $("boxes");
    list.textContent = "";
    if (!spot.boxes.length) list.appendChild(cell("div", "text-xs text-slate-400", "No boxes recorded here yet."));
    spot.boxes.forEach(b => {
      const label = cell("label", "flex items-center gap-2 bg-slate-950 border border-slate-800 rounded-lg px-3 py-2");
      const tick = document.createElement("input");
      tick.type = "checkbox"; tick.className = "print-tick"; tick.value = b.code;
      tick.checked = !b.printed;
      tick.addEventListener("change", updatePrintBtn);
      label.appendChild(tick);
      label.appendChild(cell("span", "font-mono font-black text-amber-400", b.code));
      if (b.state !== "IN_STOCK") label.appendChild(cell("span", "text-xs font-bold text-red-400", b.state));
      const s = b.summary;
      label.appendChild(cell("span", "font-semibold", s.mixed ? `MIXED · ${s.line_count} lines` : `${s.style} · ${s.color}`));
      label.appendChild(cell("span", "text-slate-400 flex-1", `${s.size_parts.join(" · ")} (${s.total} pcs)`));
      label.appendChild(cell("span", "text-[11px] " + (b.printed ? "text-slate-500" : "text-amber-300"), b.printed ? "printed" : "not printed yet"));
      list.appendChild(label);
    });
    updatePrintBtn();
  }

  function updatePrintBtn() {
    $("printBtn").disabled = !document.querySelectorAll(".print-tick:checked").length;
  }

  async function openSpot(raw) {
    message("");
    const code = String(raw || "").trim();
    if (!code) return;
    try {
      spot = await api(`/api/boxes/spot?code=${encodeURIComponent(code)}`);
    } catch (e) {
      show("spot", false);
      return message(e.message);
    }
    pending = [];
    $("spotCode").textContent = spot.code;
    $("spotDesc").textContent = spot.description;
    $("spotTotals").textContent = spot.rows.length
      ? `${spot.pieces} pcs in ${spot.rows.length} row(s); ${spot.boxed} pcs already in boxes.`
      : "No active stock rows here. Map the stock first.";
    changed();
    renderBoxes();
    show("spot", true);
  }

  $("locForm").addEventListener("submit", ev => {
    ev.preventDefault();
    openSpot($("locInput").value);
    $("locInput").value = "";
  });
  $("cameraBtn").addEventListener("click", () => window.Scanner.open({
    title: "Scan the location label", accept: window.Scanner.acceptLocation, onResult: code => openSpot(code),
  }));

  $("addMixed").addEventListener("click", () => {
    const entered = {};
    document.querySelectorAll(".mixed-pcs").forEach(i => { entered[i.dataset.item] = i.value; });
    const r = mixedBox(spot.rows, entered, freeAfterPending(spot.rows, pending));
    if (r.error) return message(r.error);
    message("");
    pending.push(r.box);
    changed();
  });

  const body = () => ({ code: spot.code, boxes: pending, note: $("note").value.trim() || null });

  $("previewBtn").addEventListener("click", async () => {
    message("");
    if (!pending.length) return message("Add at least one box first.");
    let plan;
    try { plan = await api("/api/boxes/label/preview", body()); } catch (e) { return message(e.message); }
    const out = $("preview");
    out.textContent = "";
    out.appendChild(cell("div", "font-bold", `${plan.box_count} box(es), ${plan.pieces} pcs. No stock changes: the pieces stay on their rows.`));
    plan.boxes.forEach(b => {
      const s = b.summary;
      const head = s.mixed ? `MIXED · ${s.line_count} lines` : `${s.style || ""} · ${s.color || ""}`;
      out.appendChild(cell("div", b.errors.length ? "text-red-300" : "text-slate-200",
        `Box ${b.box}: ${head} · ${s.size_parts.join(" · ")} (${s.total} pcs)` + (b.errors.length ? `: ${b.errors.join(" ")}` : "")));
    });
    plan.problems.forEach(p => out.appendChild(cell("div", "text-red-300", p)));
    show("preview", true);
    planHash = plan.can_apply ? plan.plan_hash : null;
    $("applyBtn").disabled = !plan.can_apply;
  });

  $("applyBtn").addEventListener("click", async () => {
    if (!planHash) return;
    $("applyBtn").disabled = true;
    let res;
    try { res = await api("/api/boxes/label/apply", { ...body(), plan_hash: planHash }); } catch (e) { return message(e.message); }
    const made = res.boxes.join(", ");
    await openSpot(spot.code);           // fresh rows and boxes; the new boxes are ticked for printing
    message("");
    const out = $("preview");
    out.textContent = "";
    out.appendChild(cell("div", "font-bold text-emerald-300", `Saved ${res.boxes.length} box(es): ${made}. Tick them below and print the labels.`));
    show("preview", true);
  });

  $("labelSize").addEventListener("change", () => {
    $("labelStartWrap").style.display = $("labelSize").value === "6240" ? "flex" : "none";
  });

  // Print labels into a tab opened on the tap (so phones don't block it). Throws the server's message on failure.
  async function printLabels(win, codes, reason, sizeId, startId) {
    const size = $(sizeId).value;
    try {
      const res = await fetch("/api/boxes/labels.pdf", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ codes, reason: reason || null, size, start: size === "6240" ? $(startId).value : null }),
      });
      if (!res.ok) {
        let detail = `Printing failed (${res.status})`;
        try { detail = (await res.json()).detail || detail; } catch (e) { /* not JSON */ }
        throw new Error(detail);
      }
      const url = URL.createObjectURL(await res.blob());
      if (win) win.location.href = url; else window.location.href = url;
    } catch (e) {
      if (win) win.close();
      throw e;
    }
  }

  $("printBtn").addEventListener("click", async () => {
    message("");
    const codes = [...document.querySelectorAll(".print-tick:checked")].map(t => t.value);
    if (!codes.length) return;
    const win = window.open("", "_blank");
    try {
      await printLabels(win, codes, $("reprintReason").value.trim(), "labelSize", "labelStart");
      $("reprintReason").value = "";
      await openSpot(spot.code);
    } catch (e) {
      message(e.message);
    }
  });

  // ------------------------------------------------------------ blank labels
  const blankMessage = (text, ok) => {
    const el = $("blankMessage");
    el.textContent = text || "";
    el.className = "text-sm " + (ok ? "text-emerald-300" : "text-red-300");
    show("blankMessage", !!text);
  };

  async function refreshUnprinted() {
    let data;
    try { data = await api("/api/boxes/blank/unprinted"); } catch (e) { return; }
    $("blankUnprintedText").textContent = data.count
      ? `Blank labels created but never printed: ${data.count} (${numberRuns(data.codes)}${data.count > data.codes.length ? ", …" : ""}).`
      : "";
    $("blankUnprintedBtn").dataset.codes = JSON.stringify(data.codes);
    show("blankUnprinted", data.count > 0);
  }

  $("blankSize").addEventListener("change", () => {
    $("blankStartWrap").style.display = $("blankSize").value === "6240" ? "flex" : "none";
  });

  $("blankCreateBtn").addEventListener("click", async () => {
    blankMessage("");
    const count = Number($("blankCount").value);
    if (!Number.isInteger(count) || count < 1 || count > 1000) return blankMessage("How many: a whole number from 1 to 1000.");
    const win = window.open("", "_blank");
    $("blankCreateBtn").disabled = true;
    let made;
    try {
      made = await api("/api/boxes/blank", { count, note: $("blankNote").value.trim() || null });
    } catch (e) {
      if (win) win.close();
      $("blankCreateBtn").disabled = false;
      return blankMessage(e.message);
    }
    const list = `${made.count} blank label(s): ${numberRuns(made.codes)}` + (made.consecutive ? "" : " (with gaps: other boxes took the numbers in between)");
    try {
      await printLabels(win, made.codes, null, "blankSize", "blankStart");
      blankMessage(`Created and sent to print ${list}.`, true);
    } catch (e) {
      blankMessage(`Created ${list}, but printing failed: ${e.message} Use "Print them" below.`);
    }
    $("blankCreateBtn").disabled = false;
    refreshUnprinted();
  });

  $("blankUnprintedBtn").addEventListener("click", async () => {
    blankMessage("");
    const codes = JSON.parse($("blankUnprintedBtn").dataset.codes || "[]");
    if (!codes.length) return;
    const win = window.open("", "_blank");
    try {
      await printLabels(win, codes, null, "blankSize", "blankStart");
      blankMessage(`Sent to print: ${numberRuns(codes)}.`, true);
    } catch (e) {
      blankMessage(e.message);
    }
    refreshUnprinted();
  });

  $("blankReprintBtn").addEventListener("click", async () => {
    blankMessage("");
    const r = expandBoxCodes($("blankCodes").value);
    if (r.error) return blankMessage(r.error);
    const win = window.open("", "_blank");
    try {
      await printLabels(win, r.codes, $("blankReason").value.trim(), "blankSize", "blankStart");
      blankMessage(`Sent to print: ${numberRuns(r.codes)}.`, true);
    } catch (e) {
      blankMessage(e.message);
    }
    refreshUnprinted();
  });

  $("blankVoidBtn").addEventListener("click", async () => {
    blankMessage("");
    const r = expandBoxCodes($("blankCodes").value);
    if (r.error) return blankMessage(r.error);
    const reason = $("blankReason").value.trim();
    if (!reason) return blankMessage("Voiding needs a reason (e.g. label printed crooked, sheet lost).");
    if (!window.confirm(`Void ${r.codes.length} blank label(s)? ${numberRuns(r.codes)}\nThis is final: these numbers are never used.`)) return;
    try {
      const res = await api("/api/boxes/void", { codes: r.codes, reason });
      blankMessage(`Voided ${res.count}: ${numberRuns(res.codes)}.`, true);
      $("blankCodes").value = "";
      $("blankReason").value = "";
    } catch (e) {
      blankMessage(e.message);
    }
    refreshUnprinted();
  });

  refreshUnprinted();
}
