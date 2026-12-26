// Floor app (/floor), F5: worker sign-in. Scan a badge, or tap your name + 4-digit PIN; an admin sets each phone up once.
// Server: app/floor_auth.py. The badge code is only ever sent in a POST body, never in a URL and never shown.
// The sign-in screen covers the page: after 30 min idle the same worker goes on with the same list; another worker
// starts with a clean page. Uses scanner.js (loaded first). Values are shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/floor_signin.test.js)
const HEARTBEAT_MS = 60000;

// Idle long enough to be signed out? idleMinutes null = an office login (no idle limit).
function idleExpired(lastActivity, now, idleMinutes) {
  return !!idleMinutes && now - lastActivity >= idleMinutes * 60000;
}

// Tapping without any request to the server for a minute (e.g. typing a long recount): tell it we are still here.
function heartbeatDue(lastServer, now, idleMinutes) {
  return !!idleMinutes && now - lastServer >= HEARTBEAT_MS;
}

// PIN pad: "0".."9" adds a digit (4 at most), "back" removes one, "clear" empties.
function pinPress(pin, key) {
  if (key === "clear") return "";
  if (key === "back") return pin.slice(0, -1);
  return /^[0-9]$/.test(key) && pin.length < 4 ? pin + key : pin;
}

// Keys on the PIN pad: a digit counts only when everything typed so far is digits. A Bluetooth badge scan ("W" + 20 digits)
// must never be tried as a PIN.
function pinKeyAllowed(typed) { return /^[0-9]+$/.test(typed); }

