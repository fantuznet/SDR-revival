// The strip that goes along from the Guide page to a tool. nav.js loads it on every
// page whose address says ?guide=PATH.STEP, so the step is in the address and
// nowhere else: Back, a reload and a shared link all work.
//
// It shows what to do, asks the box every few seconds whether the step is done
// (GET /api/guide, which only reads what the box has kept), and leads on.
"use strict";
(() => {
  const DOCS = "https://github.com/fantuznet/sdr-revival/blob/main/docs/";
  const KEY = "sdrbox.guide", FOLDED = "sdrbox.guide.folded";
  const bar = document.createElement("aside");
  bar.id = "guidebar";
  bar.hidden = true;
  bar.setAttribute("aria-label", "Guide");
  bar.innerHTML = `<div class="gb-head"><a class="small" id="gb-path"></a><span class="sp"></span>
      <button type="button" class="small" id="gb-fold"></button>
      <button type="button" class="small" id="gb-close" aria-label="Close the guide" title="Close the guide">✕</button></div>
    <div class="gb-title"><b id="gb-title"></b> <span class="tag ok" id="gb-done" role="status"></span></div>
    <div class="gb-text small"><p id="gb-do"></p><p class="muted" id="gb-know"></p><p id="gb-said"></p></div>
    <div class="gb-go"><a class="button" id="gb-back">Back</a><button type="button" id="gb-tick"></button>
      <a class="small" id="gb-doc" target="_blank" rel="noopener">Read more</a><span class="sp"></span>
      <a class="button" id="gb-next"><span id="gb-lead"></span><span id="gb-name"></span></a></div>`;
  document.body.append(bar);
  const $ = (id) => document.getElementById("gb-" + id);
  let data = null, timer = 0;

  const asked = () => (new URLSearchParams(location.search).get("guide") || "").split(".");
  const guide = (path) => `${sdrboxNav.href("guide")}?path=${path.id}#p-steps`;
  function href(path, id) {
    const s = data.steps[id];
    return `${sdrboxNav.href(s.page)}?guide=${path.id}.${id}${s.ask ? "&" + s.ask : ""}${s.panel ? "#" + s.panel : ""}`;
  }
  const isFolded = () => { try { return sessionStorage.getItem(FOLDED) === "1"; } catch { return false; } };

  function draw() {
    const [pid, sid] = asked();
    const path = data && data.goals.find((p) => p.id === pid);
    const i = path ? path.steps.indexOf(sid) : -1;
    bar.hidden = i < 0;
    if (i < 0) return;
    const s = data.steps[sid], done = s.state === "done";
    try { localStorage.setItem(KEY, `${pid}.${sid}`); } catch { /* private mode */ }
    $("path").textContent = `${path.title} · step ${i + 1} of ${path.steps.length}`;
    $("path").href = guide(path);
    $("title").textContent = s.title;
    // Written only when it changes: a screen reader says it once.
    const word = done ? "done" : "";
    if ($("done").textContent !== word) $("done").textContent = word;
    $("done").hidden = !done;
    $("do").textContent = s.do;
    $("know").textContent = "It worked when: " + s.know;
    $("said").textContent = s.why || (s.by === "you" ? "" : s.said);
    $("said").className = s.why ? "warn-text" : done ? "ok-text" : "muted";
    $("said").hidden = !$("said").textContent;
    $("doc").href = DOCS + s.doc;
    $("tick").hidden = !(s.state === "open" || s.by === "you");
    $("tick").textContent = done ? "Not done yet" : "I did this";
    $("tick").onclick = () => tick(sid, !done);
    $("back").hidden = i === 0;
    if (i) $("back").href = href(path, path.steps[i - 1]);
    // The next step that is still to do; after the last one back to the goals.
    const next = path.steps.slice(i + 1).find((id) => data.steps[id].state === "open");
    $("lead").textContent = next ? "Next" : "Back to the goals";
    $("name").textContent = next ? ": " + data.steps[next].title : "";  // not on a phone
    $("next").href = next ? href(path, next) : guide(path);
    $("next").classList.toggle("primary", done);
    const folded = isFolded();
    bar.classList.toggle("folded", folded);
    $("fold").textContent = folded ? "Show" : "Hide";
    $("fold").setAttribute("aria-expanded", String(!folded));
  }

  async function ask() {
    clearTimeout(timer);
    if (!document.hidden) {
      try {
        const r = await fetch("/api/guide");
        if (r.ok) { data = await r.json(); draw(); }  // 401: this page shows its login
      } catch { /* the box is restarting: ask again */ }
    }
    timer = setTimeout(ask, 5000);
  }
  async function tick(step, done) {
    const r = await fetch("/api/guide/done", {
      method: "POST", headers: {"X-Sdrbox": "1", "Content-Type": "application/json"}, body: JSON.stringify({step, done}),
    }).catch(() => null);
    if (r && r.ok) { data = await r.json(); draw(); }
  }

  // What a page reads from its address at the start (?mode=hunt), without the step.
  const rest = (url) => { const u = new URL(url); u.searchParams.delete("guide"); return u.pathname + u.search; };
  // Two steps on one page: change the address without loading the page again, so
  // that a running spectrum or measurement goes on.
  bar.addEventListener("click", (e) => {
    const link = e.target.closest("a[href]");
    if (!link || link.target || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (rest(link.href) !== rest(location.href)) return;
    e.preventDefault();
    history.pushState(null, "", link.href);
    draw();
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  $("fold").onclick = () => {
    try { sessionStorage.setItem(FOLDED, isFolded() ? "0" : "1"); } catch { /* private mode */ }
    draw();
  };
  $("close").onclick = () => {
    const url = new URL(location.href);
    url.searchParams.delete("guide");
    history.replaceState(null, "", url);
    bar.hidden = true;
    clearTimeout(timer);
    document.documentElement.style.scrollPaddingBottom = "";
  };
  window.addEventListener("popstate", () => data && draw());
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !bar.hidden) ask(); });
  // What gets the keyboard focus must not hide behind the strip.
  new ResizeObserver(() => {
    document.documentElement.style.scrollPaddingBottom = bar.offsetHeight ? bar.offsetHeight + 8 + "px" : "";
  }).observe(bar);
  ask();
})();
