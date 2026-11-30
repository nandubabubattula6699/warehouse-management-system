// One receipt: packing list / BOL, box scan, boxes, compare, finish, report, approve.
const RECEIPT_ID = parseInt(window.location.pathname.split("/").pop(), 10);
let receipt = null;

function table(headers, rows, numericFrom) {
  const t = el("table", "w-full text-xs");
  const thead = el("thead", "text-slate-400 uppercase");
  const hr = el("tr");
  headers.forEach((h, i) => hr.appendChild(el("th", (i >= numericFrom ? "text-right" : "text-left") + " py-1 pr-3", h)));
  thead.appendChild(hr);
  t.appendChild(thead);
  const tb = el("tbody");
  rows.forEach(r => {
    const tr = el("tr", "border-t border-slate-800" + (r.cls ? " " + r.cls : ""));
    r.cells.forEach((v, i) => tr.appendChild(el("td", (i >= numericFrom ? "text-right" : "") + " py-1 pr-3", v)));
    tb.appendChild(tr);
  });
  t.appendChild(tb);
  return t;
}

function renderFiles() {
  const files = document.getElementById("files");
  files.textContent = "";
  receipt.files.forEach(f => {
    const a = el("a", "block underline text-sky-300", `${f.kind === "BOL" ? "BOL" : "Packing list"}: ${f.filename} · ${f.uploaded_by || ""}`);
    a.href = `/api/receipts/${RECEIPT_ID}/files/${f.id}`;
    files.appendChild(a);
  });
  const exp = document.getElementById("expected");
  exp.textContent = "";
  if (receipt.expected.length) {
    exp.appendChild(el("div", "text-xs text-slate-300 my-2", `Packing list: ${receipt.expected.length} line(s), ${receipt.expected_pieces} pcs`));
    exp.appendChild(table(["Style", "Color", "Size", "Qty"], receipt.expected.map(e => ({ cells: [e.style, e.color, e.size, e.qty] })), 3));
  }
}

function renderHeader() {
  document.getElementById("title").textContent = `PO ${receipt.po_number}`;
  document.getElementById("subtitle").textContent =
    `Receipt #${receipt.id} · ${receipt.receipt_date} · ${receipt.status} · started by ${receipt.created_by || ""}`;
  document.getElementById("uploads").hidden = receipt.status !== "OPEN";
}

function render() {
  renderHeader();
  renderFiles();
  if (typeof renderBoxes === "function") renderBoxes();
  if (typeof renderCompare === "function") renderCompare();
}

async function load() {
  const { res, data } = await getJson(`/api/receipts/${RECEIPT_ID}`);
  if (!res.ok) { showToast(data.detail || "Receipt not found", "error"); return; }
  receipt = data;
  render();
}

async function uploadFile(kind, file) {
  if (!file) return;
  const body = { kind, filename: file.name, content_type: file.type || null, data_base64: await readFileAsDataUrl(file) };
  const { res, data } = await postJson(`/api/receipts/${RECEIPT_ID}/files`, body);
  if (!res.ok) { showToast(data.detail || "Upload failed", "error"); return; }
  showToast(kind === "BOL" ? `BOL saved: ${data.filename}` :
    `Packing list read: ${data.lines} line(s), ${data.pieces} pcs (header row ${data.header_row}, ${data.skipped_rows} row(s) skipped)`, "success");
  load();
}

document.getElementById("plFile").addEventListener("change", (e) => { uploadFile("PACKING_LIST", e.target.files[0]); e.target.value = ""; });
document.getElementById("bolFile").addEventListener("change", (e) => { uploadFile("BOL", e.target.files[0]); e.target.value = ""; });

// ---------------------------------------------------------------- 3. Box scan: LPN -> photo or manual -> rows -> confirm
let box = null;   // { lpn, method, image_data, vision_result }

function showStep(name) {
  ["scanStep", "methodStep", "linesStep"].forEach(id => { document.getElementById(id).hidden = id !== name; });
  if (name === "scanStep") document.getElementById("lpnInput").focus();
}

