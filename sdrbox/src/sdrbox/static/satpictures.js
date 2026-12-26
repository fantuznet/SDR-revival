// Satellite pictures panel: the weather satellite passes that were recorded and
// decoded afterwards (satpictures.py), how many frames each gave, and its pictures.
(() => {
  const {api, when} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Satellite pictures <span class="sub">weather satellite passes, decoded after the recording</span></h2>
    <div class="card" id="sp-card" style="overflow-wrap:anywhere">
      <div class="muted small" id="sp-info"></div>
      <div class="small" id="sp-now" role="status"></div>
      <div id="sp-error" role="alert" class="err small" hidden></div>
      <div style="max-height:260px;overflow:auto;overflow-wrap:break-word"><table id="sp-list" aria-label="Decoded passes"></table></div>
      <div id="sp-view" hidden style="margin-top:12px">
        <div class="row small" style="flex-wrap:wrap;align-items:center">
          <b id="sp-title"></b>
          <select id="sp-pick" aria-label="Picture of this pass" style="flex:0 1 320px"></select>
          <a id="sp-full" target="_blank" rel="noopener">Full size</a>
        </div>
        <a id="sp-link" target="_blank" rel="noopener"><img id="sp-img" alt="" style="display:block;max-width:100%;max-height:560px;margin-top:8px"></a>
      </div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById("sp-" + id);
  const STEP = {waiting: "waiting", reducing: "cutting out the channel", decoding: "SatDump at work"};
  let last = 0, seen = "", state = null, shown = "", asked = 0;

  const name = (p) => p.satellite || p.how.pipeline;
  const url = (p, i) => `/api/satpictures/${p.id}/${i}`;

  function result(p) {
    if (STEP[p.state]) return STEP[p.state];
    if (p.state === "failed") return p.error || "failed";
    const n = p.frames == null ? "" : `, ${p.frames} frame${p.frames === 1 ? "" : "s"}`;
    if (p.state === "empty") return `no picture${n}: the signal was probably too weak`;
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
    pick();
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
    if (!p) return;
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

  function render(res) {
    state = res;
    const said = [];
    if (!res.satdump) said.push("SatDump is not on this computer: install it with sudo sdrbox extras install more-decoders.");
    said.push(res.schedules.length ? `Each pass of ${res.schedules.join(", ")} is decoded by itself when it is over.`
      : "No schedule records a weather satellite yet. The example stations file has one, meteor-passes.");
    $("info").textContent = said.join(" ");
    const now = res.passes.find((p) => p.id === res.active);
    $("now").textContent = now ? `${name(now)}, ${when(now.time)}: ${result(now)}.` : "";
    sdrbox.table($("list"), ["Pass", "Satellite", "Highest", "Result"], res.passes.map((p) => {
      const label = `${name(p)}, ${when(p.time)}`, acts = [];
      const add = (...x) => acts.push(" ", button(...x));
      if (p.pictures.length && !STEP[p.state]) add("Show", `Show the pictures of ${label}`, () => show(p));
      if (["failed", "empty"].includes(p.state)) add("Decode again", `Decode ${label} again`, (b) => again(p, b));
      return [when(p.time), name(p), p.max_elevation == null ? "" : `${Math.round(p.max_elevation)}°`, [result(p), ...acts]];
    }));
    const open = res.passes.find((p) => p.id === shown && p.pictures.length);
    if (!open) {
      const first = res.passes.find((p) => p.pictures.length);
      $("view").hidden = !first;
      if (first) show(first);
    }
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
  sdrbox.panels.push({
    render(status) {
      const sig = JSON.stringify(status.satpictures || {});
      if (sig === seen && Date.now() - last < 60000) return;
      seen = sig;
      return load();
    },
  });
})();
