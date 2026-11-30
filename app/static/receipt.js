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

load();
