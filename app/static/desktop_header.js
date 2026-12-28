// Dashboard (/) header: one line, text only. Spots | Label boxes | Activity | Stock tools ▾ | Admin ▾ | (N) Name ▾
// Who sees each item is unchanged: auth_client.js shows / hides admin-only-control and supervisor-control as before.
// This file only runs the menus: open on click, close on a click outside or Esc, keyboard (Tab, Enter, arrows),
// aria-expanded; a menu whose items are all hidden for this user is hidden as a whole. Values use textContent only.

// "Nandu Battula" -> "N"; nothing -> "?".
function headerInitial(name) {
  const t = String(name === undefined || name === null ? "" : name).trim();
  return t ? t[0].toUpperCase() : "?";
}

// Item hidden flags of one menu -> should the whole menu be hidden? (no items, or every item hidden)
function headerMenuEmpty(hiddenFlags) {
  return !hiddenFlags || !hiddenFlags.length || hiddenFlags.every(Boolean);
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { headerInitial, headerMenuEmpty };
}

// ---------------------------------------------------------------- browser part
if (typeof document !== "undefined" && document.getElementById("headerNav")) {
  window.DesktopHeader = (function () {
    const menus = () => [...document.querySelectorAll("#headerNav [data-dd]")];
    const parts = dd => ({ trigger: dd.querySelector("[data-dd-trigger]"), menu: dd.querySelector("[data-dd-menu]") });
    const visibleItems = dd => [...dd.querySelectorAll("[data-dd-item]")].filter(i => !i.classList.contains("hidden"));

    function close(dd, focusTrigger) {
      const { trigger, menu } = parts(dd);
      if (menu.style.display === "none") return;
      menu.style.display = "none";
      trigger.setAttribute("aria-expanded", "false");
      if (focusTrigger) trigger.focus();
    }

    function closeAll(except) {
      menus().forEach(dd => { if (dd !== except) close(dd); });
    }

    function open(dd, focusFirst) {
      closeAll(dd);
      const { trigger, menu } = parts(dd);
      menu.style.display = "flex";
      trigger.setAttribute("aria-expanded", "true");
      if (focusFirst) { const first = visibleItems(dd)[0]; if (first) first.focus(); }
    }

    function isOpen(dd) { return parts(dd).menu.style.display !== "none"; }

    // Hide a menu (Stock tools, Admin) when this user can see none of its items; the user menu needs a user.
    function refresh() {
      menus().forEach(dd => {
        if (dd.id === "headerUserMenu") return;
        const flags = [...dd.querySelectorAll("[data-dd-item]")].map(i => i.classList.contains("hidden"));
        const empty = headerMenuEmpty(flags);
        if (empty) close(dd);
        dd.style.display = empty ? "none" : "";
      });
    }

    function setUser(user) {
      const dd = document.getElementById("headerUserMenu");
      if (!dd || !user) return;
      const name = (user.full_name || "").trim() || user.username || "";
      document.getElementById("headerUserInitial").textContent = headerInitial(name);
      document.getElementById("headerUserName").textContent = name;
      document.getElementById("headerUserMenuName").textContent = name;
      document.getElementById("headerUserRole").textContent = String(user.role || "").toUpperCase();
      dd.style.display = "";
      refresh();
    }

    menus().forEach(dd => {
      const { trigger, menu } = parts(dd);
      trigger.addEventListener("click", () => { if (isOpen(dd)) close(dd); else open(dd, false); });
      trigger.addEventListener("keydown", ev => {
        if (ev.key === "ArrowDown") { ev.preventDefault(); open(dd, true); }
      });
      menu.addEventListener("keydown", ev => {
        const items = visibleItems(dd);
        const i = items.indexOf(document.activeElement);
        if (ev.key === "ArrowDown") { ev.preventDefault(); if (items.length) items[(i + 1) % items.length].focus(); }
        else if (ev.key === "ArrowUp") { ev.preventDefault(); if (items.length) items[(i - 1 + items.length) % items.length].focus(); }
        else if (ev.key === "Home") { ev.preventDefault(); if (items.length) items[0].focus(); }
        else if (ev.key === "End") { ev.preventDefault(); if (items.length) items[items.length - 1].focus(); }
      });
      menu.addEventListener("click", ev => { if (ev.target.closest("[data-dd-item]")) close(dd); });   // item chosen
      dd.addEventListener("focusout", ev => { if (!dd.contains(ev.relatedTarget)) close(dd); });       // Tab out
    });

    document.addEventListener("click", ev => {
      menus().forEach(dd => { if (!dd.contains(ev.target)) close(dd); });
    });
    document.addEventListener("keydown", ev => {
      if (ev.key !== "Escape") return;
      menus().forEach(dd => { if (isOpen(dd)) close(dd, dd.contains(document.activeElement)); });
    });

    refresh();
    return { setUser, refresh, closeAll };
  })();
}
