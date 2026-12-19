// Benchmarks panel: this machine's details and saved `sdrbox perf run` reports,
// two or more side by side.
(() => {
  const {esc, api} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Benchmarks</h2>
    <div class="card">
      <div class="small" id="perf-host"></div>
      <div class="row" style="align-items:center;gap:8px">
        <span class="muted small" style="flex:1" id="perf-note">Reports from <code>sdrbox perf run</code>. Tick some to compare (the first ticked is the baseline).</span>
        <button id="perf-compare" disabled>Compare</button>
      </div>
      <div style="max-height:200px;overflow:auto"><table id="perf-list"></table></div>
      <div id="perf-out" class="small" style="margin-top:10px;overflow:auto"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const picked = [];
  const MAX = 8;  // perf.MAX_COMPARE
  let last = 0;

  // The API answers Markdown (the same table CI writes); show it as HTML.
  function markdown(md) {
    const out = [];
    let table = null;
    for (const line of md.split("\n")) {
      if (line.startsWith("|")) {
        const cells = line.slice(1, -1).split("|").map((c) => c.trim());
        if (cells.every((c) => /^-+$/.test(c))) continue;
        if (!table) { table = []; out.push(table); table.head = cells; } else table.push(cells);
      } else {
        table = null;
        if (line.trim()) out.push(line.replace(/^- /, "• "));
      }
    }
    return out.map((b) => typeof b === "string" ? `<div class="muted">${esc(b).replace(/`([^`]+)`/g, "<code>$1</code>")}</div>`
      : `<table><tr>${b.head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr>${b.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table>`).join("");
  }

  async function load() {
    last = Date.now();
    const r = await api("/api/perf");
    if (!r.ok) return;
    const res = await r.json();
    const h = res.host;
    // A report deleted since it was ticked would make Compare fail.
    const ids = new Set(res.reports.map((p) => p.id));
    for (let i = picked.length - 1; i >= 0; i--) if (!ids.has(picked[i])) picked.splice(i, 1);
    const more = res.partial ? " Partial listing. Check folder access and move older reports to an archive." :
      res.total > res.reports.length ? ` Showing the newest ${res.reports.length} of ${res.total}.` : "";
    $("perf-note").innerHTML = `Reports from <code>sdrbox perf run</code> in <code>${esc(res.dir || "")}</code>. Tick up to ${MAX} to compare (the first ticked is the baseline).${esc(more)}`;
    $("perf-host").innerHTML = `<b>This machine:</b> ${esc(h.os)} · ${esc(h.arch)} · ${esc(h.cpu)} ×${esc(h.cores)} · ${esc(h.mem_gb)} GB
      · SIMD ${esc((h.simd || []).join(", ") || "-")}${h.cpu_level ? ` (${esc(h.cpu_level)})` : ""}
      · VOLK ${h.volk_profiled ? "profiled " + esc(h.volk_profiled) : "not profiled yet"} · kernel ${esc(h.kernel)} · Python ${esc(h.python)}${h.board ? ` · board ${esc(h.board)}` : ""}`;
    $("perf-list").innerHTML = res.reports.length ? "<tr><th></th><th>Label</th><th>Created</th><th>OS</th><th>CPU</th></tr>" +
      res.reports.map((p) => `<tr><td><input type="checkbox" data-id="${esc(p.id)}" ${picked.includes(p.id) ? "checked" : ""}></td>
        <td>${esc(p.label)}${p.quick ? ' <span class="tag">quick</span>' : ""}</td><td class="small">${esc(p.created)}</td>
        <td>${esc(p.os)} ${esc(p.arch)}</td><td class="small">${esc(p.cpu)}</td></tr>`).join("")
      : '<tr><td class="empty">No reports yet: run <code>sudo sdrbox perf run</code> on this box.</td></tr>';
    for (const cb of $("perf-list").querySelectorAll("input[data-id]")) cb.onchange = () => {
      const i = picked.indexOf(cb.dataset.id);
      if (cb.checked && i < 0) {
        if (picked.length >= MAX) { cb.checked = false; return; }
        picked.push(cb.dataset.id);
      }
      if (!cb.checked && i >= 0) picked.splice(i, 1);
      button();
    };
    button();
  }

  function button() {
    $("perf-compare").disabled = picked.length < 1;
    $("perf-compare").textContent = picked.length > 1 ? `Compare ${picked.length}` : "Show";
  }

  $("perf-compare").onclick = async () => {
    const r = await api(`/api/perf/compare?ids=${encodeURIComponent(picked.join(","))}`);
    if (r.ok) { $("perf-out").innerHTML = markdown(await r.text()); return; }
    const res = await r.json().catch(() => ({}));
    $("perf-out").innerHTML = `<span class="err">${esc(res.detail || r.statusText)}</span>`;
  };
  sdrbox.panels.push({ render() { if (Date.now() - last > 60000) return load(); } });
})();