// Who signs in: "first" (page just opened), "same" (keep the list on screen) or "other" (start clean).
function workerChange(previousId, nextId) {
  if (previousId === null || previousId === undefined) return "first";
  return previousId === nextId ? "same" : "other";
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { idleExpired, heartbeatDue, pinPress, pinKeyAllowed, workerChange, HEARTBEAT_MS };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("signInScreen")) {
  window.FloorSignIn = (function () {
    const $ = id => document.getElementById(id);
    const WORKER_KEY = "floorWorkerId", LAST_BOX = "floorLastBox";
    const BIG = "bg-orange-500 active:bg-orange-600 text-slate-950";
    const PLAIN = "bg-slate-800 border border-slate-700 text-slate-100";
    let worker = null;            // { id, name, idle } of the last sign-in on this page
    let open = true, busy = false, onKey = null;
    let stage = null;             // what the sign-in screen shows: "choose", "pin", "setup" (a trigger scan is not used there)
    let leaving = null;           // a sign-out still on its way: the next sign-in waits for it
    let lastActivity = Date.now(), lastServer = Date.now();

    function el(tag, cls, txt) {
      const e = document.createElement(tag);
      if (cls) e.className = cls;
      if (txt !== undefined && txt !== null) e.textContent = String(txt);
      return e;
    }

    function button(label, cls, onClick) {
      const b = el("button", "tap rounded-2xl font-black text-lg px-4 " + cls, label);
      b.type = "button";
      b.addEventListener("click", onClick);
      return b;
    }

    async function request(url, body) {
      const opts = { headers: { Accept: "application/json" }, cache: "no-store" };
      if (body !== undefined) {
        opts.method = "POST";
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      const res = await fetch(url, opts);
      let data = null;
      try { data = await res.json(); } catch (e) { /* not JSON */ }
      const text = data && typeof data.detail === "string" ? data.detail : `Something went wrong (HTTP ${res.status}). Try again.`;
      return { status: res.status, ok: res.ok, data, text };
    }

    // ------------------------------------------------ the screen
    function draw(message, tone) {
      const body = $("signInBody");
      body.textContent = "";
      onKey = null;
      stage = null;
      if (message) {
        const cls = tone === "ok" ? "border-emerald-500 text-emerald-200" : tone === "info" ? "border-slate-600 text-slate-200" : "border-red-500 text-red-200";
        const box = el("div", "rounded-2xl bg-slate-800 border-2 p-4 text-base font-semibold " + cls, message);
        box.setAttribute("role", "alert");
        body.appendChild(box);
      }
      return body;
    }

    function officeLink() {
      const a = el("a", "tap flex items-center justify-center text-sm text-slate-400 underline", "Office login (username and password)");
      a.href = "/login?next=/floor";
      return a;
    }

    function setOpen(on) {
      open = on;
      $("signInScreen").style.display = on ? "" : "none";
      if (on) $("signInScreen").scrollTop = 0;
    }

    // Signed out (timeout, logout, revoked, or nobody yet): cover the page and offer the ways to sign in.
    function required(message) {
      if (open) return;                                  // already there: keep a PIN being typed
      if (window.Scanner) window.Scanner.close();
      setOpen(true);
      options(message, "info");
    }

    async function options(message, tone) {
      const wait = draw(message, tone);
      wait.appendChild(el("div", "text-center text-slate-400", "One moment…"));
      let r;
      try { r = await request("/api/floor/sign-in/options"); } catch (e) { r = null; }
      if (!open) return;
      if (!r || !r.ok) {
        draw("No connection. Check the Wi-Fi, then try again.").appendChild(button("Try again", "w-full " + BIG, () => options()));
        return;
      }
      if (!r.data.device) { setup(message, tone); return; }
      choose(r.data, message, tone);
    }

    function choose(data, message, tone) {
      $("signInPhone").textContent = data.device.name;
      const body = draw(message, tone);
      stage = "choose";
      if (hardwareMode()) {         // built-in scanner: no camera, the trigger reads the badge (floor_hardware.js)
        const ready = el("div", "w-full rounded-2xl border-2 border-orange-500 bg-black py-8 px-4 text-center space-y-1");
        ready.id = "signInReady";
        ready.appendChild(el("div", "text-2xl font-black text-orange-400", "Ready - press trigger"));
        ready.appendChild(el("div", "text-sm text-slate-300", "Scan your badge with the built-in scanner."));
        body.appendChild(ready);
      } else {
        const scan = button("Scan your badge", "w-full py-8 text-2xl " + BIG, scanBadge);
        scan.id = "signInScanBtn";
        body.appendChild(scan);
      }
      if (data.workers.length) {
        body.appendChild(el("div", "text-center text-sm text-slate-400", "or tap your name and enter your PIN"));
        const grid = el("div", "grid grid-cols-2 gap-3");
        grid.id = "signInNames";
        data.workers.forEach(w => grid.appendChild(button(w.name, "break-words " + PLAIN, () => pinPad(data, w))));
        body.appendChild(grid);
      }
      body.appendChild(officeLink());
    }

    function scanBadge() {
      window.Scanner.open({ title: "Scan your badge", accept: acceptBadge, onResult: code => badge(code) });
    }

    async function send(url, payload, onRefused) {
      if (busy) return;
      busy = true;
      let r;
      if (leaving) { await leaving; leaving = null; }
      try { r = await request(url, payload); } catch (e) { r = { ok: false, text: "No connection. Check the Wi-Fi, then try again." }; }
      busy = false;
      if (r.ok) signedIn({ id: r.data.user.id, name: r.data.user.name, idle: r.data.idle_minutes });
      else onRefused(r);
    }

    function badge(code) {
      draw("Checking your badge…", "info");
      send("/api/floor/sign-in/badge", { code }, r => options(r.text));
    }

    function pinPad(data, who, message) {
      let pin = "";
      const body = draw(message);
      stage = "pin";
      body.appendChild(el("div", "text-center text-2xl font-black", who.name));
      const dots = el("div", "text-center text-4xl font-mono tracking-[0.5em] h-12");
      dots.id = "pinDots";
      dots.setAttribute("aria-live", "polite");
      body.appendChild(dots);
      const show = () => { dots.textContent = "●".repeat(pin.length) + "○".repeat(4 - pin.length); dots.setAttribute("aria-label", `${pin.length} of 4 digits`); };
      const press = key => {
        if (busy) return;
        pin = pinPress(pin, key);
        show();
        if (pin.length === 4) {
          send("/api/floor/sign-in/pin", { user_id: who.id, pin }, r => { if (r.status === 403) options(r.text); else pinPad(data, who, r.text); });
        }
      };
      const pad = el("div", "grid grid-cols-3 gap-3");
      pad.id = "pinPad";
      ["1", "2", "3", "4", "5", "6", "7", "8", "9", "clear", "0", "back"].forEach(k => {
        const b = button(k === "clear" ? "Clear" : k === "back" ? "⌫" : k, "py-4 text-2xl " + PLAIN, () => press(k));
        if (k === "back") b.setAttribute("aria-label", "Delete the last digit");
        pad.appendChild(b);
      });
      body.appendChild(pad);
      body.appendChild(button("Back", "w-full " + PLAIN, () => choose(data)));
      show();
      onKey = key => press(key === "Backspace" ? "back" : key);
    }

    // This phone is not set up: an admin does it once, here (also in the Home Screen app, which has its own cookies).
    function setup(message, tone) {
      $("signInPhone").textContent = "";
      const body = draw(message, tone);
      stage = "setup";
      body.appendChild(el("div", "text-xl font-black", "This phone is not set up yet"));
      body.appendChild(el("div", "text-sm text-slate-300", "An admin sets it up once. After that, workers sign in here with their badge or PIN."));
      const form = el("form", "flex flex-col gap-3");
      form.id = "setupForm";
      form.autocomplete = "off";
      const field = (id, label, type) => {
        const l = el("label", "flex flex-col gap-1");
        l.appendChild(el("span", "text-xs font-bold uppercase tracking-wider text-slate-400", label));
        const i = el("input", "tap w-full bg-slate-900 border border-slate-600 focus:border-orange-500 focus:outline-none rounded-xl px-3 text-lg font-bold text-white");
        i.id = id; i.type = type; i.required = true; i.autocomplete = "off"; i.autocapitalize = "none"; i.spellcheck = false;
        l.appendChild(i);
        form.appendChild(l);
        return i;
      };
      const name = field("setupName", "Phone name (e.g. Phone 1)", "text");
      name.maxLength = 60;
      const username = field("setupUser", "Admin username", "text");
      const password = field("setupPass", "Admin password", "password");
      // Stored on this device only (floor_hardware.js); changeable later in Settings on the floor Home screen.
      const hw = el("label", "tap flex items-center gap-3 rounded-xl bg-slate-900 border border-slate-600 px-3");
      const hwBox = el("input", "w-6 h-6 accent-orange-500");
      hwBox.type = "checkbox";
      hwBox.id = "setupHardware";
      hwBox.checked = hardwareMode() || !!(window.FloorDevice && window.FloorDevice.detected());
      hw.append(hwBox, el("span", "text-base font-bold", "This device has a built-in scanner (trigger button)"));
      form.appendChild(hw);
      const go = el("button", "tap w-full rounded-2xl font-black text-lg px-4 " + BIG, "Set up this phone");
      go.type = "submit";
      form.appendChild(go);
      form.addEventListener("submit", async ev => {
        ev.preventDefault();
        if (busy) return;
        busy = true;
        go.disabled = true;
        let r;
        try { r = await request("/api/floor/device/setup", { name: name.value, username: username.value, password: password.value }); }
        catch (e) { r = { ok: false, text: "No connection. Check the Wi-Fi, then try again." }; }
        busy = false;
        if (r.ok) {
          if (window.FloorDevice) window.FloorDevice.setMode(hwBox.checked ? "hardware" : "camera");
          options(`Set up as ${r.data.device.name}. Workers can sign in now.`, "ok");
        } else setup(r.text);
      });
      body.appendChild(form);
      body.appendChild(officeLink());
    }

    function hardwareMode() { return !!(window.FloorDevice && window.FloorDevice.hardware()); }

    // A trigger scan in built-in scanner mode (floor_hardware.js). false = not used (setup form, busy, closed).
    function scan(code) {
      if (!open || busy || stage === "setup" || stage === null) return false;
      const v = acceptBadge(code);
      if (v.value) badge(v.value); else options(v.hint);
      return true;
    }

    // The scanner setting changed: draw the choice again (camera button <-> "press trigger").
    function refresh() { if (open && stage === "choose" && !busy) options(); }

    // ------------------------------------------------ signed in
    function signedIn(next) {
      const change = workerChange(worker && worker.id, next.id);
      let stored = null;
      try { stored = sessionStorage.getItem(WORKER_KEY); } catch (e) { /* private mode */ }
      if (change === "other" || (stored !== null && stored !== String(next.id))) {
        try { sessionStorage.removeItem(LAST_BOX); } catch (e) { /* private mode */ }     // "Same as last box" is personal
      }
      try { sessionStorage.setItem(WORKER_KEY, String(next.id)); } catch (e) { /* private mode */ }
      if (change === "other") { window.location.reload(); return; }                        // nothing of the last worker stays
      worker = next;
      $("userName").textContent = next.name;
      $("signOutBtn").style.display = "";
      active();
      draw();
      setOpen(false);
    }

    // Any answer from the server while signed in, and any tap or key, counts as activity.
    function active() { lastActivity = lastServer = Date.now(); }

    function noteTap() {
      if (open || !worker) return;
      const now = Date.now();
      if (idleExpired(lastActivity, now, worker.idle)) { timeOut(); return; }
      lastActivity = now;
      if (!heartbeatDue(lastServer, now, worker.idle)) return;
      lastServer = now;
      request("/api/floor/heartbeat", {}).then(r => { if (r.status === 401) required(SIGNED_OUT); }, () => { /* offline: the next request tells */ });
    }

    const SIGNED_OUT = "You were signed out. Sign in to go on: your list is still here.";
    function timeOut() {
      // End it on the server too, so the next person can never act under this name.
      leaving = request("/api/auth/logout", {}).catch(() => { /* it runs out by itself */ });
      required(`Signed out after ${worker.idle} minutes without a tap. Sign in to go on: your list is still here.`);
    }

    function checkIdle() { if (!open && worker && idleExpired(lastActivity, Date.now(), worker.idle)) timeOut(); }

    async function signOut() {
      let r;
      try { r = await request("/api/auth/logout", {}); } catch (e) { r = { ok: false }; }
      if (!r.ok) { $("taskNote").textContent = "Not signed out: no connection. Try again."; return; }
      required("Signed out.");
    }

    // ------------------------------------------------ wiring
    ["pointerdown", "keydown"].forEach(t => document.addEventListener(t, noteTap, true));
    setInterval(checkIdle, 10000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) checkIdle(); });   // phone was asleep
    window.addEventListener("pageshow", ev => { if (ev.persisted) window.location.reload(); });
    $("signOutBtn").addEventListener("click", signOut);

    // Bluetooth badge scan on the sign-in screen (fast text + Enter), and digits on a keyboard for the PIN.
    let typed = "", times = [];
    document.addEventListener("keydown", ev => {
      if (!open) return;
      const scannerOpen = $("scannerOverlay") && $("scannerOverlay").style.display !== "none";
      if (scannerOpen || (ev.target && ev.target.tagName === "INPUT")) return;
      if (ev.key === "Enter") {
        const code = typed, fast = isFastEntry(times);
        typed = ""; times = [];
        if (!fast) return;                              // a person pressing Enter on a button
        ev.preventDefault();
        ev.stopPropagation();
        const v = acceptBadge(code);
        if (v.value) badge(v.value); else options(v.hint);
        return;
      }
      if (ev.key === "Backspace") { typed = ""; times = []; if (onKey) onKey(ev.key); return; }
      if (!ev.key || ev.key.length !== 1) return;
      if (times.length && performance.now() - times[times.length - 1] > 1000) { typed = ""; times = []; }
      typed += ev.key;
      times.push(performance.now());
      if (onKey && pinKeyAllowed(typed)) onKey(ev.key);
    }, true);

    async function start() {
      let r;
      try { r = await request("/api/auth/me"); }
      catch (e) { draw("No connection. Check the Wi-Fi, then try again.").appendChild(button("Try again", "w-full " + BIG, start)); return; }
      if (r.ok) signedIn({ id: r.data.user.id, name: r.data.user.full_name || r.data.user.username, idle: r.data.idle_minutes });
      else options();
    }

    return { start, required: () => required(SIGNED_OUT), active, visible: () => open, scan, refresh };
  })();
}
