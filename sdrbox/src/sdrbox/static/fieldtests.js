// "Field tests" on the Guide page (sdrbox/fieldtests.py): what was tried on real
// radios and what was not, and the results noted on this box. The list comes with
// sdrbox. This page links to the GitHub issues and never asks GitHub.
"use strict";
(() => {
  const {esc, api, patch} = sdrbox;
  const $ = (id) => document.getElementById(id);
  const DOCS = "https://github.com/fantuznet/sdr-revival/blob/main/docs/";
  const WORDS = {pass: ["passed", "ok"], partly: ["works partly", "warn"], fail: ["failed", "fail"]};
  const MARKS = {done: "✓", partly: "~", failed: "✗", open: ""};
  const NAMES = {done: "done", partly: "works partly", failed: "failed", open: "still open"};
  let data = null, last = 0, noting = "", report = null;
  const open = new Set();  // tests that are unfolded

  const box = document.createElement("div");
  box.id = "p-field-tests";
  box.innerHTML = `<h2>Field tests <span class="sub">what was tried on real radios, and what still has to be</span></h2>
    <div class="card">
      <div class="small muted">Some of this software was written without the radio at hand. A tick says that a point was seen to work:
        by the project, with the day and the radio, or by you on this box. Your results stay on this box until you copy them into the issue.
        <a href="${DOCS}field-tests.md" target="_blank" rel="noopener">How it works</a></div>
      <div class="note" id="ft-sim" hidden>These radios are simulated and prove nothing, so no results are taken here.</div>
      <div class="err small" id="ft-err" role="alert" style="margin:0;min-height:0"></div>
      <div id="ft-sum"></div>
      <div class="row ft-filter">
        <label class="small">Show <select id="ft-show">
          <option value="open">what is still open</option>
          <option value="here">what was noted here</option>
          <option value="all">everything</option></select></label>
        <label class="small"><input type="checkbox" id="ft-mine"> only what this box's radios can do</label>
      </div>
      <div id="ft-list"><div class="empty">Loading…</div></div>
      <div id="ft-old"></div>
    </div>`;
  $("panels-main").appendChild(box);

  const today = () => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };
  const label = (id) => data.radios.find((r) => r.id === id)?.label || id;

  // Nothing but a result changes the list, so it is read when the panel comes into
  // view and then only now and again, for a radio that was plugged in.
  async function refresh() {
    if (Date.now() - last < 60000) return;
    last = Date.now();
    try {
      const r = await api("/api/fieldtests");
      if (r.ok) data = await r.json();
      say(r.ok ? "" : `Cannot read the list: HTTP ${r.status}`);
    } catch (e) { say(String(e.message || e)); }
  }
  const say = (text) => { $("ft-err").textContent = text || (data && data.error) || ""; };

  // -- one test -------------------------------------------------------------------
  function result(r) {
    const [word, tag] = WORDS[r.result] || [r.result, ""];
    const parts = [r.date, r.radios.map(label).join(" and "), `sdrbox ${r.version}`].filter(Boolean);
    return `<div class="ft-res small"><span class="tag ${tag}">${esc(word)}</span> <span>${esc(parts.join(" · "))}${r.note ? ` · ${esc(r.note)}` : ""}</span>
      <button type="button" class="link small" data-drop="${r.id}" aria-label="Take back the result of ${esc(r.date)}">Take back</button></div>`;
  }
  function form(c) {
    const choice = data.radios.filter((r) => c.with.includes(r.id));
    const here = choice.filter((r) => r.here);
    const only = choice.length === 1 ? choice[0] : here.length === 1 ? here[0] : null;
    return `<form class="ft-form" data-check="${esc(c.id)}">
      <label class="small">Day <input type="date" name="date" value="${today()}" max="${today()}" required></label>
      ${choice.length ? `<fieldset><legend class="small">Radio</legend>${choice.map((r) =>
        `<label class="small"><input type="checkbox" name="radio" value="${r.id}"${r === only ? " checked" : ""}> ${esc(r.label)}</label>`).join("")}</fieldset>` : ""}
      <label class="small ft-note">What you saw <input name="note" maxlength="300" autocomplete="off" placeholder="numbers help; no names or places, the issues are public"></label>
      <div class="ft-go"><button class="primary" name="result" value="pass">It passed</button>
        <button name="result" value="partly">It works partly</button>
        <button name="result" value="fail">It failed</button>
        <button type="button" data-cancel>Cancel</button></div></form>`;
  }
  function check(c) {
    const p = c.proven;
    return `<li data-state="${c.state}"><span class="ft-mark" role="img" aria-label="${NAMES[c.state]}">${MARKS[c.state]}</span><div>
      <div>${esc(c.text)}</div>
      ${p ? `<div class="small muted">Proven by the project on ${esc(p.date)} with ${esc(p.with)}: ${esc(p.said)}</div>` : ""}
      ${c.results.map(result).join("")}
      ${data.simulated || data.error ? "" : noting === c.id ? form(c) : `<button type="button" class="link small" data-note="${esc(c.id)}">Note a result</button>`}
    </div></li>`;
  }
  function body(t) {
    const place = t.page ? `<a class="button" href="${esc(sdrboxNav.href(t.page) + (t.panel ? "#" + t.panel : ""))}">Open ${esc(sdrboxNav.label(t.page))}</a>` : "";
    const some = t.checks.some((c) => c.results.length);
    return `${t.with ? `<p class="small muted"><b>Radio:</b> ${esc(t.with)}</p>` : ""}
      ${t.needs ? `<p class="small muted"><b>It takes:</b> ${esc(t.needs)}</p>` : ""}
      ${t.note ? `<p class="small muted">${esc(t.note)}</p>` : ""}
      <ul class="ft-checks">${t.checks.map(check).join("")}</ul>
      <div class="ft-go">${place}
        ${some ? `<button type="button" data-report="${esc(t.id)}">Copy the results for the issue</button>` : ""}
        <a class="small" href="${esc(t.url)}" target="_blank" rel="noopener">Issue ${t.issue}</a>
        ${t.doc ? `<a class="small" href="${esc(DOCS + t.doc)}" target="_blank" rel="noopener">Read more</a>` : ""}</div>
      ${report && report.test === t.id ? `<div class="small ft-report" role="status">${esc(report.said)}
        <textarea readonly rows="4" aria-label="Results as text">${esc(report.text)}</textarea></div>` : ""}`;
  }
  function test(t) {
    const all = t.done === t.checks.length, bad = t.checks.some((c) => c.state === "failed" || c.state === "partly");
    return `<details data-test="${esc(t.id)}"${open.has(t.id) ? " open" : ""}>
      <summary><b>${esc(t.title)}</b> <span class="tag${bad ? " warn" : all ? " ok" : ""}">${t.done} of ${t.checks.length}</span>${
        t.possible ? "" : ` <span class="small muted">needs ${esc(t.with)}</span>`}</summary>
      ${open.has(t.id) ? body(t) : ""}</details>`;
  }

  // -- the list ----------------------------------------------------------------------
  const wanted = (t) => {
    const show = $("ft-show").value;
    // A test that is open on the screen stays there when its last point is ticked.
    if ($("ft-mine").checked && !t.possible) return false;
    return show === "all" || open.has(t.id) || (show === "here" ? t.checks.some((c) => c.results.length) : t.done < t.checks.length);
  };
  function draw() {
    if (!data) return;
    const n = data.counts;
    $("ft-sim").hidden = !data.simulated;
    patch($("ft-sum"), `<div class="gu-bar" aria-hidden="true"><i style="width:${Math.round((100 * n.done) / n.checks)}%"></i></div>
      <div class="small"><b>${n.done} of ${n.checks}</b> points done · ${n.proven} proven by the project · ${n.here} noted on this box${
        n.trouble ? ` · <span class="warn-text">${n.trouble} with trouble</span>` : ""}</div>`);
    const shown = data.tests.filter(wanted);
    patch($("ft-list"), data.areas.map((a) => {
      const mine = shown.filter((t) => t.area === a.id);
      return mine.length ? `<h3>${esc(a.title)}</h3>${mine.map(test).join("")}` : "";
    }).join("") || `<div class="empty">${$("ft-show").value === "here" ? "Nothing was noted on this box yet." : "Nothing left here."}</div>`);
    patch($("ft-old"), data.old.length ? `<h3>Results of points that are not on the list any more</h3>${
      data.old.map((r) => `<div class="small">${esc(r.text)}</div>${result(r)}`).join("")}` : "");
  }

  async function send(url, options) {
    try {
      const r = await api(url, options);
      const answer = await r.json();
      if (r.ok) { data = answer; last = Date.now(); say(""); return true; }
      say(answer.detail || r.statusText);
    } catch (e) { say(String(e.message || e)); }
    return false;
  }
  async function copy(id) {
    try {
      const r = await api(`/api/fieldtests/report?test=${encodeURIComponent(id)}`);
      const answer = await r.json();
      if (!r.ok) return say(answer.detail || r.statusText);
      report = {test: id, text: answer.text, said: "Read it once more, then paste it into the issue as a comment. The issue is public."};
      // Without https a browser has no clipboard for a page: then the text is there to copy.
      try { await navigator.clipboard.writeText(answer.text); report.said = "Copied. " + report.said; } catch { /* shown below */ }
    } catch (e) { say(String(e.message || e)); }
    draw();
  }

  box.addEventListener("click", async (e) => {
    const summary = e.target.closest("summary");
    if (summary) {
      e.preventDefault();  // the body is written when it is opened
      const id = summary.parentElement.dataset.test;
      if (!open.delete(id)) open.add(id);
      return draw();
    }
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.note) {
      noting = b.dataset.note;
      draw();
      box.querySelector(".ft-form [name=note]").focus();
    } else if ("cancel" in b.dataset) {
      noting = "";
      draw();
    } else if (b.dataset.drop) {
      b.disabled = true;
      report = null;
      await send(`/api/fieldtests/result/${b.dataset.drop}`, {method: "DELETE"});
      b.disabled = false;
      draw();
    } else if (b.dataset.report) copy(b.dataset.report);
  });
  box.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target, sent = {
      check: f.dataset.check, result: e.submitter.value, date: f.date.value, note: f.note.value,
      radios: [...f.querySelectorAll("[name=radio]:checked")].map((i) => i.value),
    };
    e.submitter.disabled = true;
    if (await send("/api/fieldtests/result", {method: "POST", json: sent})) { noting = ""; report = null; }
    e.submitter.disabled = false;
    draw();
  });
  $("ft-show").addEventListener("change", () => { open.clear(); draw(); });
  $("ft-mine").addEventListener("change", draw);
  sdrbox.panels.push({render: async () => { await refresh(); draw(); }});
})();