function lineRow(v) {
  const row = el("div", "grid grid-cols-12 gap-2 items-center bg-slate-950 border border-slate-800 rounded-xl p-2 line-row");
  [["style", "Style", "col-span-12 sm:col-span-4"], ["color", "Color", "col-span-5 sm:col-span-3"],
   ["size", "Size", "col-span-3 sm:col-span-2"]].forEach(([k, ph, cls]) => {
    const i = el("input", `${cls} bg-slate-900 border border-slate-700 rounded-lg px-2 py-3 text-base uppercase line-${k}`);
    i.placeholder = ph;
    i.value = (v && v[k]) || "";
    row.appendChild(i);
  });
  const q = el("input", "col-span-3 sm:col-span-2 bg-slate-900 border border-slate-700 rounded-lg px-2 py-3 text-base text-right line-qty");
  q.placeholder = "Qty";
  q.inputMode = "numeric";
  q.value = (v && v.qty) || "";
  row.appendChild(q);
  const rm = el("button", "col-span-1 text-red-300 text-xl font-black", "×");
  rm.type = "button";
  rm.title = "Remove this row";
  rm.addEventListener("click", () => row.remove());
  row.appendChild(rm);
  return row;
}

function openLines(rows, note) {
  document.getElementById("linesLpn").textContent = box.lpn;
  document.getElementById("photoNote").textContent = note || "";
  const prev = document.getElementById("photoPreview");
  prev.hidden = !box.image_data;
  if (box.image_data) prev.src = box.image_data;
  const holder = document.getElementById("lineRows");
  holder.textContent = "";
  (rows && rows.length ? rows : [{}]).forEach(r => holder.appendChild(lineRow(r)));
  showStep("linesStep");
}

// Shrink a camera photo before upload (iPad photos are several MB): longest side 2000 px, JPEG.
async function photoDataUrl(file) {
  const raw = await readFileAsDataUrl(file);
  const img = await new Promise((resolve, reject) => { const i = new Image(); i.onload = () => resolve(i); i.onerror = reject; i.src = raw; });
  const scale = Math.min(1, 2000 / Math.max(img.width, img.height));
  if (scale === 1 && file.size < 1500000) return raw;
  const c = document.createElement("canvas");
  c.width = Math.round(img.width * scale);
  c.height = Math.round(img.height * scale);
  c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
  return c.toDataURL("image/jpeg", 0.85);
}

async function onLpn(raw) {
  const { res, data } = await getJson(`/api/lpn/${encodeURIComponent(raw.trim())}`);
  if (!res.ok) { showToast(data.detail || "Not a usable box label", "error"); return; }
  box = { lpn: data.code, method: null, image_data: null, vision_result: null };
  document.getElementById("currentLpn").textContent = data.code;
  showStep("methodStep");
}

wireScanBox("lpnInput", "lpnScanBtn", onLpn, acceptLpn, "Scan the box label (LPN)",
            "That is not a box label (LPN). Point at the box label.");

document.getElementById("boxPhoto").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f || !box) return;
  box.method = "PHOTO";
  box.image_data = await photoDataUrl(f);
  showToast("Reading the photo…", "success");
  const { res, data } = await postJson(`/api/receipts/${RECEIPT_ID}/photo-read`, { image_data: box.image_data });
  if (res.ok) {
    box.vision_result = data.result;
    openLines(data.rows, "Filled from the photo: check every row.");
  } else {
    openLines([], (data.detail || "The photo reader failed.") + " The photo is kept with the box.");
  }
});

document.getElementById("manualBtn").addEventListener("click", () => {
  if (!box) return;
  box.method = "MANUAL";
  box.image_data = null;
  box.vision_result = null;
  openLines([], "");
});

document.getElementById("addLineBtn").addEventListener("click", () => document.getElementById("lineRows").appendChild(lineRow({})));
["cancelBoxBtn", "cancelLinesBtn"].forEach(id => document.getElementById(id).addEventListener("click", () => { box = null; showStep("scanStep"); }));

