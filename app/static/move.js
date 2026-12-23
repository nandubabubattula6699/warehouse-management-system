// Move boxes (/move, admin or manager): scan a box, then the new spot; preview (each line from → to), apply.
// The spot stays set after Apply, so the next box goes to the same spot. The server decides everything
// (app/box_stock.py, same rules as a box moved by Map); this page only collects input. Values shown with textContent.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/move.test.js)
const BOX_RE = /^LPN[0-9]{8}$/;

function scanCode(raw) {
  return String(raw || "").trim().replace(/\/+$/, "").split("/").pop().trim().toUpperCase();
}

// A scanned / typed box number joins the list once. -> { list, hint }
function addBoxCode(list, raw) {
  const code = scanCode(raw);
  if (!BOX_RE.test(code)) return { list, hint: "That is not a box label (LPN + 8 digits)." };
  if (list.includes(code)) return { list, hint: `${code} is already in the list.` };
  return { list: [...list, code], hint: "" };
}

// One preview card per moved line, and a card for each box with a problem.
function moveCards(plan) {
  const cards = [];
  plan.boxes.forEach(b => {
    if (b.errors.length) {
      cards.push({ title: b.code, badge: "fix", tone: "error", fields: [["Recorded at", b.from || ""]], errors: b.errors });
      return;
    }
    b.moves.forEach(m => cards.push({
      title: `${b.code} · ${m.style} · ${m.color} · ${m.size}`, badge: `${m.qty} pcs`, tone: m.hides_row ? "warn" : "info",
      fields: [[`From ${m.from}`, `${m.from_before} → ${m.from_after}${m.hides_row ? " (row hidden)" : ""}`],
               [`To ${m.to}`, `${m.to_before} → ${m.to_after}${m.new_row ? " (new row)" : ""}`],
               ["Pcs/box", m.pcs_per_box]],
      errors: [],
    }));
    if (!b.moves.length) {
      cards.push({ title: b.code, badge: "box only", tone: "info",
                   fields: [["From", b.from || ""], ["Note", "its stock is already recorded here: only the box moves"]],
                   errors: [] });
    }
  });
  return cards;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { addBoxCode, moveCards, scanCode };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("boxForm")) {
  const $ = id => document.getElementById(id);
  let boxes = [];
  let spot = "";
  let previewed = null;      // JSON of the payload that was previewed and may be applied

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  }
  function message(text) { $("message").textContent = text || ""; $("message").hidden = !text; }
  function invalidate() { previewed = null; $("applyBtn").disabled = true; }
  function payload() { return { code: spot, boxes: [...boxes], note: $("note").value.trim() || null }; }

  function renderBoxes() {
    const list = $("boxList");
    list.textContent = "";
    boxes.forEach(code => {
      const chip = el("span", "inline-flex items-center gap-2 bg-slate-800 border border-slate-700 rounded-lg px-2 py-1 font-mono text-sm");
      chip.appendChild(el("span", "", code));
      const x = el("button", "text-xs text-red-300", "✕");
      x.type = "button";
      x.title = "Remove";
      x.addEventListener("click", () => { boxes = boxes.filter(c => c !== code); renderBoxes(); changed(); });
      chip.appendChild(x);
      list.appendChild(chip);
    });
    if (!boxes.length) list.appendChild(el("span", "text-xs text-slate-500", "No box scanned yet."));
  }

  function changed() {
    invalidate();
    $("preview").hidden = true;
    if (spot && boxes.length) preview();   // a preview changes nothing
  }

  function addBox(raw) {
    const r = addBoxCode(boxes, raw);
    $("boxHint").textContent = r.hint;
    if (r.list === boxes) return false;
    boxes = r.list;
    renderBoxes();
    changed();
    return true;
  }
  function setSpot(raw) {
    const r = window.Scanner.acceptLocation(raw);
    if (!r.value) { message(r.hint); return; }
    message("");
    spot = r.value;
    $("spotCode").textContent = spot;
    changed();
  }

  function scanSpot() {
    window.Scanner.open({ title: "Scan the NEW spot", accept: window.Scanner.acceptLocation, onResult: setSpot });
  }
  function scanBox() {
    window.Scanner.open({
      title: "Scan the box label", accept: window.Scanner.acceptBox,
      onResult: code => { if (addBox(code) && !spot) setTimeout(scanSpot, 350); },   // box first, then the spot
    });
  }

  async function preview() {
    if (!spot || !boxes.length) { message("Scan a box and the new spot first."); return; }
    invalidate();
    const body = payload();
    const res = await fetch("/api/move/preview", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (JSON.stringify(payload()) !== JSON.stringify(body)) return;   // changed while waiting: a newer preview follows
    if (!res.ok) { message(data.detail || "Preview failed"); return; }
    message("");
    const box = $("preview");
    box.textContent = "";
    box.hidden = false;
    (data.problems || []).forEach(t => box.appendChild(el("div", "text-red-300 font-semibold", t)));
    const cards = el("div", "grid gap-2");
    moveCards(data).forEach(c => cards.appendChild(window.PreviewCards.makeCard(c)));
    box.appendChild(cards);
    box.appendChild(el("div", "font-semibold",
      `${data.boxes.length} box(es) → ${data.code} · ${data.pieces_moved} pcs move`));
    if (data.errors) box.appendChild(el("div", "text-red-300 font-semibold", `${data.errors} box(es) to fix. Nothing can be applied yet.`));
    if (data.can_apply) {
      previewed = JSON.stringify({ ...body, plan_hash: data.plan_hash });
      $("applyBtn").disabled = false;
    }
  }

  $("applyBtn").addEventListener("click", async () => {
    if (!previewed) return;
    const { plan_hash, ...sent } = JSON.parse(previewed);
    if (JSON.stringify(payload()) !== JSON.stringify(sent)) { invalidate(); message("Changed since the preview: preview again."); return; }
    $("applyBtn").disabled = true;
    const res = await fetch("/api/move/apply", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: previewed });
    const data = await res.json().catch(() => ({}));
    invalidate();
    if (!res.ok) { message(data.detail || "Move failed. Nothing was changed."); return; }
    const moved = boxes.join(", ");
    boxes = [];          // the spot stays: the next box goes to the same spot
    renderBoxes();
    $("note").value = "";
    $("preview").textContent = "";
    $("preview").appendChild(el("div", "text-emerald-300 font-semibold",
      `Moved to ${data.code}: ${moved} (${data.pieces_moved} pcs). Scan the next box for ${data.code}, or scan another spot.`));
    $("preview").hidden = false;
    $("boxCameraBtn").textContent = "Scan next box";
    $("boxInput").focus();
  });

  $("boxForm").addEventListener("submit", ev => { ev.preventDefault(); addBox($("boxInput").value); $("boxInput").value = ""; });
  $("spotForm").addEventListener("submit", ev => { ev.preventDefault(); setSpot($("spotInput").value); $("spotInput").value = ""; });
  $("boxCameraBtn").addEventListener("click", scanBox);
  $("spotCameraBtn").addEventListener("click", scanSpot);
  $("previewBtn").addEventListener("click", preview);
  $("note").addEventListener("input", invalidate);
  renderBoxes();
  // Opened from the floor app: /move?box=LPN10000001 (the box is listed; the new spot is still scanned).
  const startBox = new URLSearchParams(window.location.search).get("box");
  if (startBox) addBox(startBox);
}
