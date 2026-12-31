// Satellite pictures panel: the passes of weather and amateur satellites that were
// recorded and decoded afterwards (satpictures.py, satsignals.py), and what each gave:
// pictures, packets, Morse texts, and the Doppler curves of all satellites in it
// (satdoppler.py).
(() => {
  const {api, when} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Satellite pictures <span class="sub">passes of weather and amateur satellites, decoded after the recording</span></h2>
    <div class="card" id="sp-card" style="overflow-wrap:anywhere">
      <div class="muted small" id="sp-info"></div>
      <div class="small" id="sp-now" role="status"></div>
      <div id="sp-error" role="alert" class="err small" hidden></div>
      <details id="sp-observations" class="small" hidden>
        <summary>Scheduled pass diagnostics</summary>
        <p class="muted">One row per decision or recording segment. A signal on the channel does not identify its transmitter.
          A blank result cannot establish that a satellite was silent.</p>
        <div style="max-height:280px;overflow:auto"><table id="sp-history" aria-label="Scheduled pass diagnostics"></table></div>
      </details>
      <div style="max-height:260px;overflow:auto;overflow-wrap:break-word"><table id="sp-list" aria-label="Decoded passes"></table></div>
      <div id="sp-view" hidden style="margin-top:12px">
        <div class="row small" style="flex-wrap:wrap;align-items:center">
          <b id="sp-title"></b>
          <select id="sp-pick" aria-label="Picture of this pass" style="flex:0 1 320px"></select>
          <a id="sp-full" target="_blank" rel="noopener">Full size</a>
        </div>
        <div id="sp-heard" class="muted small"></div>
        <table id="sp-texts" class="small" aria-label="What the satellite sent"></table>
        <div id="sp-doppler" hidden>
          <h3>Doppler shift <span class="sub">how the signals moved while the satellite came over</span></h3>
          <div id="sp-said" class="small"></div>
          <div class="row small" style="flex-wrap:wrap;align-items:center;margin:8px 0">
            <label>Show <select id="sp-zoom"><option value="">around the signals</option><option value="all">the whole recording</option></select></label>
            <label>Take off the shift of <select id="sp-level"></select></label>
          </div>
          <div id="sp-legend" class="muted small"></div>
          <div id="sp-fall" style="position:relative"></div>
          <details class="small" style="margin-top:6px"><summary>Measurements as a table</summary>
            <div style="max-height:260px;overflow:auto"><table id="sp-looks" aria-label="Where each signal was"></table></div></details>
        </div>
        <a id="sp-link" target="_blank" rel="noopener"><img id="sp-img" alt="" style="display:block;max-width:100%;max-height:560px;margin-top:8px"></a>
      </div>
      <details id="sp-weeks" class="small" style="margin-top:12px" hidden><summary>Frequency over the weeks</summary>
        <label style="display:block;margin:6px 0">Satellite <select id="sp-who"></select></label>
        <div id="sp-moves"></div>
        <div id="sp-line"></div>
        <div class="muted">Millionths (ppm) above its listed frequency, one point for each pass: filled in the sun, open in the Earth's shadow, small where it is not known.
          The radio's own error is in it: what all satellites do together is the radio.</div>
      </details>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("sp-" + id);
  const STEP = {waiting: "waiting", reducing: "cutting out the channel", decoding: "SatDump at work"};
  let last = 0, seen = "", state = null, shown = "", asked = 0;

  const name = (p) => p.satellite || p.how.pipeline;
  const url = (p, i) => `/api/satpictures/${p.id}/${i}`;

  const some = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
  const mhz = (f) => `${(f / 1e6).toFixed(4)} MHz`;
  const sent = (p) => p.kind === "signals";  // an amateur satellite
  const texts = (p) => (p.beacons || []).length + (p.texts || []).length;
  const curves = (p) => sent(p) && Array.isArray(p.doppler);
  const open = (p) => p.pictures.length || (sent(p) && p.heard && (p.downlinks || []).length) || curves(p);
  const others = (p) => (p.doppler || []).filter((t) => !t.expected).map((t) => t.satellite || "an unknown satellite");

  function result(p) {
    if (STEP[p.state]) return sent(p) && p.state === "decoding" ? "being decoded" : STEP[p.state];
    if (p.state === "failed") return p.error || "failed";
    if (sent(p)) {
      const got = [[p.pictures.length, "picture"], [p.packets, "packet"], [(p.beacons || []).length, "Morse text"],
        [p.telemetry, "frame"]].filter(([n]) => n).map(([n, one]) => some(n, one) + (one === "frame" ? " from gr-satellites" : ""));
      let also = others(p).length ? `; also ${others(p).join(" and ")}` : "";
      const cadence = (p.doppler || []).find((t) => t.expected && t.every_s)?.every_s;
      if (cadence) also += `; bursts about every ${cadence} s`;
      if (p.usp && p.heard) also += "; USP telemetry expected" + (p.usp_missing ? " (gr-satellites unavailable)" : "");
      if (got.length) return got.join(", ") + also;
      if (!p.heard) return "no signal detected on the target channel" + also;
      const seconds = Math.round(Math.max(...p.downlinks.map((d) => d.signal_s)));
      return `${seconds ? `signal for ${seconds} s` : "bursts along its Doppler curve"}, nothing decoded${p.needs_gr ? ": only gr-satellites reads it" : ""}${also}`;
    }
    const n = p.frames == null ? "" : `, ${p.frames} frame${p.frames === 1 ? "" : "s"}`;
    if (p.state === "empty") return `no picture${n}${p.warning ? `. ${p.warning}` : ""}`;
    return `${p.pictures.length} picture${p.pictures.length === 1 ? "" : "s"}${n}`;
  }
  function button(text, label, act) {
    const b = document.createElement("button");
    b.className = "small"; b.style.whiteSpace = "nowrap"; b.textContent = text; b.setAttribute("aria-label", label);
    b.addEventListener("click", () => act(b));
    return b;
  }

  function show(p) {
    shown = p.id;
    $("view").hidden = false;
    $("title").textContent = `${name(p)}, ${when(p.time)}`;
    $("pick").replaceChildren(...p.pictures.map((x, i) => new Option(`${x.title} (${x.width} × ${x.height})`, i)));
    for (const id of ["pick", "full", "link"]) $(id).hidden = !p.pictures.length;
    const heard = (p.downlinks || []).filter((d) => d.peak_db != null).map((d) =>
      `${mhz(d.freq)}: signal for ${Math.round(d.signal_s)} s, up to ${Math.round(d.peak_db)} dB over the noise, ${d.offset_hz > 0 ? "+" : ""}${d.offset_hz} Hz from its frequency.`);
    const from = (p.senders || []).map(([who, n]) => `${who} ${n}`).join(", ");
    $("heard").textContent = heard.join(" ") + (from ? ` Packets from ${from}.` : "") + (p.curve ? `Doppler curve: ${p.curve}.` : "");
    const rows = [...(p.beacons || []).map((b) => [b.at, `Morse, ${Math.round(b.wpm)} words a minute`, b.text]),
      ...(p.texts || []).map((t) => [t.at, `packet from ${t.src}`, t.text])];
    rows.sort((a, b) => String(a[0]).localeCompare(String(b[0])));
    sdrbox.table($("texts"), ["Time", "Kind", "Text"], rows.map(([at, kind, text]) => [at ? when(at, {seconds: true}) : "", kind, text]));
    if (p.pictures.length) pick();
    doppler(p);
  }

  // -- the Doppler shift: the whole pass as a waterfall, time to the right, with the
  // curve each signal should follow and what was measured.
  const NS = "http://www.w3.org/2000/svg", LEFT = 62, BOTTOM = 32, TOP = 6, HIGH = 330;
  let fall = null, fallAsked = 0;  // the pass that is shown: {p, doc, picture}
  const clock = (p, s, more = {second: "2-digit"}) => new Date(new Date(p.time).getTime() + s * 1000)
    .toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", ...more});
  const css = (n) => getComputedStyle($("fall")).getPropertyValue(n).trim();
  function svg(tag, attrs, text) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text != null) e.textContent = text;
    return e;
  }
  const called = (t) => t.satellite || "unknown satellite";
  // A value between the points [seconds, value] of a line.
  function between(line, s, k = 1) {
    if (!line || !line.length) return null;
    let i = line.findIndex((v) => v[0] >= s);
    if (i < 0) i = line.length - 1;
    if (!i) return line[0][k];
    const [a, b] = [line[i - 1], line[i]];
    return a[k] + (b[k] - a[k]) * Math.min(1, (s - a[0]) / ((b[0] - a[0]) || 1));
  }

  async function doppler(p) {
    const mine = ++fallAsked;
    $("doppler").hidden = true;
    fall = null;
    if (!curves(p)) return;
    try {
      const base = `/api/satpictures/${p.id}/doppler`, [r, image] = await Promise.all([api(base), api(`${base}.png`)]);
      if (!r.ok || !image.ok) return;
      const doc = await r.json(), picture = await createImageBitmap(await image.blob());
      if (mine !== fallAsked) return;
      fall = {p, doc, picture};
    } catch { return; }  // this pass has none: the rest of the view says what there is
    const {doc} = fall;
    const said = doc.tracks.map((t) => {
      const [first, ...more] = t.said.map((s) => s.replace(/\{(-?\d+)\}/g, (_, s2) => clock(p, +s2)));
      const line = document.createElement("div"), who = document.createElement("b");
      who.textContent = first;
      line.append(who, more.length ? `: ${more.join("; ")}.` : ".");
      return line;
    });
    if (!said.length) said.push(`No signal that moves like one of the ${doc.compared} satellites that were up.`);
    else if (doc.compared > 1) said.push(`Compared with the ${doc.compared} satellites that were above the horizon.`);
    $("said").replaceChildren(...said);
    const old = $("level").value, names = doc.tracks.map(called);
    $("level").replaceChildren(new Option("nothing", ""), ...names.map((n, i) => new Option(n, i)));
    $("level").value = old && names[old] ? old : "";
    $("level").parentElement.hidden = $("zoom").parentElement.hidden = !doc.tracks.length;
    const rows = doc.tracks.flatMap((t) => t.looks.map(([s, hz, error, db]) => [s, t, hz, error, db])).sort((a, b) => a[0] - b[0]);
    sdrbox.table($("looks"), ["Time", "Satellite", "Frequency", "Beside its curve", "Strength", "Height", "Distance"], rows.map(([s, t, hz, error, db]) => {
      const up = t.expected ? between(doc.sky, s, 2) : null;
      return [clock(p, s), called(t), `${((doc.middle + hz) / 1e6).toFixed(5)} MHz`, `${Math.round(hz - between(t.curve, s))} Hz (± ${error})`,
        `${Math.round(db)} dB`, up == null ? "" : `${Math.round(up)}°`, up == null ? "" : `${Math.round(between(doc.sky, s, 3))} km`];
    }));
    $("doppler").hidden = false;
    drawFall();
  }

  // The grey picture in the page's own colours: from the card's to the text's.
  function tinted(picture) {
    const c = document.createElement("canvas"), g = c.getContext("2d", {willReadFrequently: true});
    c.width = c.height = 1;
    const rgb = (name) => { g.fillStyle = css(name); g.fillRect(0, 0, 1, 1); return g.getImageData(0, 0, 1, 1).data; };
    const from = [...rgb("--card")], to = [...rgb("--text")];
    c.width = picture.width; c.height = picture.height;
    g.drawImage(picture, 0, 0);
    const all = g.getImageData(0, 0, c.width, c.height), d = all.data;
    for (let i = 0; i < d.length; i += 4) {
      const part = 0.8 * Math.min(1, d[i] / 45) ** 0.8;
      for (let k = 0; k < 3; k++) d[i + k] = from[k] + (to[k] - from[k]) * part;
    }
    g.putImageData(all, 0, 0);
    return c;
  }

  function drawFall() {
    if (!fall || $("doppler").hidden) return;
    const {p, doc} = fall, pic = doc.picture, area = $("fall");
    const wide = Math.max(260, Math.floor(area.clientWidth)), plot = wide - LEFT - 6, high = HIGH - TOP - BOTTOM;
    const level = doc.tracks[$("level").value], end = pic.end_s;
    // With the shift taken off, a satellite's signal stands still at the frequency it is sent on.
    const off = (s) => (level ? between(level.curve, s) - (level.freq - doc.middle) : 0);
    let hi = pic.top_hz, lo = pic.bottom_hz;
    if (doc.tracks.length && $("zoom").value !== "all") {
      const all = level ? [level.freq - doc.middle] : doc.tracks.flatMap((t) => t.curve.map((c) => c[1]));
      const pad = level ? 6000 : 5000;
      hi = Math.min(hi, Math.max(...all) + pad); lo = Math.max(lo, Math.min(...all) - pad);
    }
    const x = (s) => LEFT + (s / end) * plot, y = (hz) => TOP + ((hi - hz) / (hi - lo)) * high;

    const dots = Math.min(3, window.devicePixelRatio || 1), c = document.createElement("canvas");
    c.width = Math.round(plot * dots); c.height = Math.round(high * dots);
    c.style.cssText = `position:absolute;left:${LEFT}px;top:${TOP}px;width:${plot}px;height:${high}px`;
    const g = c.getContext("2d"), from = tinted(fall.picture);
    const row = (hz) => ((pic.top_hz - hz) / (pic.top_hz - pic.bottom_hz)) * from.height;
    g.imageSmoothingEnabled = false;
    const strips = level ? from.width : 1;
    for (let i = 0; i < strips; i++) {
      const s = ((i + 0.5) / strips) * end, a = row(hi + off(s)), b = row(lo + off(s)), w = c.width / strips;
      g.drawImage(from, (i * from.width) / strips, a, from.width / strips, b - a, Math.floor(i * w), 0, Math.ceil(w) + 1, c.height);
    }

    const names = doc.tracks.map(called).join(" and ") || "no satellite";
    const root = svg("svg", {width: wide, height: HIGH, viewBox: `0 0 ${wide} ${HIGH}`, role: "img", style: "position:relative;display:block",
      "aria-label": `Frequency over time during the pass, with the curves of ${names}; the table below lists the measurements`});
    const label = (at, up, text, more = {}) => root.append(svg("text", {x: at, y: up, "font-size": 10, style: "fill:var(--muted)", ...more}, text));
    const step = [1, 2, 5, 10, 20, 50].map((k) => k * 1000).find((k) => (hi - lo) / k <= 8) || 50000;
    for (let f = Math.ceil((doc.middle + lo) / step) * step; f <= doc.middle + hi; f += step) {
      const up = y(f - doc.middle);
      root.append(svg("line", {x1: LEFT, x2: wide - 6, y1: up, y2: up, "stroke-width": 1, style: "stroke:var(--line)", "stroke-opacity": 0.6}));
      label(LEFT - 5, up + 3, (f / 1e6).toFixed(3), {"text-anchor": "end"});
    }
    label(2, HIGH - BOTTOM + 13, "time"); if (doc.sky.length) label(2, HIGH - BOTTOM + 26, "height");
    const every = [30, 60, 120, 180, 300, 600].find((k) => (end / k) * 62 < plot) || 900, begin = new Date(p.time);
    for (let s = (60 - begin.getSeconds()) % 60; s < end; s += every) {
      if (x(s) < LEFT + 14 || x(s) > wide - 18) continue;
      root.append(svg("line", {x1: x(s), x2: x(s), y1: HIGH - BOTTOM, y2: HIGH - BOTTOM + 4, style: "stroke:var(--muted)"}));
      label(x(s), HIGH - BOTTOM + 13, clock(p, s, {}), {"text-anchor": "middle"});
      if (doc.sky.length) label(x(s), HIGH - BOTTOM + 26, `${Math.round(between(doc.sky, s, 2))}°`, {"text-anchor": "middle"});
    }
    const clip = svg("clipPath", {id: "sp-clip"});
    clip.append(svg("rect", {x: LEFT, y: TOP, width: plot, height: high}));
    const lines = svg("g", {"clip-path": "url(#sp-clip)"});
    root.append(clip, lines);
    const path = (line) => line.filter(([s]) => s <= end).map(([s, hz]) => `${x(s).toFixed(1)},${y(hz - off(s)).toFixed(1)}`).join(" ");
    for (const t of doc.tracks) {
      if (t.orbit) lines.append(svg("polyline", {points: path(t.orbit), fill: "none", "stroke-width": 1.5, "stroke-dasharray": "5 4", style: "stroke:var(--warn)"}));
      lines.append(svg("polyline", {points: path(t.curve), fill: "none", "stroke-width": 2, "stroke-linejoin": "round", style: "stroke:var(--accent)"}));
      for (const [s, hz] of t.looks) lines.append(svg("circle", {cx: x(s).toFixed(1), cy: y(hz - off(s)).toFixed(1), r: 4, "stroke-width": 2, style: "fill:var(--accent);stroke:var(--card)"}));
      const s = Math.min(end * 0.72, Math.max(end * 0.55, t.nearest_s == null ? 0 : t.nearest_s + end * 0.06)), up = y(between(t.curve, s) - off(s));
      const right = x(s) + 8 + called(t).length * 7 < wide;
      if (up > TOP && up < HIGH - BOTTOM) root.append(svg("text", {x: right ? x(s) + 8 : wide - 4, y: up - 8, "text-anchor": right ? "start" : "end", "font-size": 12, "font-weight": 600, "paint-order": "stroke",
        "stroke-width": 4, "stroke-linejoin": "round", style: "fill:var(--text);stroke:var(--card)"}, called(t)));
    }
    const cross = svg("line", {y1: TOP, y2: HIGH - BOTTOM, x1: 0, x2: 0, "stroke-width": 1, style: "stroke:var(--text)", visibility: "hidden"});
    root.append(cross);
    const tip = document.createElement("div");
    tip.className = "card small"; tip.hidden = true;
    tip.style.cssText = "position:absolute;pointer-events:none;padding:6px 8px;white-space:nowrap;z-index:1";
    area.replaceChildren(c, root, tip);
    area.onpointerleave = () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); };
    area.onpointermove = (ev) => {
      const at = area.getBoundingClientRect(), px = ev.clientX - at.left, py = ev.clientY - at.top;
      if (px < LEFT || px > LEFT + plot || py < TOP || py > HIGH - BOTTOM) return area.onpointerleave();
      const s = ((px - LEFT) / plot) * end, hz = hi - ((py - TOP) / high) * (hi - lo) + off(s);
      const said = [`${clock(p, s)}, ${((doc.middle + hz) / 1e6).toFixed(4)} MHz`];
      const near = doc.tracks.map((t) => [Math.abs(between(t.curve, s) - hz), t]).sort((a, b) => a[0] - b[0])[0];
      if (near) {
        const now = between(near[1].curve, s) + doc.middle, shift = now - near[1].freq;
        said.push(`${called(near[1])}: ${(now / 1e6).toFixed(4)} MHz, shift ${shift > 0 ? "+" : ""}${(shift / 1000).toFixed(1)} kHz`);
      }
      if (doc.sky.length) said.push(`${doc.expected} ${Math.round(between(doc.sky, s, 2))}° high, ${Math.round(between(doc.sky, s, 3))} km away`);
      tip.replaceChildren(...said.map((text) => { const line = document.createElement("div"); line.textContent = text; return line; }));
      tip.hidden = false;
      cross.setAttribute("visibility", "visible"); cross.setAttribute("x1", px); cross.setAttribute("x2", px);
      tip.style.left = `${Math.max(0, px + 14 + tip.offsetWidth > wide ? px - 14 - tip.offsetWidth : px + 14)}px`;
      tip.style.top = `${Math.min(HIGH - tip.offsetHeight - 4, Math.max(0, py - 20))}px`;
    };
    const key = (style, text) => {
      const one = document.createElement("span"), line = svg("svg", {width: 26, height: 10, style: "vertical-align:middle;margin-right:4px", "aria-hidden": "true"});
      line.append(style === "dot" ? svg("circle", {cx: 13, cy: 5, r: 4, style: "fill:var(--accent)"})
        : svg("line", {x1: 0, x2: 26, y1: 5, y2: 5, "stroke-width": 2, ...(style === "orbit" ? {"stroke-dasharray": "5 4"} : {}), style: `stroke:var(${style === "orbit" ? "--warn" : "--accent"})`}));
      one.style.cssText = "margin-right:14px;white-space:nowrap";
      one.append(line, text);
      return one;
    };
    $("legend").replaceChildren(...(doc.tracks.length ? [key("dot", "measured"), key("line", "the curve through it"),
      ...(doc.tracks.some((t) => t.orbit) ? [key("orbit", "from its orbit and listed frequency")] : [])] : []));
  }
  // SatDump's first line is the first one received. A satellite on its way north
  // sends the south first, so its picture is turned to have the north on top.
  async function northUp(src) {
    const r = await api(src);
    if (!r.ok) throw new Error(r.statusText);
    const b = await createImageBitmap(await r.blob());
    const c = document.createElement("canvas");
    c.width = b.width; c.height = b.height;
    const g = c.getContext("2d");
    g.translate(b.width, b.height);
    g.rotate(Math.PI);
    g.drawImage(b, 0, 0);
    const turned = await new Promise((done) => c.toBlob(done, "image/png"));
    if (!turned) throw new Error("too large to turn");
    return URL.createObjectURL(turned);
  }
  async function pick() {
    const p = state.passes.find((x) => x.id === shown), i = +$("pick").value;
    if (!p || !p.pictures[i]) return;
    const mine = ++asked;
    let src = url(p, i);
    if (p.northbound) src = await northUp(src).catch(() => src);  // then as SatDump wrote it
    if (mine !== asked) { URL.revokeObjectURL(src); return; }
    URL.revokeObjectURL($("img").src);
    $("img").alt = `${name(p)}, ${when(p.time)}: ${p.pictures[i].title}`;
    $("img").src = $("link").href = $("full").href = src;
  }

  async function again(p, b) {
    b.disabled = true;
    try {
      const r = await api(`/api/satpictures/${p.id}/decode`, {method: "POST"});
      if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
      load();
    } catch (e) { fail(e); b.disabled = false; }
  }
  function fail(e) {
    if (e && e.message === "login required") return;
    $("error").hidden = !e;
    $("error").textContent = e ? e.message || String(e) : "";
  }

  function observations(rows) {
    $("observations").hidden = !rows.length;
    const signal = {unknown: "Unknown", evidence: "Signal evidence", not_detected: "No target detected"};
    const label = (s) => s.replaceAll("_", " ");
    sdrbox.table($("history"), ["Scheduled start", "Satellite", "Capture", "Signal", "Decoder", "Next step"], rows.map((r) => {
      let capture = label(r.capture);
      if (r.rule) capture += ` (${r.rule})`;
      if (r.run_failed) capture += ", scheduler reported failure";
      if (r.seconds != null) capture += `, ${r.seconds} s` + (r.planned_s ? ` (${r.planned_s} s planned)` : "");
      if (r.pass_id) capture += ` · ${r.pass_id.slice(9, 15).replace(/(..)(..)(..)/, "$1:$2:$3")} UTC`;
      if (r.run_overflows != null) capture += ` · ${some(r.run_overflows, "overflow")} in whole run`;
      return [when(r.start), [r.satellite, r.schedule, r.receiver].filter(Boolean).join(" · "),
        capture, signal[r.signal], label(r.decoder), r.next + (r.run_overflows > 0 ? " Check USB load and sample rate." : "")];
    }));
  }

  function render(res) {
    state = res;
    observations(res.observations || []);
    frequency(res.weeks || []);
    const said = [];
    if (!res.satdump) said.push("Weather satellites need SatDump, which is not on this computer: sudo sdrbox extras install more-decoders.");
    said.push(res.schedules.length ? `Automatic decoding is enabled for ${res.schedules.join(", ")}.`
      : "No schedule has automatic decoding enabled. See meteor-passes and amateur-satellites in the example stations file.");
    if (res.radios && res.radios.length) said.push(`What the Doppler curves say about ${res.radios.join(". ")}.`);
    $("info").textContent = said.join(" ");
    const now = res.passes.find((p) => p.id === res.active);
    $("now").textContent = now ? `${name(now)}, ${when(now.time)}: ${result(now)}.` : "";
    sdrbox.table($("list"), ["Pass", "Satellite", "Highest", "Result"], res.passes.map((p) => {
      const label = `${name(p)}, ${when(p.time)}`, acts = [];
      const add = (...x) => acts.push(" ", button(...x));
      if (open(p) && !STEP[p.state]) add("Show", `Show ${sent(p) ? "what came from" : "the pictures of"} ${label}`, () => show(p));
      if (p.state === "failed" || (p.state === "empty" && !(sent(p) && p.drop === false && p.saved))) add("Decode again", `Decode ${label} again`, (b) => again(p, b));
      return [when(p.time), name(p), p.max_elevation == null ? "" : `${Math.round(p.max_elevation)}°`, [result(p), ...acts]];
    }));
    if (!res.passes.some((p) => p.id === shown && open(p))) {
      const first = res.passes.find((p) => p.pictures.length) || res.passes.find((p) => open(p) && texts(p))
        || res.passes.find((p) => (p.doppler || []).length);
      $("view").hidden = !first;
      if (first) show(first);
    }
  }

  // -- how the frequency of one satellite moves from pass to pass
  let weeks = [];
  function frequency(rows) {
    weeks = rows.filter((r) => r.points.length > 1);
    $("weeks").hidden = !weeks.length;
    if (!weeks.length) return;
    const old = $("who").value;
    $("who").replaceChildren(...weeks.map((r) => new Option(r.satellite, r.satellite)));
    $("who").value = weeks.some((r) => r.satellite === old) ? old : weeks[0].satellite;
    drawWeeks();
  }
  function drawWeeks() {
    const row = weeks.find((r) => r.satellite === $("who").value);
    if (!row) return;
    $("moves").textContent = `${row.said}.`;
    const W = 640, H = 200, at = row.points.map((p) => +new Date(p.time)), ppm = row.points.map((p) => p.ppm);
    const [a, b] = [at[0], at[at.length - 1]], span = b - a || 1;
    let [lo, hi] = [Math.min(...ppm), Math.max(...ppm)];
    const room = Math.max(0.1, (hi - lo) * 0.15);
    lo -= room; hi += room;
    const x = (t) => LEFT + (t - a) / span * (W - LEFT - 14), y = (v) => TOP + 6 + (hi - v) / (hi - lo) * (H - BOTTOM - TOP - 6);
    const s = svg("svg", {viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Frequency of ${row.satellite} over its passes`, style: "width:100%;max-width:760px;height:auto"});
    for (const v of [lo + room, (lo + hi) / 2, hi - room]) {
      s.append(svg("line", {x1: LEFT, x2: W - 14, y1: y(v), y2: y(v), style: "stroke:var(--line)"}),
        svg("text", {x: LEFT - 6, y: y(v) + 4, "text-anchor": "end", "font-size": 11, style: "fill:var(--muted)"}, `${v >= 0 ? "+" : ""}${v.toFixed(2)}`));
    }
    const day = (t) => new Date(t).toLocaleDateString([], {day: "numeric", month: "short"});
    s.append(svg("text", {x: LEFT, y: H - 8, "font-size": 11, style: "fill:var(--muted)"}, day(a)),
      svg("text", {x: W - 14, y: H - 8, "text-anchor": "end", "font-size": 11, style: "fill:var(--muted)"}, day(b)),
      svg("polyline", {points: at.map((t, i) => `${x(t)},${y(ppm[i])}`).join(" "), fill: "none", style: "stroke:var(--muted);stroke-width:1.5"}));
    row.points.forEach((p, i) => {
      const lit = p.sunlit == null ? null : p.sunlit >= 0.5;
      const dot = svg("circle", {cx: x(at[i]), cy: y(ppm[i]), r: lit == null ? 2.5 : 4.5, style: `stroke:var(--accent);stroke-width:1.5;fill:${lit === false ? "var(--card)" : "var(--accent)"}`});
      dot.append(svg("title", {}, `${when(p.time)}: ${p.offset_hz > 0 ? "+" : ""}${p.offset_hz} Hz${lit == null ? "" : lit ? ", in the sun" : ", in the shadow"}`));
      s.append(dot);
    });
    $("line").replaceChildren(s);
  }

  async function load() {
    last = Date.now();
    try {
      const r = await api("/api/satpictures");
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      render(await r.json());
      fail(null);
    } catch (e) { fail(e); }
  }
  $("pick").addEventListener("change", pick);
  $("who").addEventListener("change", drawWeeks);
  $("zoom").addEventListener("change", drawFall);
  $("level").addEventListener("change", drawFall);
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", drawFall);
  window.addEventListener("sdrbox-theme", drawFall);
  let fallWide = 0;
  sdrboxResized(() => {
    const now = $("fall").clientWidth;
    if (now && now !== fallWide) { fallWide = now; drawFall(); }
  }).observe($("fall"));
  sdrbox.panels.push({
    render(status) {
      const sig = JSON.stringify(status.satpictures || {});
      if (sig === seen && Date.now() - last < 60000) return;
      seen = sig;
      return load();
    },
  });
})();