document.getElementById("confirmBoxBtn").addEventListener("click", async () => {
  if (!box) return;
  const lines = [...document.querySelectorAll("#lineRows .line-row")].map(r => ({
    style: r.querySelector(".line-style").value, color: r.querySelector(".line-color").value,
    size: r.querySelector(".line-size").value, qty: r.querySelector(".line-qty").value,
  }));
  if (box.editId) {
    const r = await fetch(`/api/receipts/${RECEIPT_ID}/boxes/${box.editId}`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lines }) });
    let d = {};
    try { d = await r.json(); } catch (e) { /* non-JSON */ }
    if (!r.ok) { showToast(d.detail || "Box not changed", "error"); return; }
    showToast(`${box.lpn} changed: ${d.lines.length} row(s), ${d.pieces} pcs`, "success");
    box = null;
    showStep("scanStep");
    load();
    return;
  }
  const body = { lpn: box.lpn, method: box.method, lines, image_data: box.image_data, vision_result: box.vision_result };
  const { res, data } = await postJson(`/api/receipts/${RECEIPT_ID}/boxes`, body);
  if (!res.ok) { showToast(data.detail || "Box not saved", "error"); return; }
  showToast(`${data.lpn} saved: ${data.lines.length} row(s), ${data.pieces} pcs. Ready for the next box.`, "success");
  box = null;
  showStep("scanStep");
  load();
});

// ---------------------------------------------------------------- 4. Compare, finish, report
let comparison = null;

async function renderCompare() {
  const { res, data } = await getJson(`/api/receipts/${RECEIPT_ID}/compare`);
  if (!res.ok) return;
  comparison = data;
  const holder = document.getElementById("compare");
  holder.textContent = "";
  holder.appendChild(el("div", "text-xs mb-2 " + (data.balanced ? "text-emerald-300" : "text-amber-300"),
    (data.has_packing_list ? "" : "No packing list uploaded: every received line counts as a difference. ") +
    `Expected ${data.expected_total} · received ${data.received_total} · ` +
    (data.balanced ? "no differences" : `${data.differences.length} line(s) differ`)));
  if (data.lines.length) {
    holder.appendChild(table(["Style", "Color", "Size", "Expected", "Received", "Diff"],
      data.lines.map(x => ({ cells: [x.style, x.color, x.size, x.expected, x.received, x.difference > 0 ? `+${x.difference}` : x.difference],
                             cls: x.difference ? "text-amber-200" : "" })), 3));
  }
  document.getElementById("finishBtn").hidden = !(receipt.status === "OPEN" && receipt.box_count > 0);
  const rep = document.getElementById("reportLink");
  rep.hidden = receipt.box_count === 0;
  rep.href = `/api/receipts/${RECEIPT_ID}/report.xlsx`;
  if (typeof renderApprove === "function") renderApprove();
}

document.getElementById("finishBtn").addEventListener("click", async () => {
  const msg = comparison && !comparison.balanced
    ? `${comparison.differences.length} line(s) differ from the packing list. A supervisor will review them.\n\nFinish receiving PO ${receipt.po_number}? No more boxes can be added.`
    : `Finish receiving PO ${receipt.po_number}? No more boxes can be added.`;
  if (!confirm(msg)) return;
  const { res, data } = await postJson(`/api/receipts/${RECEIPT_ID}/finish`, {});
  if (!res.ok) { showToast(data.detail || "Not finished", "error"); return; }
  showToast("Receiving finished. Waiting for supervisor approval.", "success");
  load();
});

// ---------------------------------------------------------------- 5. Approve (supervisor)
let myRole = null;
getJson("/api/auth/me").then(({ res, data }) => { if (res.ok) { myRole = (data.user.role || "").toUpperCase(); if (receipt) renderApprove(); } });

function renderApprove() {
  const box = document.getElementById("approveBox");
  box.hidden = !(receipt.status === "FINISHED" && (myRole === "ADMIN" || myRole === "MANAGER"));
  if (box.hidden || !comparison) return;
  document.getElementById("approveDiffNote").textContent = comparison.balanced
    ? "Everything matches the packing list."
    : `${comparison.differences.length} line(s) differ from the packing list. Approving means accepting them: write why below.`;
}

