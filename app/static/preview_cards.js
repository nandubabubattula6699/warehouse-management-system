// Phone-friendly previews: one card per line / box instead of a wide table (used by /stock-scan and /move).
// Every value is shown with textContent. Node tests: tests/js/preview_cards.test.js.

// [label, value] pairs worth showing: empty values ("", null, undefined) are left out; 0 is kept.
function cardFields(pairs) {
  return pairs.filter(([, v]) => v !== "" && v !== null && v !== undefined).map(([k, v]) => [k, String(v)]);
}

// "20 → 12" ; with a note when the row is hidden or new.
function fromTo(before, after, extra) {
  return `${before} → ${after}${extra ? ` (${extra})` : ""}`;
}

const CARD_TONES = {
  error: "border-red-500/70 bg-red-950/30",
  warn: "border-amber-500/70 bg-amber-950/20",
  info: "border-sky-500/60 bg-sky-950/20",
  ok: "border-slate-700 bg-slate-950",
};

// { title, badge, tone, fields: [[label, value]], errors: [text] } -> DOM element
function makeCard(c) {
  const el = (tag, cls, txt) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  };
  const card = el("div", `border rounded-xl p-3 space-y-2 ${CARD_TONES[c.tone] || CARD_TONES.ok}`);
  const head = el("div", "flex flex-wrap items-baseline justify-between gap-2");
  head.appendChild(el("div", "font-mono font-black text-base text-white break-all", c.title));
  if (c.badge) head.appendChild(el("span", "text-[11px] font-black uppercase tracking-wide px-2 py-0.5 rounded-full bg-slate-800 text-slate-100", c.badge));
  card.appendChild(head);
  const fields = cardFields(c.fields || []);
  if (fields.length) {
    const grid = el("dl", "grid grid-cols-2 gap-x-3 gap-y-1 text-sm");
    fields.forEach(([k, v]) => {
      grid.appendChild(el("dt", "text-slate-400", k));
      grid.appendChild(el("dd", "text-right font-semibold text-slate-100 break-words", v));
    });
    card.appendChild(grid);
  }
  (c.errors || []).forEach(t => card.appendChild(el("div", "text-sm font-semibold text-red-300", t)));
  return card;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { cardFields, fromTo, CARD_TONES };
} else {
  window.PreviewCards = { makeCard, cardFields, fromTo };
}
