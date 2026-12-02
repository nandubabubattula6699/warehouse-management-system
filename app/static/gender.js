// Allbirds gender: recount gender map -> preview (read only) -> apply exactly that preview.
// Every value from the file is shown with textContent (never innerHTML), so a cell can't inject markup.

let fileData = null;      // { filename, data_base64 }
let lastPlanHash = null;  // apply only what was previewed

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

function countBox(label, n, cls) {
  const d = el("div", "rounded-xl border border-slate-800 p-3 " + (cls || ""));
  d.appendChild(el("div", "text-2xl font-black", n));
  d.appendChild(el("div", "text-[10px] uppercase text-slate-400", label));
  return d;
}

function renderPreview(p) {
  document.getElementById("previewSection").hidden = false;
  const counts = document.getElementById("counts");
  counts.textContent = "";
  counts.appendChild(countBox("lines in the map", p.map_lines));
  counts.appendChild(countBox("to set: Men", p.men, "text-sky-300"));
  counts.appendChild(countBox("to set: Women", p.women, "text-pink-300"));
  counts.appendChild(countBox("already set", p.already_set));
  counts.appendChild(countBox("empty in the map (left alone)", p.empty_in_map, "text-slate-400"));
  counts.appendChild(countBox("skipped", p.skipped.length, p.skipped.length ? "text-red-300" : ""));

  const problems = document.getElementById("problems");
  problems.textContent = "";
  if (p.skipped.length) {
    const wrap = el("div", "rounded-xl border border-red-500/50 text-red-200 p-3");
    wrap.appendChild(el("div", "font-bold mb-1", `Skipped: not changed, check these by hand (${p.skipped.length})`));
    const ul = el("ul", "list-disc pl-5 space-y-0.5 max-h-64 overflow-y-auto");
    p.skipped.forEach(s => ul.appendChild(el("li", "", `row ${s.row_id}${s.style ? " (" + s.style + " size " + s.size + ")" : ""}: ${s.why}`)));
    wrap.appendChild(ul);
    problems.appendChild(wrap);
  }

  const sample = document.getElementById("sample");
  sample.textContent = p.sample.length
    ? "First rows to set: " + p.sample.map(r => `${r.row_id} ${r.style} ${r.size} → ${r.gender === "MEN" ? "Men" : "Women"}`).join(", ") +
      (p.will_set > p.sample.length ? " …" : "")
    : "";

  lastPlanHash = p.can_apply ? p.plan_hash : null;
  document.getElementById("applyBtn").disabled = !p.can_apply;
  document.getElementById("applyHint").textContent = p.can_apply
    ? `Sets ${p.will_set} rows in one step (skipped lines are not changed). Each row gets a recorded GENDER_SET movement with your name.`
    : "Nothing to set.";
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
  document.getElementById("previewSection").hidden = true;
  document.getElementById("applyBtn").disabled = true;
  document.getElementById("previewBtn").disabled = !f;
  if (!f) return;
  const reader = new FileReader();
  reader.onload = () => { fileData = { filename: f.name, data_base64: String(reader.result) }; };
  reader.readAsDataURL(f);
});

document.getElementById("previewBtn").addEventListener("click", async () => {
  if (!fileData) { showToast("Choose the map first", "error"); return; }
  const { res, data } = await post("/api/gender-import/preview", fileData);
  if (!res.ok) { showToast(data.detail || "Preview failed", "error"); return; }
  renderPreview(data);
});

document.getElementById("applyBtn").addEventListener("click", async () => {
  if (!fileData || !lastPlanHash) return;
  if (!confirm("Set gender on exactly the previewed rows? Each change is recorded with your name.")) return;
  const btn = document.getElementById("applyBtn");
  btn.disabled = true;
  const { res, data } = await post("/api/gender-import/apply", { ...fileData, plan_hash: lastPlanHash });
  if (!res.ok) { showToast(data.detail || "Apply failed: nothing was changed", "error"); btn.disabled = false; return; }
  lastPlanHash = null;
  document.getElementById("applyHint").textContent =
    `Done: ${data.set} rows set (${data.men} Men, ${data.women} Women). ${data.skipped} skipped, ${data.empty_in_map} left empty.`;
  showToast(`Gender set on ${data.set} rows`, "success");
});
