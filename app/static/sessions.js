// Admin screen "Sessions" (/sessions): active sessions, login history, failed sign-ins, badges, PINs, floor phones.
// Server: app/sessions_api.py (ADMIN with an office login). Values are shown with textContent only.

// ---------------------------------------------------------------- pure helpers (node tests: tests/js/sessions.test.js)
const METHOD_TEXT = { PASSWORD: "Password", BADGE: "Badge", PIN: "PIN", DEVICE_SETUP: "Phone setup" };
const STATE_TEXT = {
  ACTIVE: "Active", TIMED_OUT: "Timed out", LOGOUT: "Signed out", SWITCHED: "Another sign-in on this device",
  SIGNED_OUT: "Signed out by admin", SIGNED_OUT_ALL: "Signed out everywhere", ACCESS_REVOKED: "Access revoked",
  PASSWORD_RESET: "Password reset", BADGE_ENDED: "Badge ended", PIN_RESET: "PIN reset", DEVICE_REMOVED: "Phone removed",
};
const FAILURE_TEXT = {
  UNKNOWN_USER: "Unknown user", WRONG_PASSWORD: "Wrong password", NOT_APPROVED: "No access (pending or revoked)",
  NOT_ALLOWED: "Role not allowed", WRONG_PIN: "Wrong PIN", PIN_LOCKED: "PIN locked", NO_PIN: "No PIN yet",
  UNKNOWN_BADGE: "Unknown badge", BADGE_ENDED: "Old or revoked badge",
};

function stateText(s) {
  return (STATE_TEXT[s.state] || s.state) + (s.ended_by && s.ended_by !== s.user ? ` (${s.ended_by})` : "");
}

function deviceText(s) {
  return s.phone ? `${s.phone} · ${s.device}` : s.device;
}

