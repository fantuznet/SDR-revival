// System page: the people who log in to this box by name (sdrbox/accounts.py), for admins.
// The right to transmit is shown here and given on the box only: sudo sdrbox user transmit.
"use strict";
(() => {
  const {esc, api, when} = sdrbox;
  const box = document.createElement("div");
  box.id = "p-people";
  box.innerHTML = `<h2>People <span class="sub">who logs in to this box, and what they may do</span></h2>
    <div class="card">
      <div id="pe-about" class="muted small"></div>
      <div class="note ok" id="pe-first" role="status" hidden></div>
      <div style="overflow-x:auto"><table id="pe-list"></table></div>
      <form id="pe-form" class="row" style="margin-top:12px" hidden>
        <label class="small">Name <input id="pe-name" maxlength="32" pattern="[A-Za-z0-9][A-Za-z0-9._\\-]*" placeholder="anna" autocomplete="off" autocapitalize="off" spellcheck="false" required style="width:130px"></label>
        <label class="small">Role <select id="pe-role"></select></label>
        <button class="primary" type="submit" id="pe-add">Add</button></form>
      <div class="muted small" id="pe-roles" style="margin-top:8px"></div>
      <div class="err" id="pe-err" role="alert"></div>
      <details id="pe-changes" style="margin-top:8px" hidden><summary class="small">Changes of accounts</summary><div class="small" id="pe-log"></div></details>
      <div class="muted small" style="margin-top:8px">On the command line: <code>sudo sdrbox user list</code> · <code>sudo sdrbox user add &lt;name&gt; --role operator</code> · <code>sudo sdrbox user transmit &lt;name&gt; --callsign &lt;their call&gt;</code></div>
    </div>`;
  document.getElementById("panels-main").append(box);
  const $ = (id) => box.querySelector("#" + id);
  let data = null, last = 0, queue = Promise.resolve(), sure = "", sureTimer = 0;

  async function ask(url, opts) {
    const r = await api(url, opts);
    if (r.ok) return r.json();
    let why = r.statusText;
    try { const d = (await r.json()).detail; why = typeof d === "string" ? d : why; } catch { /* no reason given */ }
    throw new Error(why);
  }

  function show() {
    const people = data.people, none = !people.length;
    $("pe-about").textContent = data.problem
      ? `Nobody can log in by name: ${data.problem}. The box token still works.`
      : !data.login
        ? "This dashboard has no login, so it cannot tell people apart. Make a token first: sudo sdrbox token, then restart sdrbox."
        : none
          ? "Nobody has an account, so the box token opens everything. With the first account people log in by name. The token then still opens everything except the transmitter: that needs a person with the right to transmit."
          : "The box token still opens everything except the transmitter. Keep it for programs, and for the day somebody forgets a password.";
    $("pe-form").hidden = !data.login || !!data.problem;
    $("pe-roles").textContent = Object.entries(data.roles).map(([k, v]) => `${k}: ${v}`).join(" · ");
    const roles = (now) => Object.keys(data.roles).map((r) => `<option${r === now ? " selected" : ""}>${esc(r)}</option>`).join("");
    if (!$("pe-role").options.length) $("pe-role").innerHTML = roles(none ? "admin" : "viewer");
    $("pe-list").innerHTML = none ? "" : `<tr><th>Name</th><th>Role</th><th>Transmits</th><th></th><th></th></tr>` + people.map((p) => {
      const n = esc(p.name), state = p.off ? "switched off" : p.fresh ? "has not chosen a password yet" : "";
      return `<tr><td><b>${n}</b></td>
        <td><select data-role="${n}" aria-label="Role of ${n}">${roles(p.role)}</select></td>
        <td>${p.transmits ? esc(p.transmits) : '<span class="muted">no</span>'}</td>
        <td class="muted small">${state}</td>
        <td style="white-space:nowrap"><button class="small" data-what="password" data-name="${n}">New password</button>
          <button class="small" data-what="${p.off ? "on" : "off"}" data-name="${n}">${p.off ? "Switch on" : "Switch off"}</button>
          <button class="small${sure === p.name ? " danger" : ""}" data-what="remove" data-name="${n}">${sure === p.name ? "Click again" : "Remove"}</button></td></tr>`;
    }).join("");
    $("pe-changes").hidden = !data.log.length;
    $("pe-log").innerHTML = data.log.map((e) => `<div>${esc(when(e.time))} · <b>${esc(e.name)}</b> ${esc(e.what)}${e.by ? ` · by ${esc(e.by)}` : ""}</div>`).join("");
  }

  // The password is shown once, here, and is nowhere else: the box keeps only its hash.
  function first(answer, seen) {
    const note = $("pe-first");
    if (!answer.password) { if (seen) note.hidden = true; return; }
    note.hidden = false;
    note.innerHTML = `Password for the first login of <b>${esc(answer.name)}</b>: <code id="pe-password" style="font-size:15px">${esc(answer.password)}</code>
      <button class="small" type="button" id="pe-copy">Copy</button> <button class="small" type="button" id="pe-done">Done</button>
      <div class="small muted">It is shown only now. Give it to them in person or by phone: they choose their own at that login.</div>`;
    note.querySelector("#pe-done").onclick = () => { note.hidden = true; note.textContent = ""; };
    note.querySelector("#pe-copy").onclick = async (e) => {
      try { await navigator.clipboard.writeText(answer.password); e.target.textContent = "Copied"; }
      catch { getSelection().selectAllChildren(note.querySelector("#pe-password")); }
    };
  }

  // Changes go to the box one after the other. A press while another one is under way waits for
  // its turn: ignored, it would leave somebody switched on whom the admin believes to be off.
  const waiting = new Set();
  function change(url, opts) {
    const key = JSON.stringify([url, opts]);
    if (waiting.has(key)) return Promise.resolve(false);  // a double press is one change
    if (!waiting.size) $("pe-err").textContent = "";
    waiting.add(key);
    const seen = !$("pe-first").hidden;  // a password that came after this press stays to be read
    return queue = queue.then(() => send(url, opts, key, seen));
  }

  async function send(url, opts, key, seen) {
    try {
      const wasEmpty = data && !data.people.length;
      data = await ask(url, opts);
      first(data, seen);
      if (wasEmpty) dashboardAuth().catch(() => {});  // from now on the page shows who is there
      return true;
    } catch (e) { $("pe-err").textContent = e.message; return false; }
    finally { waiting.delete(key); if (data) show(); }
  }

  $("pe-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (await change("/api/people", {method: "POST", json: {name: $("pe-name").value, role: $("pe-role").value}})) $("pe-name").value = "";
  });
  $("pe-list").addEventListener("change", (e) => {
    if (e.target.dataset.role) change(`/api/people/${encodeURIComponent(e.target.dataset.role)}/role`, {method: "POST", json: {role: e.target.value}});
  });
  $("pe-list").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-what]");
    if (!b) return;
    const {what, name} = b.dataset, url = `/api/people/${encodeURIComponent(name)}`;
    if (what === "remove" && sure !== name) {
      sure = name;
      clearTimeout(sureTimer);
      sureTimer = setTimeout(() => { sure = ""; show(); }, 4000);
      show();
      return;
    }
    sure = "";
    if (what === "remove") change(url, {method: "DELETE"}); else change(`${url}/${what}`, {method: "POST"});
  });

  sdrbox.panels.push({async render() {
    if (waiting.size || Date.now() - last < 15000 || box.contains(document.activeElement)) return;
    last = Date.now();
    try { data = await ask("/api/people"); $("pe-err").textContent = ""; show(); }
    catch (e) { $("pe-err").textContent = e.message; }
  }});
})();
