// Guide page (sdrbox/guide.py): goals, and the steps to each one. A step opens a
// panel that is there anyway; the strip at the bottom of that page
// (static/guidebar.js) goes along. What was done is read from the box.
"use strict";
(() => {
  const {esc, api, patch} = sdrbox;
  const $ = (id) => document.getElementById(id);
  const DOCS = "https://github.com/fantuznet/sdr-revival/blob/main/docs/";
  const KEY = "sdrbox.guide";  // the step this browser followed last: "clock.measure"
  let data = null, last = 0, asking = null;
  const opened = new Map();  // "clock.measure" -> opened or closed by hand

  function panel(id, title, sub, inner, draw) {
    const box = document.createElement("div");
    box.id = id;
    box.innerHTML = `<h2>${title} <span class="sub">${sub}</span></h2>${inner}`;
    $("panels-main").appendChild(box);
    sdrbox.panels.push({render: async () => { await refresh(); draw(); }});
  }

  // Both panels draw the same answer, and both wait for the one that is on its way.
  function refresh() {
    if (Date.now() - last < 6000) return asking;
    last = Date.now();
    asking = (async () => {
      try {
        const r = await api("/api/guide");
        if (r.ok) data = await r.json();
        $("gu-err").textContent = r.ok ? "" : `Cannot read the guide: HTTP ${r.status}`;
      } catch (e) { $("gu-err").textContent = String(e.message || e); }
    })();
    return asking;
  }

  const followed = () => {
    try { return String(localStorage.getItem(KEY) || "").split("."); } catch { return []; }
  };
  const find = (id) => data.goals.find((p) => p.id === id);
  // The goal in the address, else the one followed last, else where to begin.
  function chosen() {
    return find(new URLSearchParams(location.search).get("path")) || find(followed()[0]) || find(data.begin) || data.goals[0];
  }

  // -- the goals ---------------------------------------------------------------
  const count = (p) => {
    const no = p.steps.length - p.of;
    return (p.of ? `${p.done} of ${p.of} done` : "") + (no ? `${p.of ? " · " : ""}${no} not possible on this box` : "");
  };
  function goals() {
    if (!data) return;
    const now = chosen(), before = find(followed()[0]);
    patch($("gu-goals"), data.goals.map((p) => `<li><a class="gu-goal" href="?path=${esc(p.id)}#p-steps"${p === now ? ' aria-current="true"' : ""}>
      <b>${esc(p.title)}</b>
      <span class="gu-about small muted">${esc(p.about)}</span>
      <span class="gu-bar" aria-hidden="true"><i style="width:${p.of ? Math.round((100 * p.done) / p.of) : 0}%"></i></span>
      <span class="small">${p.of && p.done === p.of ? '<span class="tag ok">reached</span> ' : p === before ? '<span class="tag">you were here</span> ' : ""}${esc(count(p))}</span></a></li>`).join(""));
    $("gu-sim").hidden = !data.simulated;
  }

  // -- the steps of one goal -------------------------------------------------------
  const TAGS = {done: '<span class="tag ok">done</span>', blocked: '<span class="tag warn">not on this box</span>', open: ""};
  const mark = (s, i) => s.state === "done" ? "✓" : s.state === "blocked" ? "–" : i + 1;
  function word(s) {
    if (s.state === "blocked") return s.why;
    if (s.by === "you") return `You ticked this on ${sdrbox.when(s.time)}`;
    return s.state === "done" ? [s.said, sdrbox.when(s.time, {none: ""})].filter(Boolean).join(" · ") : s.said;
  }
  function href(p, s) {
    return `${sdrboxNav.href(s.page)}?guide=${p.id}.${s.id}${s.ask ? "&" + s.ask : ""}${s.panel ? "#" + s.panel : ""}`;
  }
  function buttons(p, s, now) {
    const out = [];
    if (s.here) out.push(`<a class="button${now ? " primary" : ""}" href="${esc(href(p, s))}">Open ${esc(sdrboxNav.label(s.page))}</a>`);
    if (s.state === "open") out.push(`<button type="button" data-tick="${esc(s.id)}">I did this</button>`);
    if (s.by === "you") out.push(`<button type="button" data-untick="${esc(s.id)}">Not done yet</button>`);
    if (s.doc) out.push(`<a class="small" href="${esc(DOCS + s.doc)}" target="_blank" rel="noopener">Read more</a>`);
    return out.join("");
  }
  function steps() {
    if (!data) return;
    const p = chosen();
    $("gu-title").textContent = p.title;
    patch($("gu-needs"), `<b>You need:</b> ${esc(p.needs)}. <a href="${esc(DOCS + p.doc)}" target="_blank" rel="noopener">All about it</a>`);
    $("gu-note").textContent = p.note;
    $("gu-note").hidden = !p.note;
    patch($("gu-steps"), p.steps.map((id, i) => {
      const s = data.steps[id], now = id === p.next, open = opened.get(`${p.id}.${id}`) ?? now;
      return `<li data-state="${s.state}"${now ? ' aria-current="step"' : ""}>
        <span class="gu-n" aria-hidden="true">${mark(s, i)}</span>
        <details data-step="${esc(id)}"${open ? " open" : ""}>
          <summary><b>${esc(s.title)}</b> ${TAGS[s.state]}<span class="gu-said small ${s.state === "blocked" ? "warn-text" : "muted"}">${esc(word(s))}</span></summary>
          <p>${esc(s.do)}</p>
          <p class="muted"><b>It worked when:</b> ${esc(s.know)}</p>
          ${s.needs ? `<p class="muted"><b>It takes:</b> ${esc(s.needs)}</p>` : ""}
          <div class="gu-go">${buttons(p, s, now)}</div>
        </details></li>`;
    }).join(""));
    $("gu-end").hidden = !!p.next;
    $("gu-end").textContent = p.done === p.of && p.of
      ? "You have reached this goal. Choose the next one above."
      : "The steps left need something that this box does not have yet.";
  }

  panel("p-goals", "Goals", "what do you want to do?", `<div class="card">
      <div class="small muted">Each goal is a short path through the tools of this box. The ticks come from the box itself:
        they show what was done here, also before you opened this page.</div>
      <p class="small" id="gu-help">New here? Read <a href="${DOCS}first-evening.md" target="_blank" rel="noopener">your first evening with the box</a>.
        Something does not work? <a href="${DOCS}troubleshooting.md" target="_blank" rel="noopener">Troubleshooting</a>.
        What nobody has tried on a real radio yet stands in the <a href="#p-field-tests">field tests</a> below.</p>
      <div class="note" id="gu-sim" hidden>These radios are simulated, so the ticks show made-up work.</div>
      <div class="err small" id="gu-err" role="alert" style="margin:0;min-height:0"></div>
      <ul id="gu-goals"><li class="empty">Loading…</li></ul></div>`, goals);
  panel("p-steps", "Steps", "open one: a strip at the bottom of the screen goes along with you", `<div class="card">
      <h3 id="gu-title"></h3>
      <div class="small" id="gu-needs"></div>
      <div class="note small" id="gu-note" hidden></div>
      <ol id="gu-steps"></ol>
      <div class="note ok" id="gu-end" hidden></div></div>`, steps);

  const draw = () => { goals(); steps(); };
  $("gu-goals").addEventListener("click", (e) => {
    const link = e.target.closest("a.gu-goal");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    history.pushState(null, "", link.href);
    draw();
    // index.html shows the panel that the address names.
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  window.addEventListener("popstate", () => data && draw());
  // Only a hand opens or closes a step for good: patch() sets the attribute too.
  $("gu-steps").addEventListener("click", async (e) => {
    const summary = e.target.closest("summary");
    if (summary) {
      const d = summary.parentElement;
      opened.set(`${chosen().id}.${d.dataset.step}`, !d.open);
      return;
    }
    const b = e.target.closest("button[data-tick], button[data-untick]");
    if (!b) return;
    const step = b.dataset.tick || b.dataset.untick;
    b.disabled = true;
    try {
      const r = await api("/api/guide/done", {method: "POST", json: {step, done: !!b.dataset.tick}});
      const answer = await r.json();
      if (r.ok) { data = answer; last = Date.now(); } else $("gu-err").textContent = answer.detail || r.statusText;
    } catch (err) { $("gu-err").textContent = String(err.message || err); } finally { b.disabled = false; }
    opened.delete(`${chosen().id}.${step}`);
    draw();
  });
})();
