// On another Flash server's page, opened from Flash servers on this computer (servers.py puts this script in it):
// says which server the page is, and leads back to the list. The page is the other server's own, an older or a newer
// Flash than this one, so it is drawn beside what is there: a tag by the name at the top of the sidebar and a row at
// its foot, or, on a page with no sidebar (signing in), a button in the corner.
(() => {
  "use strict";
  const at = window.flashServer;
  if (!at || !at.back) return;
  const back = () => { location.href = at.back; };
  const ICON = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>';

  const make = (tag, look, words) => {
    const made = document.createElement(tag);
    if (tag === "button") made.type = "button";
    made.style.cssText = look;
    if (words) made.textContent = words;
    return made;
  };

  function sidebar(side) {
    const top = side.querySelector(".side-top"), foot = side.querySelector(".side-foot");
    if (top) {
      const tag = make("button", "flex:0 1 auto;min-width:0;margin:0 10px 0 10px;margin-right:auto;padding:2px 8px;border-radius:999px;border:1px solid var(--border-strong,rgba(128,128,128,.45));background:none;color:var(--text-2,inherit);font:500 11px/16px system-ui,sans-serif;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer", at.name);
      tag.id = "server-here";
      tag.title = `You are on ${at.name}. Click for your other Flash servers.`;
      tag.onclick = back;
      top.insertBefore(tag, top.lastElementChild);
    }
    if (foot) {
      let row = foot.querySelector("#servers-btn");
      if (!row) {
        row = make("button", "");
        row.className = "side-row";
        row.id = "servers-btn";
        foot.prepend(row);
      }
      row.hidden = false;
      row.innerHTML = `${ICON}<span>Flash servers</span>`;
      row.onclick = back;
    }
  }

  function corner() {
    const box = make("div", "position:fixed;top:16px;left:16px;right:16px;display:flex;flex-direction:column;align-items:flex-start;gap:12px;font:14px/1.5 system-ui,sans-serif;text-align:left;z-index:10");
    const button = make("button", "display:inline-flex;align-items:center;gap:8px;max-width:100%;padding:8px 14px;border-radius:10px;border:1px solid rgba(128,128,128,.45);background:none;color:inherit;font:inherit;font-weight:600;cursor:pointer");
    button.innerHTML = `${ICON}<span></span>`;
    button.lastChild.textContent = "Flash servers";
    button.onclick = back;
    box.append(button);
    // Signed out of a Flash that takes only its own link: that goes in on the list, not here.
    if (at.locked && !document.querySelector("input[type=password]")) {
      const note = make("p", "margin:0;max-width:420px;opacity:.85", `This computer is signed out of ${at.name}. Copy a new link there (Open on phone in its sidebar), then paste it under Flash servers here.`);
      box.append(note);
    }
    document.body.append(box);
  }

  // The server's name in the window's title too, for telling two windows apart.
  function title() {
    const end = ` · ${at.name}`;
    const put = () => { if (!document.title.endsWith(end)) document.title += end; };
    put();
    const node = document.querySelector("title");
    if (node) new MutationObserver(put).observe(node, { childList: true, characterData: true, subtree: true });
  }

  const start = () => {
    const side = document.getElementById("sidebar");
    if (side) sidebar(side); else corner();
    title();
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
