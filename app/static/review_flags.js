// Office Dashboard: "Needs review" (floor app F4, migration 0012). Big recount differences and big take outs from the
// floor app are already applied; a manager or admin checks them and taps "Reviewed" (recorded with who / when / note,
// never deleted). Everyone logged in can see the list; the server lets only ADMIN / MANAGER mark it reviewed.
// Values are shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/review_flags.test.js)
function reviewFlagTitle(f) {
  if (f.kind === "RECOUNT") return `Recount ${f.spot}: expected ${f.expected} pcs, counted ${f.counted} (differences ${f.difference} pcs)`;
  return `Take out ${f.spot}: ${f.expected - f.counted} pcs taken (${f.expected} → ${f.counted})`;
}

function reviewFlagLines(f) {
  return (f.lines || []).map(l => {
    if (l.missing) return `Box ${l.box} not seen (now MISSING, ${l.pieces} pcs)`;
    if (f.kind === "RECOUNT") return `${l.style} ${l.color} ${l.size}: expected ${l.expected}, counted ${l.counted} (${l.diff > 0 ? "+" : ""}${l.diff})`;
    return `${l.box}: ${l.style} ${l.color} ${l.size} ${l.qty} pcs · ${l.reason}${l.order ? ` · order ${l.order}` : ""}`;
  });
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { reviewFlagTitle, reviewFlagLines };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("reviewFlagsPanel")) {
  (function () {
    const $ = id => document.getElementById(id);
    let canReview = false;

    function el(tag, cls, txt) {
      const e = document.createElement(tag);
      if (cls) e.className = cls;
      if (txt !== undefined && txt !== null) e.textContent = String(txt);
      return e;
    }

    function when(iso) {
      const d = new Date(iso);
      return isNaN(d) ? String(iso || "") : d.toLocaleString([], { dateStyle: "short", timeStyle: "short" });
    }

    async function markReviewed(f, note, btn) {
      btn.disabled = true;
      const res = await fetch(`/api/review-flags/${encodeURIComponent(f.id)}/reviewed`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ note: note || null }),
      });
      if (!res.ok) {
        let msg = `Could not mark it reviewed (HTTP ${res.status}).`;
        try { const d = await res.json(); if (typeof d.detail === "string") msg = d.detail; } catch (e) { /* not JSON */ }
        window.alert(msg);
        btn.disabled = false;
      }
      load();
    }

    function render(data) {
      const panel = $("reviewFlagsPanel"), list = $("reviewFlagsList");
      list.textContent = "";
      panel.style.display = data.count ? "" : "none";
      $("reviewFlagsCount").textContent = data.count ? `(${data.count})` : "";
      data.flags.forEach(f => {
        const li = el("li", "px-3.5 py-2 text-xs text-[#173456] flex flex-wrap items-start gap-3");
        const info = el("div", "flex-1 min-w-[16rem]");
        info.appendChild(el("div", "font-bold", reviewFlagTitle(f)));
        info.appendChild(el("div", "text-[#475569]", `${f.by || "?"} · ${when(f.at)}`));
        const ul = el("ul", "font-mono text-[11px] text-[#334155] mt-1");
        reviewFlagLines(f).forEach(t => ul.appendChild(el("li", "", t)));
        info.appendChild(ul);
        li.appendChild(info);
        if (canReview) {
          const note = el("input", "border border-amber-300 rounded px-2 py-1 text-xs w-40");
          note.placeholder = "Note (optional)";
          note.maxLength = 500;
          note.setAttribute("aria-label", "Review note");
          const btn = el("button", "bg-amber-600 hover:bg-amber-700 text-white font-bold px-3 py-1 rounded text-xs", "Reviewed");
          btn.type = "button";
          btn.addEventListener("click", () => markReviewed(f, note.value.trim(), btn));
          li.append(note, btn);
        }
        list.appendChild(li);
      });
    }

    async function load() {
      try {
        const res = await fetch("/api/review-flags");
        if (res.ok) render(await res.json());
      } catch (e) { /* the dashboard works without it */ }
    }

    (async () => {
      try {
        const me = await fetch("/api/auth/me");
        if (me.ok) {
          const role = ((await me.json()).user.role || "").toUpperCase();
          canReview = role === "ADMIN" || role === "MANAGER";
        }
      } catch (e) { /* read only */ }
      load();
    })();
  })();
}
