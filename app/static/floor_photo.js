// Floor app, Add box -> contents form: the "Photo" button (top right of each Style / Color block).
// Tap -> the phone camera takes ONE photo of the carton -> the camera closes -> the photo is shrunk here and sent to
// POST /api/floor/photo-style (the server asks Claude; the key never comes to the browser) -> only the Style and Color
// fields are filled. Sizes and pcs stay as typed. Nothing is saved until the worker taps Save (floor_tasks.js).
// A value that is not one of ours shows its field yellow: "not one of your styles - check". The photo is not stored.

const PHOTO_UNAVAILABLE = "Photo not available - type style and color";
const PHOTO_NOT_OURS = "not one of your styles - check";
const PHOTO_MAX_SIDE = 1568;             // long side in px; enough to read a carton label, small to upload
const PHOTO_WAIT_MS = 15000;             // server gives Claude 10 s; this covers the upload too

// Shrink (w, h) so the long side is at most max -> { w, h } (never enlarged).
function photoSize(w, h, max) {
  const m = max || PHOTO_MAX_SIDE;
  const s = Math.min(1, m / Math.max(w || 1, h || 1));
  return { w: Math.max(1, Math.round((w || 1) * s)), h: Math.max(1, Math.round((h || 1) * s)) };
}

// The server answer -> what to put in the form.
// { ok, style, color, warn: { style: "VALUE" | undefined, color: ... }, message }
// warn holds the value that is not one of ours; the field is yellow only while it still holds that value.
function photoFill(data) {
  if (!data || !data.available) return { ok: false, message: PHOTO_UNAVAILABLE };
  const style = String(data.style || "").trim().toUpperCase();
  const color = String(data.color || "").trim().toUpperCase();
  if (!style && !color) return { ok: false, message: PHOTO_UNAVAILABLE };
  const warn = {};
  if (style && !data.style_known) warn.style = style;
  if (color && !data.color_known) warn.color = color;
  return { ok: true, style, color, warn, message: "" };
}

// Is this field still showing the value we warned about?
function photoWarned(warn, field, value) {
  return !!(warn && warn[field] && String(value || "").trim().toUpperCase() === warn[field]);
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { photoSize, photoFill, photoWarned, PHOTO_UNAVAILABLE, PHOTO_NOT_OURS, PHOTO_MAX_SIDE };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined") {
  window.FloorPhoto = (function () {
    let busy = false;

    function pickPhoto() {
      return new Promise(resolve => {
        const input = document.createElement("input");
        input.type = "file";
        input.accept = "image/*";
        input.setAttribute("capture", "environment");          // back camera; the camera app closes after one photo
        input.style.display = "none";
        let done = false;
        const finish = file => {
          if (done) return;
          done = true;
          input.blur();
          input.remove();
          if (document.activeElement && document.activeElement.blur) document.activeElement.blur();   // trigger free again
          resolve(file || null);
        };
        input.addEventListener("change", () => finish(input.files && input.files[0]));
        input.addEventListener("cancel", () => finish(null));
        document.body.appendChild(input);
        input.click();
      });
    }

    function loadImage(file) {
      return new Promise((resolve, reject) => {
        const url = URL.createObjectURL(file);
        const img = new Image();
        img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
        img.onerror = () => { URL.revokeObjectURL(url); reject(new Error("not an image")); };
        img.src = url;
      });
    }

    // The photo -> base64 JPEG, long side at most PHOTO_MAX_SIDE. Only kept in memory for this one request.
    async function shrink(file) {
      const img = await loadImage(file);
      const size = photoSize(img.naturalWidth, img.naturalHeight);
      const canvas = document.createElement("canvas");
      canvas.width = size.w;
      canvas.height = size.h;
      canvas.getContext("2d").drawImage(img, 0, 0, size.w, size.h);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.85);
      return dataUrl.slice(dataUrl.indexOf(",") + 1);
    }

    async function ask(image) {
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), PHOTO_WAIT_MS);
      try {
        const res = await fetch("/api/floor/photo-style", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ image, media_type: "image/jpeg" }),
          signal: ctl.signal,
        });
        if (res.status === 401 && window.FloorSignIn) { window.FloorSignIn.required(); return null; }
        if (window.FloorSignIn) window.FloorSignIn.active();
        return res.ok ? await res.json() : null;
      } finally {
        clearTimeout(timer);
      }
    }

    // Take one photo and read it. onBusy(true/false) while it runs; resolves photoFill(...) or null (no photo taken).
    async function take(onBusy) {
      if (busy) return null;
      const file = await pickPhoto();
      if (!file) return null;
      busy = true;
      if (onBusy) onBusy(true);
      try {
        return photoFill(await ask(await shrink(file)));
      } catch (e) {
        return photoFill(null);
      } finally {
        busy = false;
        if (onBusy) onBusy(false);
      }
    }

    return { take };
  })();
}
