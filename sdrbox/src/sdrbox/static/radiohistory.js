// Radio history (sdrbox/radiohistory.py): what each radio did over the last days, the
// samples it lost, its USB errors and how far off its clock was, all on one time axis. One
// moment is marked in every radio at once, so that what happened together shows.
"use strict";
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Radio history <span class="sub">lost samples, USB errors, absences and clock error over days</span></h2>
    <div class="card">
      <div class="row" style="align-items:center;flex-wrap:wrap;gap:8px">
        <label class="small">Show <select id="rhi-days"><option value="1">last day</option><option value="7" selected>last 7 days</option>
          <option value="30">last 30 days</option><option value="90">last 90 days</option></select></label>
        <span class="tag" id="rhi-sim" hidden>simulated: a made-up past</span>
      </div>
      <div class="small" id="rhi-at" style="margin:8px 0;min-height:18px"></div>
      <div class="muted small" id="rhi-note" role="status"></div>
      <div id="rhi-chart" tabindex="0" role="slider" aria-label="Moment in the history of the radios" aria-valuemin="0" aria-valuemax="0" aria-valuenow="0" hidden></div>
      <div class="muted small" id="rhi-key" hidden style="display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:10px"></div>
      <details class="small" id="rhi-list" hidden style="margin-top:8px"><summary>What went wrong, as a list</summary>
        <div style="max-height:320px;overflow:auto"><table id="rhi-table"></table></div></details>
      <p class="muted small" id="rhi-more" hidden style="margin:10px 0 0">Lost samples together with USB errors point to a cable, a hub or its power.
        Lost samples alone point to a busy computer or a high sample rate. More clock measurements come from
        <a href="/spectrum#p-calibration">Calibration</a> and <a href="/track#p-gps">GPS</a>. What failed in words:
        <a href="/#p-station-report">Station report</a>.</p>
    </div>
    <svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>
      <pattern id="rhi-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width="6" height="6" style="fill:var(--card)"/><rect width="3" height="6" style="fill:var(--fail)"/></pattern></defs></svg>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const chart = $("rhi-chart");
  const WRONG = {missing: "not on USB", silent: "did not answer", failed: "station gave up"};
  const EVENT = {...WRONG, lost: "lost samples", "usb-reset": "USB reset", "usb-gone": "USB disconnect", "usb-error": "USB error", restarts: "restart of its station"};
  let data = null, last = 0, busy = false, at = null, pinned = false, width = 0;

  const many = (n, one, more = one + "s") => `${n} ${n === 1 ? one : more}`;
  function long(s) {
    if (s < 90) return `${Math.round(s)} s`;
    if (s < 5400) return `${Math.round(s / 60)} min`;
    return s < 172800 ? `${+(s / 3600).toFixed(s < 36000 ? 1 : 0)} h` : `${+(s / 86400).toFixed(1)} days`;
  }
  const did = ([kind, what]) => kind === "run" ? what : kind === "idle" ? "idle" : kind === "tool" ? what
    : kind === "other" ? "another program" : kind === "failed" ? `${what} gave up` : WRONG[kind];
  const sum = (rows) => (rows || []).reduce((n, [, v]) => n + v, 0);
  const usb = (r) => ["usb-reset", "usb-gone", "usb-error"].map((k) => [k, r.counts[k] || []]);

  // -- one radio ------------------------------------------------------------------------
  function summary(r) {
    if (!r.known_s) return "Nothing known in this time.";
    const lost = sum(r.counts.lost), errors = usb(r).reduce((n, [, rows]) => n + sum(rows), 0), restarts = sum(r.counts.restarts);
    const bad = [lost && many(lost, "overflow"), errors && many(errors, "USB error"), restarts && many(restarts, "restart"),
      r.away_s && `away for ${long(r.away_s)}`, r.failed_s && `its station gave up for ${long(r.failed_s)}`].filter(Boolean);
    const fine = [!lost && data.counts_lost && "no lost samples", !errors && data.counts_usb && "no USB errors", !r.away_s && "always there"].filter(Boolean);
    return (bad.length ? `<b>${esc(bad.join(", "))}</b>` : `<span class="ok-text">✓ Nothing went wrong</span>`) +
      (fine.length ? `<span class="muted">${bad.length ? "; " : ": "}${fine.join(", ")}</span>` : "") +
      `<span class="muted"> · watched for ${long(r.known_s)}</span>`;
  }
  function moment(r, i) {
    const doing = r.columns[i], value = (rows) => (rows || []).find(([c]) => c === i)?.[1];
    const from = data.start + i * data.step_s, ppm = r.clock.filter(([t]) => t >= from && t < from + data.step_s);
    const parts = [doing ? doing.map((d) => `${did(d)} ${long(d[2])}`).join(", ") : "sdrbox did not run"];
    if (value(r.counts.lost)) parts.push(many(value(r.counts.lost), "overflow"));
    for (const [k, rows] of usb(r)) if (value(rows)) parts.push(many(value(rows), EVENT[k]));
    if (value(r.counts.restarts)) parts.push(many(value(r.counts.restarts), "restart"));
    if (ppm.length) parts.push(`clock ${ppm.map(([, p, , miss]) => `${sign(p)}${miss ? " (reference did not hold)" : ""}`).slice(-4).join(", ")} ppm`);
    return parts.join(" · ");
  }
  const sign = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(2);

  function lanes(r) {
    const n = data.columns, side = width < 560 ? 0 : 104, right = 4, w = width - side - right;
    const X = (i) => side + i * w / n, T = (t) => X((t - data.start) / data.step_s);
    let y = 2, out = "", h = 0;
    // The name of a lane stands beside it, on a phone above it.
    const lane = (name, height, draw, sub = "") => {
      if (!side) y += 13;
      h = height;
      out += `<text x="${side ? side - 8 : 0}" y="${side ? y + (sub ? height / 2 - 2 : height / 2 + 4) : y - 3}" text-anchor="${side ? "end" : "start"}">${name}${sub && !side ? ` (${sub})` : ""}</text>`;
      if (sub && side) out += `<text x="${side - 8}" y="${y + height / 2 + 10}" text-anchor="end" style="font-size:10px">${sub}</text>`;
      out += draw(y) + `<line x1="${side}" x2="${side + w}" y1="${y + height}" y2="${y + height}" style="stroke:var(--line)"/>`;
      y += height + 6;
    };
    lane("In use", 16, (top) => {
      let svg = "", i = 0;
      while (i < n) {
        const main = r.columns[i]?.[0];
        let j = i + 1;
        while (j < n && main && r.columns[j]?.[0][0] === main[0] && r.columns[j][0][1] === main[1]) j++;
        if (main) {
          const x = X(i), wide = Math.max(1, X(j) - x), gap = wide > 3 ? 1 : 0, [kind, what] = main;
          const rect = (style, inset = 0) => `<rect x="${(x + inset / 2).toFixed(1)}" y="${top + inset / 2}" width="${Math.max(.5, wide - gap - inset).toFixed(1)}" height="${16 - inset}" style="${style}"/>`;
          if (kind === "idle") svg += `<line x1="${x.toFixed(1)}" x2="${(x + wide).toFixed(1)}" y1="${top + 8}" y2="${top + 8}" style="stroke:var(--muted);stroke-width:2"/>`;
          else if (kind === "run") svg += rect("fill:color-mix(in srgb, var(--accent) 38%, var(--card))");
          else if (kind in WRONG) svg += rect("fill:url(#rhi-hatch)");
          else svg += rect("fill:none;stroke:var(--accent)", 1);
          const text = did(main);
          if (kind !== "idle" && !(kind in WRONG) && text.length * 6.4 + 8 < wide) svg += `<text x="${(x + 4).toFixed(1)}" y="${top + 12}" style="fill:var(--text)">${esc(text)}</text>`;
        }
        i = j;
      }
      return svg;
    });
    const wrong = r.columns.map((c) => (c || []).reduce((s, [k, , sec]) => s + (k in WRONG ? sec : 0), 0) / data.step_s);
    if (wrong.some(Boolean)) lane("Out of use", 16, (top) => wrong.map((share, i) => share
      ? `<rect x="${X(i).toFixed(1)}" y="${(top + 16 - Math.max(5, 16 * share)).toFixed(1)}" width="${Math.max(3, w / n).toFixed(1)}" height="${Math.max(5, 16 * share).toFixed(1)}" style="fill:url(#rhi-hatch);stroke:var(--fail);stroke-width:.75"/>` : "").join(""));
    const lost = r.counts.lost || [];
    if (lost.length) {
      const most = Math.max(...lost.map(([, v]) => v));
      lane("Lost samples", 30, (top) => lost.map(([i, v]) => {
        const tall = Math.max(3, 28 * Math.sqrt(v / most));
        return `<rect x="${X(i).toFixed(1)}" y="${(top + 30 - tall).toFixed(1)}" width="${Math.max(2, w / n - 1).toFixed(1)}" height="${tall.toFixed(1)}" style="fill:var(--warn)"/>`;
      }).join(""), `most: ${most}`);
    }
    if (usb(r).some(([, rows]) => rows.length)) lane("USB errors", 26, (top) => usb(r).map(([k, rows]) => rows.map(([i]) => {
      const x = X(i + .5), c = top + (k === "usb-gone" ? 6 : 18);  // often both at the same time
      return k === "usb-gone"
        ? `<path d="M${x - 5} ${c - 5}L${x + 5} ${c + 5}M${x - 5} ${c + 5}L${x + 5} ${c - 5}" style="stroke:var(--fail);stroke-width:2;fill:none"/>`
        : `<path d="M${x} ${c - 6}L${x + 6} ${c}L${x} ${c + 6}L${x - 6} ${c}Z" style="fill:${k === "usb-reset" ? "var(--card)" : "var(--fail)"};stroke:var(--fail);stroke-width:1.5"/>`;
    }).join("")).join(""));
    if (r.counts.restarts?.length) lane("Restarts", 14, (top) => r.counts.restarts.map(([i]) =>
      `<path d="M${X(i + .5)} ${top + 1}l6 11h-12Z" style="fill:var(--warn)"/>`).join(""));
    if (r.clock.length) {
      const values = r.clock.map((p) => p[1]), mid = (Math.min(...values) + Math.max(...values)) / 2;
      const half = Math.max(.1, (Math.max(...values) - Math.min(...values)) / 2 * 1.1);
      lane("Clock, ppm", 44, (top) => {
        const Y = (v) => top + 22 - (v - mid) / half * 18, at = r.clock.map(([t, v]) => `${T(t).toFixed(1)},${Y(v).toFixed(1)}`);
        const set = r.ppm && Math.abs(r.ppm - mid) <= half ? `<line x1="${side}" x2="${side + w}" y1="${Y(r.ppm).toFixed(1)}" y2="${Y(r.ppm).toFixed(1)}" style="stroke:var(--muted);stroke-dasharray:4 4"/>` : "";
        return set + `<polyline points="${at.join(" ")}" style="fill:none;stroke:var(--accent);stroke-opacity:.5"/>` + r.clock.map(([t, v, , miss]) =>
          `<circle cx="${T(t).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="${miss ? 4 : 2.2}" style="fill:${miss ? "var(--card)" : "var(--accent)"};stroke:${miss ? "var(--fail)" : "none"};stroke-width:2"/>`).join("");
      }, `${sign(mid - half)} to ${sign(mid + half)}`);
    }
    // Midnights, or every sixth hour of a single day.
    let axis = "", free = -1e9;
    const day = new Date(data.start * 1000);
    day.setHours(0, 0, 0, 0);
    for (let k = 0; k < 400; k++) {
      const d = new Date(day);
      if (data.days === 1) d.setHours(6 * k); else d.setDate(d.getDate() + k);
      const x = T(d / 1000);
      if (x > side + w) break;
      if (x < side) continue;
      const text = data.days === 1 ? d.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) : d.toLocaleDateString([], {day: "numeric", month: "short"});
      if (x < free || x + text.length * 6 > side + w + 4) continue;
      free = x + Math.max(44, text.length * 7 + 8);
      axis += `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="2" y2="${y}" style="stroke:var(--line)"/><text x="${(x + 2).toFixed(1)}" y="${y + 9}" style="font-size:10px">${esc(text)}</text>`;
    }
    y += 13;
    return `<svg viewBox="0 0 ${width} ${y}" width="${width}" height="${y}" style="display:block;max-width:100%;font-size:11px" aria-hidden="true">
      <g style="fill:var(--muted)">${axis}${out}</g><rect class="rhi-mark" y="0" height="${y - 12}" style="fill:var(--text);fill-opacity:.16;stroke:var(--text);stroke-width:.75" hidden/></svg>`;
  }

  // -- the panel ----------------------------------------------------------------------------
  function draw() {
    if (!data) return;
    width = Math.floor($("rhi-note").clientWidth);
    if (!width) return;
    const known = data.radios.some((r) => r.known_s);
    $("rhi-sim").hidden = !data.simulated;
    chart.hidden = $("rhi-key").hidden = $("rhi-more").hidden = !known;
    $("rhi-list").hidden = !data.events.length;
    if (!known) {
      $("rhi-note").className = "empty";
      $("rhi-note").textContent = data.radios.length ? "Nothing recorded yet. The history begins with the first health check, a few minutes after the start."
        : "No radios in the stations file yet.";
      return;
    }
    const other = Object.values(data.other_usb).reduce((n, rows) => n + sum(rows), 0);
    $("rhi-note").className = "muted small";
    $("rhi-note").textContent = [
      data.began > data.start + data.step_s && `Recorded since ${sdrbox.when(data.began)}.`,
      !data.kept && "Without the message log this is only in memory and ends with sdrbox.",
      !data.counts_lost && "Lost samples and USB errors are not counted (--no-metrics).",
      data.counts_lost && !data.counts_usb && "USB errors are not counted: the kernel log cannot be read here.",
      other && `${many(other, "USB error")} of the computer that belong to none of these radios.`,
      data.more && `${many(data.more, "more radio")} not shown.`,
      !data.radios.some((r) => r.clock.length) && "No clock measurement in this time.",
    ].filter(Boolean).join(" ");
    chart.setAttribute("aria-valuemax", data.columns - 1);
    sdrbox.patch(chart, data.radios.map((r) => `<div data-radio="${esc(r.name)}" style="border-top:1px solid var(--line);padding:8px 0 2px">
      <div style="overflow-wrap:anywhere"><b>${esc(r.name)}</b> ${r.gone ? '<span class="muted small">not in the stations file any more</span>' : `<span class="muted small">${esc(r.driver || "")}${r.clock_from === "external" ? ", external clock" : ""}</span>`}</div>
      <div class="small rhi-said" style="margin:2px 0 6px"></div>${r.known_s || r.clock.length ? lanes(r) : ""}</div>`).join(""));
    const has = (f) => data.radios.some(f), key = (svg, text) => `<span><svg width="16" height="12" style="vertical-align:-2px;margin-right:4px" aria-hidden="true">${svg}</svg>${text}</span>`;
    sdrbox.patch($("rhi-key"), key('<rect width="16" height="12" style="fill:color-mix(in srgb, var(--accent) 38%, var(--card))"/>', "a station") +
      (has((r) => r.columns.some((c) => c && (c[0][0] === "tool" || c[0][0] === "other"))) ? key('<rect x=".5" y=".5" width="15" height="11" style="fill:none;stroke:var(--accent)"/>', "a tool or another program") : "") +
      key('<line x2="16" y1="6" y2="6" style="stroke:var(--muted);stroke-width:2"/>', "idle") +
      key('<rect width="16" height="12" style="fill:url(#rhi-hatch)"/>', "not on USB, no answer, or its station gave up") +
      `<span>blank: sdrbox did not run</span>` +
      (has((r) => r.counts["usb-reset"]) ? key('<path d="M8 0L14 6L8 12L2 6Z" style="fill:none;stroke:var(--fail);stroke-width:1.5"/>', "USB reset") : "") +
      (has((r) => r.counts["usb-error"]) ? key('<path d="M8 0L14 6L8 12L2 6Z" style="fill:var(--fail)"/>', "other USB error") : "") +
      (has((r) => r.counts["usb-gone"]) ? key('<path d="M3 1L13 11M3 11L13 1" style="stroke:var(--fail);stroke-width:2"/>', "USB disconnect") : "") +
      (has((r) => r.clock.some((p) => p[3])) ? key('<circle cx="8" cy="6" r="4" style="fill:none;stroke:var(--fail);stroke-width:2"/>', "did not follow its reference") : "") +
      (has((r) => r.ppm && r.clock.length) ? key('<line x2="16" y1="6" y2="6" style="stroke:var(--muted);stroke-dasharray:4 4"/>', "ppm in the stations file") : ""));
    sdrbox.patch($("rhi-table"), "<tr><th>When</th><th>Radio</th><th>What</th><th>How much</th></tr>" + data.events.map((e) =>
      `<tr><td>${esc(sdrbox.when(e.time))}</td><td>${esc(e.radio || "none of them")}</td><td>${esc(EVENT[e.kind] || e.kind)}${e.what ? `: ${esc(e.what)}` : ""}</td>
        <td>${e.n ? (e.kind === "lost" ? many(e.n, "overflow") : `${e.n} ×`) : long(e.seconds)}</td></tr>`).join(""));
    mark();
  }

  function mark() {
    if (at !== null) at = Math.max(0, Math.min(data.columns - 1, at));
    const side = width < 560 ? 0 : 104, one = (width - side - 4) / data.columns;
    const from = at === null ? 0 : data.start + at * data.step_s;
    const when = at === null ? "" : `${sdrbox.when(from)} to ${sdrbox.when(Math.min(data.now, from + data.step_s))}`;
    $("rhi-at").textContent = when || "Point at a moment, tap it, or use the arrow keys, to read every radio there.";
    $("rhi-at").classList.toggle("muted", !when);
    for (const el of chart.querySelectorAll("[data-radio]")) {
      const r = data.radios.find((x) => x.name === el.dataset.radio), rect = el.querySelector(".rhi-mark");
      if (!r) continue;
      if (rect) {
        rect.toggleAttribute("hidden", at === null);
        if (at !== null) { rect.setAttribute("x", side + at * one); rect.setAttribute("width", Math.max(2, one)); }
      }
      const said = el.querySelector(".rhi-said");
      if (at === null) said.innerHTML = summary(r); else said.textContent = `${sdrbox.when(from)}: ${moment(r, at)}`;
    }
    chart.setAttribute("aria-valuenow", at ?? data.columns - 1);
    chart.setAttribute("aria-valuetext", when ? `${when}. ${data.radios.map((r) => `${r.name}: ${moment(r, at)}`).join(". ")}` : "no moment chosen");
  }
  function pointed(e) {
    const svg = e.target.closest?.("svg");
    if (!svg || !data) return null;
    const side = width < 560 ? 0 : 104, x = (e.clientX - svg.getBoundingClientRect().left) * width / svg.clientWidth;
    return x < side ? null : Math.max(0, Math.min(data.columns - 1, Math.floor((x - side) / (width - side - 4) * data.columns)));
  }
  chart.addEventListener("pointermove", (e) => {
    const i = pointed(e);
    if (pinned || e.pointerType === "touch" || i === null || i === at) return;
    at = i; mark();
  });
  chart.addEventListener("pointerleave", (e) => { if (!pinned && e.pointerType !== "touch" && at !== null) { at = null; mark(); } });
  chart.addEventListener("click", (e) => {
    const i = pointed(e);
    if (i === null) return;
    pinned = !(pinned && i === at);
    at = pinned || matchMedia("(hover: hover)").matches ? i : null;
    mark();
  });
  chart.addEventListener("keydown", (e) => {
    if (!data) return;
    const n = data.columns, now = at ?? n;
    const to = {ArrowLeft: now - 1, ArrowDown: now - 1, ArrowRight: now + 1, ArrowUp: now + 1, PageDown: now - 12, PageUp: now + 12, Home: 0, End: n - 1}[e.key];
    if (e.key !== "Escape" && to === undefined) return;
    e.preventDefault();
    pinned = e.key !== "Escape";
    at = pinned ? to : null;
    mark();
  });

  async function load() {
    if (busy) return;
    busy = true; last = Date.now();
    const days = $("rhi-days").value;
    try {
      const r = await api(`/api/radiohistory?days=${days}`);
      const found = await r.json().catch(() => ({}));
      if (!r.ok) { $("rhi-note").className = "err"; $("rhi-note").textContent = String(found.detail || r.statusText); return; }
      data = found;
      draw();
    } catch (e) {
      $("rhi-note").textContent = String(e.message || e);
    } finally {
      busy = false;
      if ($("rhi-days").value !== days) load();
    }
  }
  $("rhi-days").addEventListener("change", () => { at = null; pinned = false; load(); });
  sdrboxResized(() => { if (data && Math.floor($("rhi-note").clientWidth) !== width) draw(); }).observe(box);
  sdrbox.panels.push({render: () => { if (Date.now() - last > 60000) load(); }});
})();