function howText(s) {
  return `${s.kind === "FLOOR" ? "Floor" : "Office"} · ${METHOD_TEXT[s.method] || s.method}`;
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { stateText, deviceText, howText, METHOD_TEXT, STATE_TEXT, FAILURE_TEXT };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("activeList")) {
  const $ = id => document.getElementById(id);
  const show = (node, on) => { node.style.display = on ? "" : "none"; };
  const SMALL = "px-3 py-2 rounded-lg text-xs font-bold border border-slate-700 bg-slate-800 hover:bg-slate-700 whitespace-nowrap";
  const RED = "px-3 py-2 rounded-lg text-xs font-bold bg-red-700 hover:bg-red-600 text-white whitespace-nowrap";

  function el(tag, cls, txt) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (txt !== undefined && txt !== null) e.textContent = String(txt);
    return e;
  }

  function button(label, cls, onClick) {
    const b = el("button", cls, label);
    b.type = "button";
    b.addEventListener("click", onClick);
    return b;
  }

  function message(text, ok) {
    const m = $("message");
    m.textContent = text || "";
    m.className = "text-sm font-semibold rounded-xl border px-3 py-2 " + (ok ? "border-emerald-500 text-emerald-300" : "border-red-500 text-red-300");
    show(m, !!text);
  }

  function when(iso) {
    if (!iso) return "";
    return new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" });
  }

  async function call(url, body) {
    const res = await fetch(url, body === undefined ? { cache: "no-store" }
      : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (res.status === 401) { window.location.href = "/login?next=/sessions"; throw new Error("Please log in again."); }
    if (!res.ok) {
      let text = `Something went wrong (HTTP ${res.status}).`;
      try { const d = (await res.json()).detail; if (typeof d === "string") text = d; } catch (e) { /* not JSON */ }
      throw new Error(text);
    }
    return res;
  }

  // Run an action, show what happened, reload the open tab.
  async function act(fn, done) {
    message("");
    try { await fn(); message(done, true); } catch (e) { message(e.message); }
    await load(current).catch(e => message(e.message));
  }

  // rows: [[cell, ...]]; a cell is text or a node.
  function table(headers, rows, empty) {
    if (!rows.length) return el("div", "text-slate-400 text-sm", empty);
    const t = el("table", "w-full text-sm");
    const tr = el("tr", "text-left text-[11px] uppercase text-slate-400");
    headers.forEach(h => tr.appendChild(el("th", "py-1 pr-3", h)));
    const head = el("thead");
    head.appendChild(tr);
    const body = el("tbody");
    rows.forEach(cells => {
      const row = el("tr", "border-t border-slate-800 align-top");
      cells.forEach(c => {
        const td = el("td", "py-2 pr-3");
        if (c instanceof Node) td.appendChild(c); else td.textContent = c === null || c === undefined ? "" : String(c);
        row.appendChild(td);
      });
      body.appendChild(row);
    });
    t.append(head, body);
    return t;
  }

  function put(id, node, append) {
    if (!append) $(id).textContent = "";
    $(id).appendChild(node);
  }

  function group(...nodes) {
    const g = el("div", "flex flex-wrap gap-2");
    g.append(...nodes);
    return g;
  }

  // ------------------------------------------------ active sessions
  async function loadActive() {
    const d = await (await call("/api/admin/sessions")).json();
    put("activeList", table(["User", "Device", "How", "IP", "Signed in", "Last active", ""], d.sessions.map(s => [
      s.user, deviceText(s) + (s.this_device ? " (this one)" : ""), howText(s), s.ip, when(s.signed_in), when(s.last_active),
      group(
        button("Sign out", SMALL, () => {
          if (s.this_device && !confirm("This is the device you are using. Sign it out?")) return;
          act(() => call(`/api/admin/sessions/${s.id}/end`, {}), `${s.user} is signed out on ${deviceText(s)}.`);
        }),
        button("Sign out everywhere", SMALL, () => {
          if (!confirm(`Sign ${s.user} out on every device?`)) return;
          act(() => call(`/api/admin/users/${s.user_id}/sessions/end-all`, {}), `${s.user} is signed out everywhere.`);
        })),
    ]), "Nobody is signed in."));
  }

  // ------------------------------------------------ badges and PINs
  const ticked = () => [...document.querySelectorAll(".badge-tick:checked")];

  async function loadWorkers() {
    const d = await (await call("/api/admin/floor-access")).json();
    put("workerList", table(["", "Worker", "Role", "Badge", "PIN", ""], d.workers.map(w => {
      const tick = el("input", "badge-tick w-5 h-5");
      tick.type = "checkbox";
      tick.value = String(w.id);
      tick.dataset.name = w.name;
      tick.dataset.has = w.badge_since ? "1" : "";
      tick.setAttribute("aria-label", `Print a badge for ${w.name}`);
      tick.addEventListener("change", () => { $("printBadgesBtn").disabled = !ticked().length; });
      const buttons = [button(w.pin_since ? "New PIN" : "Make a PIN", SMALL, () => makePin(w))];
      if (w.badge_since) buttons.push(button("Revoke badge", RED, () => {
        const reason = prompt(`Revoke ${w.name}'s badge. Reason (for example: lost):`);
        if (reason === null) return;
        act(() => call(`/api/admin/users/${w.id}/badge/revoke`, { reason }), `${w.name}'s badge no longer works.`);
      }));
      return [tick, `${w.name} (@${w.username})`, w.role, w.badge_since ? `since ${when(w.badge_since)}` : "none",
        (w.pin_since ? `since ${when(w.pin_since)}` : "none") + (w.pin_locked_until ? ` · LOCKED until ${when(w.pin_locked_until)}` : ""),
        group(...buttons)];
    }), "No approved floor workers yet."));
    $("printBadgesBtn").disabled = true;
  }

  function hidePin() { $("pinValue").textContent = ""; show($("pinBox"), false); }

  async function makePin(w) {
    if (w.pin_since && !confirm(`Make a new PIN for ${w.name}? The old PIN stops working.`)) return;
    message("");
    hidePin();
    try {
      const d = await (await call(`/api/admin/users/${w.id}/pin/reset`, {})).json();
      $("pinText").textContent = `New PIN for ${d.name}. Tell them now: it is shown only once.`;
      $("pinValue").textContent = d.pin;
      show($("pinBox"), true);
      $("pinBox").scrollIntoView({ block: "center" });
    } catch (e) { message(e.message); }
    await loadWorkers().catch(e => message(e.message));
  }

  $("pinHideBtn").addEventListener("click", hidePin);
  $("badgeSize").addEventListener("change", () => {
    const avery = $("badgeSize").value === "6240";
    show($("badgeStartWrap"), avery);
    show($("badgeWarning"), avery);
  });

  $("printBadgesBtn").addEventListener("click", async () => {
    const chosen = ticked(), size = $("badgeSize").value;
    if (!chosen.length) return;
    const have = chosen.filter(t => t.dataset.has).map(t => t.dataset.name);
    if (have.length && !confirm(`${have.join(", ")}: the old badge stops working as soon as the new one is made. Go on?`)) return;
    if (size === "6240" && chosen.length > 1 && !confirm("Avery 6240 is tight. Did you test-scan one printed badge on a phone already?")) return;
    const win = window.open("", "_blank");               // opened during the click, so it is not blocked
    await act(async () => {
      try {
        const res = await call("/api/admin/badges.pdf", { user_ids: chosen.map(t => Number(t.value)), size,
          start: size === "6240" ? $("badgeStart").value : null, replace: have.length > 0 });
        const url = URL.createObjectURL(await res.blob());
        if (win) win.location.href = url; else window.location.href = url;
      } catch (e) { if (win) win.close(); throw e; }
    }, `${chosen.length} badge(s) made. If the print fails, print again: that makes new ones.`);
  });

  // ------------------------------------------------ phones
  async function loadPhones() {
    const d = await (await call("/api/admin/floor-access")).json();
    put("phoneList", table(["Phone", "Set up", "By", "State", ""], d.phones.map(p => [
      p.name, when(p.added), p.added_by, p.removed ? `Removed ${when(p.removed)} by ${p.removed_by}: ${p.reason}` : "In use",
      p.removed ? "" : button("Remove", RED, () => {
        const reason = prompt(`Remove ${p.name}: nobody can sign in on it any more. Reason (for example: lost):`);
        if (reason === null) return;
        act(() => call(`/api/admin/floor-devices/${p.id}/remove`, { reason }), `${p.name} is removed.`);
      }),
    ]), "No phone is set up yet."));
  }

  // ------------------------------------------------ login history, failed sign-ins (100 at a time)
  async function loadPage(url, listId, moreId, rowsOf, headers, empty, before) {
    const d = await (await call(url + (before ? `?before=${before}` : ""))).json();
    put(listId, table(headers, rowsOf(d), empty), !!before);
    show($(moreId), !!d.next_before);
    $(moreId).onclick = () => loadPage(url, listId, moreId, rowsOf, headers, empty, d.next_before).catch(e => message(e.message));
  }

  const loadHistory = () => loadPage("/api/admin/sessions/history", "historyList", "historyMore",
    d => d.sessions.map(s => [s.user, deviceText(s), howText(s), s.ip, when(s.signed_in), when(s.last_active), stateText(s), when(s.ended)]),
    ["User", "Device", "How", "IP", "Signed in", "Last active", "State", "Ended"], "No sign-ins yet.");

  const loadFailures = () => loadPage("/api/admin/sign-in-failures", "failureList", "failureMore",
    d => d.failures.map(f => [when(f.at), METHOD_TEXT[f.method] || f.method, FAILURE_TEXT[f.reason] || f.reason, f.user || "(not known)", deviceText(f), f.ip]),
    ["When", "How", "Why refused", "User", "Device", "IP"], "No failed sign-ins.");

  // ------------------------------------------------ tabs
  const loaders = { active: loadActive, workers: loadWorkers, phones: loadPhones, history: loadHistory, failures: loadFailures };
  let current = "active";
  const load = name => loaders[name]();

  function openTab(name) {
    current = name;
    hidePin();
    message("");
    document.querySelectorAll("[data-panel]").forEach(p => show(p, p.dataset.panel === name));
    document.querySelectorAll("[data-tab]").forEach(b => {
      const on = b.dataset.tab === name;
      b.setAttribute("aria-pressed", on ? "true" : "false");
      b.classList.toggle("bg-slate-800", !on);
      b.classList.toggle("bg-amber-500", on);
      b.classList.toggle("text-slate-950", on);
    });
    load(name).catch(e => message(e.message));
  }

  document.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => openTab(b.dataset.tab)));
  openTab("active");
}
