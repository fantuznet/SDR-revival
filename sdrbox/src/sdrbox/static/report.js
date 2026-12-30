// Station report (report.py): a day, a week or a month of this box on one card.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.id = "p-report";
  box.innerHTML = `<h2>Station report <span class="sub">what was heard, what broke, what is new</span></h2>
    <div class="card">
      <div class="row small"><label>Period <select id="rp-days">
        <option value="1">the last day</option><option value="7">the last week</option><option value="30">the last 30 days</option>
      </select></label> <span id="rp-state" class="muted" aria-live="polite"></span></div>
      <div id="rp-body"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const n = (x) => Number(x).toLocaleString();
  const EVERY = 10 * 60 * 1000;
  let asked = 0, turn = 0, retry = null;

  const span = (s) => {
    const m = Math.max(1, Math.round(s / 60));
    if (m < 90) return `${m} min`;
    return s < 48 * 3600 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} days`;
  };
  // The same words as change() in report.py.
  const change = (now, before) => {
    if (before === null || before === undefined) return "";
    if (!before) return now ? "nothing before" : "";
    if (!now) return `<span class="err">nothing, ${n(before)} before</span>`;
    const part = (now - before) / before;
    if (Math.abs(part) < 0.1) return "as before";
    if (part > 2) return `${Math.round(now / before)} times as many`;
    return `${Math.round(Math.abs(part) * 100)}% ${part > 0 ? "more" : "fewer"}`;
  };
  const table = (head, rows) => `<div style="overflow-x:auto"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
  // The first rows, and the others only for who asks: this page has more to show.
  const FIRST = 8;
  const some = (head, rows) => table(head, rows.slice(0, FIRST))
    + (rows.length > FIRST ? `<details class="small"><summary>${n(rows.length - FIRST)} more</summary>${table(head, rows.slice(FIRST))}</details>` : "");
  const at = (t) => `<span style="white-space:nowrap">${esc(sdrbox.when(t))}</span>`;
  const part = (name, html) => `<h3>${name}</h3>${html}`;

  function broke(r) {
    const t = r.troubles, out = [];
    if (t.off_times) {
      const last = t.off[t.off.length - 1];
      out.push(`<div><b class="err">The box was not running</b> for ${span(t.off_seconds)}${t.off_times === 1 ? "" : ` in all, ${n(t.off_times)} times`}, last from ${esc(sdrbox.when(last.since))} to ${esc(sdrbox.when(last.until))}.</div>`);
    }
    if (t.list.length) {
      out.push(some(["What", "", "For", "Times", "Now", "Said"], t.list.slice(0, 50).map((x) => [
        `${esc(x.device)} ${esc(x.check)}`, x.status === "FAIL" ? '<span class="err">failed</span>' : "warning",
        span(x.seconds), n(x.times), x.now ? "still there" : '<span class="ok-text">well again</span>', `<span class="small">${esc(x.detail)}</span>`])));
    }
    if (!out.length) out.push('<div class="ok-text">Nothing.</div>');
    if (!t.known_since || t.known_since > r.since + 3600) {
      out.push(`<div class="muted small">Written down ${t.known_since ? `since ${esc(sdrbox.when(t.known_since))}` : "from the first health check on"}, so not for the whole time.</div>`);
    }
    return part("What broke", out.join(""));
  }

  function heard(r) {
    if (!r.stations) return part("What was heard", '<div class="muted">The message log is off (<code>--no-store</code>).</div>');
    if (!r.stations.length) return part("What was heard", '<div class="muted">No station stored a message.</div>');
    const compared = r.stations.some((s) => s.before !== null);
    const hours = Math.round((r.until - r.since) / 3600);
    const rows = r.stations.slice(0, 40).map((s) => [
      esc(s.station), s.n ? n(s.n) : "0", ...(compared ? [change(s.n, s.before)] : []),
      s.n ? `${Math.min(s.hours, hours)} of ${hours}` : "", s.last ? at(s.last) : ""]);
    const words = r.kinds.map((k) => {
      const far = k.farthest ? `, up to <b>${n(k.farthest.km)} km</b> away (${esc(k.farthest.label || k.farthest.ident || "")}, ${esc(sdrbox.when(k.farthest.time))})` : "";
      const names = k.names.map((x) => esc(x.label && x.label !== x.ident ? `${x.label} (${x.ident})` : x.ident)).join(", ");
      const fresh = k.new === null ? "" : k.new ? `, <b>${n(k.new)}</b> not in the log before${names ? `: <span class="small">${names}${k.new > k.names.length ? " …" : ""}</span>` : ""}` : ", none of them new";
      return `<li>${esc(k.words[0].toUpperCase() + k.words.slice(1))}: <b>${n(k.heard)}</b>${far}${fresh}</li>`;
    });
    return part("What was heard", some(["Station", "Messages", ...(compared ? ["Than the time before"] : []), "Hours with any", "Last"], rows)
      + `<ul style="margin:8px 0 0;padding-left:18px">${words.join("")}</ul>`
      + (compared ? "" : '<div class="muted small">The log does not go back far enough to compare.</div>')
      + (r.place ? "" : '<div class="muted small">With the box\'s place under <code>location:</code> this also says how far away.</div>'));
  }

  function passes(r) {
    const p = r.passes;
    if (!p.list.length) return "";
    const word = {done: '<span class="ok-text">decoded</span>', empty: "nothing in it", failed: '<span class="err">failed</span>', waiting: "waiting"};
    return part("Satellite passes", `<div>${n(p.done)} decoded, ${n(p.empty)} with nothing in them, ${n(p.failed)} failed${p.waiting ? `, ${n(p.waiting)} waiting` : ""}.</div>`
      + some(["Satellite", "Pass", "Result"], p.list.map((x) => [esc(x.satellite || ""), at(x.time), word[x.result]])));
  }

  function sensors(r) {
    if (!r.sensors.length) return "";
    const value = (m) => {
      const unit = m.unit && !["°", "°C"].includes(m.unit) ? ` ${m.unit}` : m.unit;
      return `${esc(m.label.toLowerCase())} ${m.min === m.max ? m.min : `${m.min} to ${m.max}`}${esc(unit)}`;
    };
    return part("Sensors, lowest to highest", some(["Sensor", "Values", "Last"], r.sensors.map((s) => [
      esc(s.name || s.key), Object.values(s.metrics).map(value).join(", ") + (s.battery === "low" ? ' <span class="err">battery low</span>' : ""), at(s.last)])));
  }

  async function load() {
    const mine = ++turn, days = $("rp-days").value;
    clearTimeout(retry);
    asked = Date.now();
    try {
      const res = await api(`/api/report?days=${days}`);
      const v = await res.json().catch(() => ({}));
      if (mine !== turn) return;
      if (!res.ok) { $("rp-state").textContent = v.detail || res.statusText; return; }
      if (v.pending) {
        $("rp-state").textContent = "Reading the log …";
        retry = setTimeout(load, 3000);
        return;
      }
      const s = v.sends;
      $("rp-state").textContent = `As of ${sdrbox.when(v.report.made)}.` + (s ? s.to.length ? ` Sent ${s.at} by ${s.to.join(", ")}.` : " Not sent: alerts: names no target." : "");
      sdrbox.patch($("rp-body"), broke(v.report) + heard(v.report) + passes(v.report) + sensors(v.report));
    } catch (e) {
      if (mine === turn) $("rp-state").textContent = "The report could not be read.";
    }
  }

  $("rp-days").addEventListener("change", () => { $("rp-state").textContent = "Reading the log …"; load(); });
  sdrbox.panels.push({ render() { if (Date.now() - asked > EVERY) load(); } });
})();
