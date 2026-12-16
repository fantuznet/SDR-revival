// Update a part of the page in place instead of replacing it with innerHTML.
//
// The dashboard and the kiosk redraw on every live status event (about once
// a second). Replacing the markup threw away every element each time: an open
// <select> menu closed and its value snapped back, and a click or tap whose
// press and release straddled an update landed on a node that no longer
// existed, so nothing happened. patch(el, html) builds the new markup off
// screen and changes only what differs, so the nodes the user holds survive.
// A <select> the user is working with (focused, or pressed in the last few
// seconds on browsers that do not focus it on click) is left alone until
// they are done with it.
(function () {
  let pressed = null, pressedAt = 0;
  const HOLD_MS = 8000;
  const remember = (e) => {
    const s = e.target && e.target.closest && e.target.closest("select");
    if (s) { pressed = s; pressedAt = Date.now(); }
  };
  const forget = (e) => { if (e.target === pressed) pressed = null; };
  document.addEventListener("pointerdown", remember, true);
  document.addEventListener("mousedown", remember, true);
  document.addEventListener("touchstart", remember, {capture: true, passive: true});
  document.addEventListener("change", forget, true);
  document.addEventListener("blur", forget, true);

  function inUse(sel) {
    return sel === document.activeElement || (sel === pressed && Date.now() - pressedAt < HOLD_MS);
  }

  // The option the markup marks selected; null keeps whatever the user picked.
  function chosenValue(sel) {
    const o = [...sel.options].find((x) => x.hasAttribute("selected"));
    return o ? o.value : null;
  }

  function patchAttrs(cur, next) {
    for (const a of [...cur.attributes]) if (!next.hasAttribute(a.name)) cur.removeAttribute(a.name);
    for (const a of next.attributes) if (cur.getAttribute(a.name) !== a.value) cur.setAttribute(a.name, a.value);
  }

  function patchNode(cur, next) {
    if (cur.nodeType !== next.nodeType || cur.nodeName !== next.nodeName) { cur.replaceWith(next); return; }
    if (cur.nodeType !== Node.ELEMENT_NODE) {
      if (cur.nodeValue !== next.nodeValue) cur.nodeValue = next.nodeValue;
      return;
    }
    if (cur.tagName === "SELECT") {
      if (inUse(cur)) return;
      const value = chosenValue(next);
      patchAttrs(cur, next);
      patchChildren(cur, next);
      if (value !== null && cur.value !== value) cur.value = value;
      return;
    }
    patchAttrs(cur, next);
    patchChildren(cur, next);
  }

  function patchChildren(cur, next) {
    const want = [...next.childNodes];
    let i = 0;
    for (; i < want.length; i++) {
      const have = cur.childNodes[i];
      if (have) patchNode(have, want[i]); else cur.appendChild(want[i]);
    }
    while (cur.childNodes.length > want.length) cur.lastChild.remove();
  }

  // Replaces el's content with html, keeping every node that did not change.
  // The same markup as last time is a no-op: parsing and comparing it was most
  // of the page's work on each live update.
  const lastHtml = new WeakMap();
  function patch(el, html) {
    if (el.tagName === "SELECT" && inUse(el)) return;
    if (lastHtml.get(el) === html && el.childNodes.length) return;
    lastHtml.set(el, html);
    // A detached element of the same kind parses <tr>, <option> etc. in context.
    const tmp = document.createElement(el.tagName);
    tmp.innerHTML = html;
    if (el.tagName === "SELECT") {
      const value = chosenValue(tmp);
      patchChildren(el, tmp);
      if (value !== null && el.value !== value) el.value = value;
    } else patchChildren(el, tmp);
  }

  window.sdrboxPatch = patch;
  window.sdrboxSelectInUse = inUse;
})();