document.getElementById("approveBtn").addEventListener("click", async () => {
  const note = document.getElementById("approveNote").value.trim();
  const diffs = comparison && !comparison.balanced;
  if (diffs && !note) { showToast("Write a note explaining the differences first", "error"); return; }
  const q = diffs
    ? `Accept ${comparison.differences.length} difference(s) and approve PO ${receipt.po_number}?\n\n${comparison.received_total} pcs go into stock at R-RECV.`
    : `Approve PO ${receipt.po_number}?\n\n${comparison ? comparison.received_total : ""} pcs go into stock at R-RECV.`;
  if (!confirm(q)) return;
  const { res, data } = await postJson(`/api/receipts/${RECEIPT_ID}/approve`, { accept_differences: !!diffs, note });
  if (!res.ok) { showToast(data.detail || "Not approved", "error"); return; }
  showToast(`Approved: ${data.approved.pieces} pcs added at R-RECV. Next: put-away.`, "success");
  load();
});

function renderBoxes() {
  document.getElementById("scanSection").hidden = receipt.status !== "OPEN";
  document.getElementById("boxTotals").textContent = `· ${receipt.box_count} box(es), ${receipt.received_pieces} pcs`;
  const holder = document.getElementById("boxes");
  holder.textContent = "";
  if (!receipt.boxes.length) { holder.appendChild(el("div", "text-xs text-slate-400", "No boxes yet.")); return; }
  [...receipt.boxes].reverse().forEach(b => {
    const card = el("div", "bg-slate-950 border border-slate-800 rounded-xl p-3 space-y-1");
    const top = el("div", "flex flex-wrap items-center justify-between gap-2");
    top.appendChild(el("span", "font-mono font-black text-white", b.lpn));
    top.appendChild(el("span", "text-xs text-slate-400",
      `${b.entry_method === "PHOTO" ? "photo" : "manual"} · ${b.confirmed_by || ""} · ${b.pieces} pcs` +
      (b.putaway_location ? ` · put away at ${b.putaway_location}` : "")));
    card.appendChild(top);
    b.lines.forEach(l => card.appendChild(el("div", "text-xs text-slate-300", `${l.style} · ${l.color} · ${l.size} · ${l.qty}`)));
    const actions = el("div", "flex flex-wrap gap-3 pt-1");
    if (b.has_photo) {
      const a = el("a", "text-xs underline text-sky-300", "Photo");
      a.href = `/api/receipts/${RECEIPT_ID}/boxes/${b.id}/photo`;
      a.target = "_blank";
      actions.appendChild(a);
    }
    if (receipt.status === "OPEN") {
      const ed = el("button", "text-xs underline text-amber-300", "Edit rows");
      ed.type = "button";
      ed.addEventListener("click", () => {
        box = { lpn: b.lpn, method: b.entry_method, image_data: null, vision_result: null, editId: b.id };
        openLines(b.lines, "Editing a confirmed box: the old rows stay on record.");
        document.getElementById("scanSection").scrollIntoView({ behavior: "smooth" });
      });
      actions.appendChild(ed);
      const rm = el("button", "text-xs underline text-red-300", "Remove box");
      rm.type = "button";
      rm.addEventListener("click", async () => {
        const reason = prompt(`Remove box ${b.lpn} from this receipt?\n\nIt stays on record as removed and the label ${b.lpn} can be used again.\nReason (optional):`, "");
        if (reason === null) return;
        const { res, data } = await postJson(`/api/receipts/${RECEIPT_ID}/boxes/${b.id}/remove`, { reason });
        if (!res.ok) { showToast(data.detail || "Not removed", "error"); return; }
        showToast(`${data.lpn} removed; the label can be used again`, "success");
        load();
      });
      actions.appendChild(rm);
    }
    if (actions.childNodes.length) card.appendChild(actions);
    holder.appendChild(card);
  });
}

load();
