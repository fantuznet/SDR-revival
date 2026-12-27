// Aircraft that are never heard: how much too high the count of the 3D reception map
// is, from comparisons with an online service that a person started on the Map page
// (reachnever.py keeps their sums). Stands under "What is missed, and why" and asks
// nobody but the box. The shares above stay as they are: these stand beside them.
"use strict";
(window.sdrboxReach ||= []).push((r3) => {
  const {$, esc, api, num, away, tall, compass} = r3;
  const el = r3.slot("r3-never", "r3-missed");
  let got = null, seen = null;
  const pct = (v) => (v == null ? "too little" : `${v && v < 0.01 ? "< 1" : num(100 * v)} %`);
  // From the numbers as they are shown, or 96 % against 83 % would be 12 points.
  const points = (r) => { const n = Math.round(100 * r.own.share) - Math.round(100 * r.service.share); return n === 0 ? "the same" : `${n < 0 ? "−" : ""}${num(Math.abs(n))} ${Math.abs(n) === 1 ? "point" : "points"}`; };
  const long = (minutes) => (minutes < 120 ? `${num(minutes)} minutes` : `${num(minutes / 60, minutes % 60 && minutes < 600 ? 1 : 0)} hours`);
  const day = (t) => new Date(t * 1000).toLocaleDateString();
  const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const far = (r) => `${num(r.from / r3.units.far.km)} to ${away(r.to)}`, high = (r) => `${num(r.from / r3.units.short.m)} to ${tall(r.to)}`;
  // Two shapes, so that they differ in one colour too.
  const mark = {
    own: (x, y) => `<circle cx="${x.toFixed(1)}" cy="${y}" r="5.5" fill="${r3.T.card}" stroke="${r3.T.path.direct}" stroke-width="2.5"/>`,
    theirs: (x, y) => `<path d="M${x.toFixed(1)} ${y - 6.5}l6.5 6.5l-6.5 6.5l-6.5 -6.5z" fill="${r3.T.why.weak}" stroke="${r3.T.card}"/>`,
  };
  const swatch = (k) => `<svg width="16" height="16" aria-hidden="true" style="vertical-align:-3px">${mark[k](8, 8)}</svg>`;

  // One line per distance: both counts on a scale of 0 to 100 %, and what lies between.
  function chart(rings, name) {
    const {T} = r3, W = Math.max(290, Math.min(560, el.clientWidth || 560)), L = W < 400 ? 94 : 108, X1 = W - (W < 400 ? 94 : 110), top = 24, row = 32, H = top + rings.length * row + 34;
    const X = (v) => L + (X1 - L) * v;
    const lines = rings.map((r, i) => {
      const y = top + (i + 0.5) * row, a = r.own.share, b = r.service.share, name = `<text x="${L - 10}" y="${y + 4}" text-anchor="end" fill="${T.text}">${far(r)}</text>`;
      if (r.over == null) return `${name}<text x="${L + 6}" y="${y + 4}">too few aircraft to say</text>`;
      const put = (v, right, words) => `<text x="${(X(v) + (right ? 10 : -10)).toFixed(1)}" y="${y + 4}" text-anchor="${right ? "start" : "end"}" fill="${T.text}">${words}</text>`;
      const close = Math.abs(a - b) < 0.02, most = Math.max(a, b), low = Math.min(a, b), room = X(low) - L > 44;
      const said = put(most, true, pct(most)) + (close ? "" : room ? put(low, false, pct(low)) : `<text x="${X(low).toFixed(1)}" y="${y - 9}" text-anchor="middle" fill="${T.text}">${pct(low)}</text>`);
      return `${name}<line x1="${X(low).toFixed(1)}" x2="${X(most).toFixed(1)}" y1="${y}" y2="${y}" stroke="${T.muted}" stroke-width="3" opacity=".45"/>${mark.theirs(X(b), y)}${mark.own(X(a), y)}${said}<text x="${W - 2}" y="${y + 4}" text-anchor="end" style="font-weight:600" fill="${T.text}">${points(r)}</text>`;
    }).join("");
    const words = rings.filter((r) => r.over != null).map((r) => `${far(r)}: ${pct(r.own.share)} by the count of this box, ${pct(r.service.share)} of the aircraft ${name} knew`).join("; ");
    return `<svg viewBox="0 0 ${W} ${H}" role="img" id="r3-never-chart" aria-label="Share of the aircraft heard at every distance. ${esc(words)}" style="width:100%;max-width:${W}px;height:auto;font-size:11px;fill:${T.muted}">
      <text x="${W - 2}" y="12" text-anchor="end">too high by</text>
      ${[0, 0.25, 0.5, 0.75, 1].map((v) => `<line x1="${X(v)}" x2="${X(v)}" y1="${top}" y2="${H - 32}" stroke="${T.line}"/>${v % 0.5 ? "" : `<text x="${X(v)}" y="${H - 18}" text-anchor="middle">${100 * v} %</text>`}`).join("")}
      <text x="${(L + X1) / 2}" y="${H - 4}" text-anchor="middle">of the aircraft were heard</text>${lines}</svg>`;
  }

  function numbers(d) {
    const name = esc(d.service.name), cell = (s) => `<td style="text-align:right;white-space:nowrap">${s}</td>`, head = (s) => `<th style="text-align:right">${s}</th>`;
    const share = (s) => (s.there ? `${s.share == null ? "too little" : pct(s.share)} <span class="muted">of ${num(s.there)} min</span>` : "none");
    const table = (what, rows, label, more = () => "", heads = "") => `<div style="overflow:auto;margin-top:8px"><table><tr><th>${what}</th>${head("this box alone")}${head(`of what ${name} knew`)}${head("too high by")}${heads}</tr>${rows.map((r, i) => (r.service.there || r.own.there ? `<tr><td style="white-space:nowrap">${label(r)}</td>${cell(share(r.own))}${cell(share(r.service))}${cell(r.over == null ? "too little" : points(r))}${more(i)}</tr>` : "")).join("")}</table></div>`;
    const p = d.period, days = r3.data.days, period = days ? `last ${days} ${days === 1 ? "day" : "days"}` : "everything kept";
    const more = p && ((i) => { const r = p.rings[i]; return cell(r && r.there ? pct(r.share) : "none") + cell(r && r.corrected != null ? `<b>${pct(r.corrected)}</b>` : "too little"); });
    const all = d.total.service;
    return `${table("Distance", d.rings, far, more || undefined, p ? head(`${period}, this box alone`) + head(`the same, corrected by ${name}`) : "")}
      ${table("Height above the sea", d.heights, high)}${table("Direction", d.ways, (r) => `${r.from}-${r.to}° (${compass((r.from + r.to) / 2)})`)}
      <div style="overflow:auto;margin-top:8px"><table id="r3-never-runs"><tr><th>Comparison</th>${head("how long")}${head("aircraft heard")}${head(`aircraft ${name} knew`)}</tr>${d.runs.map((r) => `<tr><td style="white-space:nowrap">${r.from ? `${day(r.from)}, ${clock(r.from)} to ${clock(r.to)}` : `${num(r.n)} older ones together`}${r.ready ? "" : " (still counted)"}</td>${cell(long(r.minutes))}${cell(num(r.heard))}${cell(num(r.aircraft))}</tr>`).join("")}</table></div>
      <p class="muted" style="margin:8px 0 0;max-width:620px">Dates and times are those of this browser. Both counts take an aircraft once a minute (min), in the same minutes, when it sends its position, flies above the horizon of flat ground and is up to ${away(400)} away. Heard means that this antenna had a position of it. A point is one aircraft in 100. ${all.there ? `${num(all.never)} of the ${num(all.there - all.heard)} minutes missed belong to aircraft that were not heard once while it was compared. The others were heard for a part of their way, and the box cannot know the rest of it.` : ""} ${name} knows what the receivers of its members hear, so low aircraft can be missing there too. Its data is used for these sums only, never for what the box decodes or counts.</p>`;
  }

  function render() {
    const d = got, open = $("r3-never-more") && $("r3-never-more").open;
    if (!d) { el.innerHTML = ""; return; }
    const name = esc(d.service.name), link = `<a href="${esc(d.service.url)}" target="_blank" rel="noopener">${name}</a>`, map = window.SDRBOX_REPLAY ? "map.html" : "/map";
    const how = `open the <a href="${map}">Map page</a>, tick <b>Missed aircraft (online data)</b> and press <b>Compare 10 min</b> or <b>1 hour</b>`;
    if (!d.runs.length) {
      el.innerHTML = `<p class="small" id="r3-never-how" style="max-width:620px">${d.running ? `A comparison with ${link} runs. Its result comes here ${num(20)} minutes after its end.` : `To see how many aircraft are never heard at all, ${how}.`}</p>`;
      return;
    }
    const t = d.total, before = d.before ? `<div class="note small" id="r3-never-before">This comparison is of the setup before, “${esc(d.label)}”. The antenna was changed since then, so it says nothing about the one that stands there now. For a new one, ${how}.</div>` : "";
    const wait = d.waits_until ? `<p class="small muted" style="margin:4px 0">The latest comparison counts from ${clock(d.waits_until)} on: the box notices only later that an aircraft was missed.</p>` : "";
    const when = d.compared ? `${d.compared > 1 ? `${num(d.compared)} comparisons, ${long(d.minutes)} together, the last one` : `Compared for ${long(d.minutes)}`} on ${day((d.runs.find((r) => r.ready) || d.runs[0]).to)}` : "";
    const title = `<h3>Aircraft that are never heard <span class="sub">the count of this box beside that of ${link}${d.demo ? ", made up in this demo" : ""}</span></h3>`;
    let said = "";
    if (d.compared && t.over == null) said = `<p class="small" id="r3-never-words">${when}: too little to say. It takes ${num(d.needs[0])} minutes of aircraft from ${num(d.needs[1])} of them; an hour is enough at most places.</p>`;
    else if (d.compared) {
      const verdict = t.over > 0.02 ? "The count above is too high, because the box cannot count what it never heard." : t.over < -0.02 ? `The count above is not too high here. The box even heard aircraft that ${name} did not know.` : "Both counts say the same here, so the count above can be trusted.";
      const p = d.period, fixed = p && p.corrected != null ? ` For the period shown here, its ${pct(p.share)} would be about <b>${pct(p.corrected)}, corrected by ${name}</b>.` : "";
      said = `<p class="small" id="r3-never-words" style="max-width:620px"><b>${verdict}</b> In the same minutes and the same space this box alone counted ${pct(t.own.share)} as heard. Of the aircraft that ${name} knew it was ${pct(t.service.share)}.${fixed} <span class="muted">${when}.</span></p>
        <div class="small" style="display:flex;flex-wrap:wrap;gap:2px 16px"><span>${swatch("own")} counted by this box alone</span><span>${swatch("theirs")} of the aircraft ${name} knew</span></div>
        ${chart(d.rings, d.service.name)}`;
    }
    el.innerHTML = `${title}${before}${said}${wait}<details class="small" id="r3-never-more"${open ? " open" : ""}><summary>Every number <span class="muted">by distance, height and direction, and the comparisons</span></summary><div></div></details>`;
    const more = $("r3-never-more"), fill = () => { if (more.open) more.lastElementChild.innerHTML = numbers(d); };
    more.addEventListener("toggle", fill);
    fill();
  }

  r3.on("shape", async () => {
    const shape = r3.shape;
    if (!shape || !shape.judged || shape.judged.kind !== "adsb" || !shape.watched || r3.survey) { got = seen = null; render(); return; }
    const q = r3.query();
    if (seen !== q) { got = null; render(); }
    try {
      const r = await api(`/api/reception/never?${q}`);
      if (r3.query() !== q) return;
      got = r.ok ? await r.json() : null; seen = q;
    } catch { got = null; }
    render();
  });
  // The colours follow the theme.
  r3.on("show", () => { if (got && got.runs.length) render(); });
});
