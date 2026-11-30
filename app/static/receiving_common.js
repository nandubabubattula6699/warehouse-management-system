// Shared helpers for the receiving pages (LPN, receipts, box scan, put-away). Values are shown with textContent only.

function el(tag, cls, txt) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (txt !== undefined && txt !== null) e.textContent = String(txt);
  return e;
}

function showToast(msg, kind) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.className = "fixed bottom-4 right-4 max-w-md px-4 py-3 rounded-xl text-sm font-semibold shadow-xl z-50 " +
    (kind === "error" ? "bg-red-600 text-white" : "bg-emerald-500 text-slate-950");
  t.hidden = false;
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => { t.hidden = true; }, 6000);
}

async function getJson(url) {
  const res = await fetch(url);
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  return { res, data };
}

async function postJson(url, body) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  let data = {};
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  return { res, data };
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result));
    r.onerror = reject;
    r.readAsDataURL(file);
  });
}

// Decode a QR code from a photo (iPad / phone camera) with jsQR. Returns the text or null.
async function decodeQrFromFile(file) {
  if (typeof jsQR !== "function") return null;
  const url = URL.createObjectURL(file);
  try {
    const img = await new Promise((resolve, reject) => {
      const i = new Image();
      i.onload = () => resolve(i);
      i.onerror = reject;
      i.src = url;
    });
    const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(img.width * scale);
    canvas.height = Math.round(img.height * scale);
    const ctx = canvas.getContext("2d");
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height);
    const hit = jsQR(pixels.data, canvas.width, canvas.height);
    return hit ? hit.data : null;
  } finally {
    URL.revokeObjectURL(url);
  }
}

// A scan box: Bluetooth scanners type the code + Enter; the camera button reads a QR from a photo.
function wireScanBox(inputId, cameraInputId, onCode) {
  const input = document.getElementById(inputId);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const v = input.value.trim();
      input.value = "";
      if (v) onCode(v);
    }
  });
  if (cameraInputId) {
    document.getElementById(cameraInputId).addEventListener("change", async (e) => {
      const f = e.target.files[0];
      e.target.value = "";
      if (!f) return;
      const v = await decodeQrFromFile(f);
      if (v) onCode(v); else showToast("No QR code found in the photo. Try again closer, or type the number.", "error");
    });
  }
}
