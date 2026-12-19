// Clean up recordings: how much each recordings folder holds, and deleting old
// or picked recordings in two steps (preview, then delete exactly that list).
// Protected recordings (Keep mark, annotations, .keep folders) and files
// still being written are never deleted.
(() => {
  const {esc, api, hz} = sdrbox;
  const box = document.createElement("div");
  box.innerHTML = `<h2>Clean up recordings</h2>
    <div class="card">
      <div class="small" id="rc-disk"></div>
      <div style="overflow:auto;margin-top:6px"><table id="rc-folders"></table></div>
      <h3>Delete by age</h3>
      <div class="row" style="align-items:center;flex-wrap:wrap" id="rc-form">
        <span class="small">Recordings older than</span>
        <select id="rc-age" aria-label="Older than" style="flex:0 0 auto;width:auto">
          <option value="1d">1 day</option><option value="7d">7 days</option><option value="14d" selected>14 days</option>
          <option value="30d">30 days</option><option value="90d">90 days</option></select>
        <span class="small">and larger than</span>
        <select id="rc-size" aria-label="Larger than" style="flex:0 0 auto;width:auto">
          <option value="">any size</option><option value="10M">10 MB</option><option value="100M">100 MB</option><option value="1G">1 GB</option></select>
        <span class="small">in</span><span id="rc-pick" class="small" style="display:flex;flex-wrap:wrap;gap:4px 10px"></span>
        <button id="rc-preview">Preview</button>
      </div>
      <div id="rc-folder-view" style="margin-top:10px"></div>
      <div id="rc-plan" style="margin-top:10px"></div>
    </div>`;
  document.getElementById("panels-main").appendChild(box);
  const $ = (id) => document.getElementById(id);
  const size = (n) => n >= 1e9 ? (n / 1e9).toFixed(2) + " GB" : n >= 1e6 ? (n / 1e6).toFixed(1) + " MB" : n >= 1e3 ? (n / 1e3).toFixed(0) + " kB" : n + " B";
  const day = (t) => t ? new Date(t * 1000).toLocaleDateString() : "–";
  let last = 0, info = null, plan = null, choices = null, viewing = null;
  const picked = new Set(["iq", "recordings"]);

  async function load() {
    last = Date.now();
    const r = await api("/api/recordings");
    if (!r.ok) return;
    info = await r.json();
    const d = info.disk;
    const pct = d ? Math.round(d.used / d.total * 100) : 0;
    $("rc-disk").innerHTML = `Data folder <code>${esc(info.data_dir)}</code>: ${info.count} recordings, ${size(info.bytes)}` +
      (d ? `. Disk ${pct}% full, ${size(d.free)} free of ${size(d.total)}
        <div style="height:6px;background:var(--line);border-radius:3px;margin-top:4px;max-width:420px"><div style="height:6px;width:${pct}%;border-radius:3px;background:${pct > 90 ? "var(--fail)" : pct > 75 ? "var(--warn)" : "var(--ok)"}"></div></div>` : "") +
      (info.truncated ? `<div class="warn">The bounded scan reached a safety limit. Counts marked ≥ are partial; cleanup is disabled for those folders.</div>` : "") +
      (info.allow_delete ? "" : `<div class="muted">Deleting is turned off here (recordings: allow_delete: false).</div>`);
    const shown = info.folders.filter((f) => f.exists);
    sdrbox.patch($("rc-folders"), shown.length
      ? "<tr><th>Folder</th><th>What</th><th>Recordings</th><th>Size</th><th>Oldest</th><th>Kept</th><th></th></tr>" +
        shown.map((f) => `<tr><td><code>${esc(f.name)}</code></td><td class="small">${esc(f.description)}</td><td>${f.truncated ? "≥" : ""}${f.count}</td>
          <td>${size(f.bytes)}</td><td class="small">${day(f.oldest)}</td><td>${f.protected || ""}</td>
          <td>${f.truncated ? `<span class="tag">partial</span> ` : ""}${f.count ? `<button class="small" data-view="${esc(f.name)}">Show</button>` : ""}</td></tr>`).join("")
      : `<tr><td class="empty">No recordings folders in ${esc(info.data_dir)} yet.</td></tr>`);
    $("rc-pick").innerHTML = shown.map((f) => `<label><input type="checkbox" data-folder="${esc(f.name)}" ${picked.has(f.name) ? "checked" : ""}> ${esc(f.name)}</label>`).join("") || `<span class="muted">no folders</span>`;
    $("rc-preview").disabled = !shown.length;
  }

  async function view(folder, sort = "oldest") {
    viewing = folder;
    const r = await api(`/api/recordings/items?folder=${encodeURIComponent(folder)}&sort=${sort}`);
    if (!r.ok) return;
    const {items, scan} = await r.json();
    const limited = scan && scan.truncated;
    const hasSigMF = items.some((i) => i.sigmf);
    const details = (i) => {
      if (!hasSigMF) return "";
      const freq = i.frequency === 0 ? "0 Hz" : hz(i.frequency) || "–";
      const rate = hz(i.sample_rate).replace("Hz", "S/s") || "–";
      const duration = i.seconds == null ? "–" : +i.seconds.toPrecision(6) + " s";
      return `<td>${esc(freq)}</td><td>${esc(rate)}</td><td>${esc(duration)}</td>`;
    };
    $("rc-folder-view").innerHTML = `<h3>${esc(folder)} <span class="muted small">${items.length} shown</span>
        <select id="rc-sort" class="small" aria-label="Sort">${["oldest", "newest", "largest"].map((s) => `<option ${s === sort ? "selected" : ""}>${s}</option>`).join("")}</select>
        <button class="small" id="rc-close">Close</button></h3>
      <div style="max-height:280px;overflow:auto"><table>
        <tr><th></th><th>Recording</th>${hasSigMF ? "<th>Frequency</th><th>Rate</th><th>Duration</th>" : ""}<th>Size</th><th>Changed</th><th></th></tr>
        ${items.map((i) => `<tr><td>${i.protected || i.recent ? "" : `<input type="checkbox" data-id="${esc(i.id)}" aria-label="Select ${esc(i.name)}">`}</td>
          <td class="small"><code>${esc(i.name)}</code>
            ${i.capture_id && sdrbox.openCapture ? `<br><a href="#p-captures" data-capture="${esc(i.capture_id)}">Open in Captures</a>` : ""}</td>
          ${details(i)}<td>${size(i.bytes)}</td><td class="small">${esc(sdrbox.when(i.modified))}</td>
          <td class="small">${i.recent ? `<span class="tag">being written</span>` : ""}${i.protected ? `<span class="tag">${esc(i.protected)}</span>` : ""}
            ${i.sigmf && i.protected !== "annotated" && i.protected !== ".keep folder" ? `<button class="small" data-keep="${esc(i.id)}" data-on="${i.protected === "kept" ? 0 : 1}">${i.protected === "kept" ? "Unkeep" : "Keep"}</button>` : ""}</td></tr>`).join("")}
      </table></div>
      ${limited ? `<div class="warn small">Partial scan (${esc(scan.reasons.join(", "))}); cleanup is disabled until the tree is within the documented limits.</div>` : ""}
      <div class="row"><button id="rc-sel-preview" ${limited ? "disabled" : ""}>Preview deleting the selected</button></div>`;
    $("rc-sort").addEventListener("change", (e) => view(folder, e.target.value));
    $("rc-close").addEventListener("click", () => { viewing = null; $("rc-folder-view").innerHTML = ""; });
    $("rc-sel-preview").addEventListener("click", () => {
      const ids = [...$("rc-folder-view").querySelectorAll("input[data-id]:checked")].map((c) => c.dataset.id);
      if (!ids.length) { $("rc-plan").innerHTML = `<div class="muted small">Tick the recordings to delete first.</div>`; return; }
      preview({folders: [folder], ids});
    });
  }

  async function preview(body) {
    choices = body;
    const r = await api("/api/recordings/preview", {method: "POST", json: body});
    const res = await r.json();
    if (!r.ok) { $("rc-plan").innerHTML = `<div class="err">${esc(res.detail || r.statusText)}</div>`; return; }
    plan = res;
    const sk = res.skipped;
    const left = [sk.protected ? `${sk.protected} kept` : "", sk.recent ? `${sk.recent} still being written` : ""].filter(Boolean).join(", ");
    $("rc-plan").innerHTML = res.count
      ? `<div class="card" style="border-color:var(--warn)">
          <b>${res.count} recordings, ${size(res.bytes)}</b> would be deleted${left ? ` <span class="muted small">(${left} left alone)</span>` : ""}.
          <div style="max-height:200px;overflow:auto;margin:6px 0"><table>${res.items.map((i) =>
            `<tr><td class="small"><code>${esc(i.folder)}/${esc(i.name)}</code></td><td class="small">${size(i.bytes)}</td><td class="small">${day(i.modified)}</td></tr>`).join("")}</table>
            ${res.count > res.items.length ? `<div class="muted small">… and ${res.count - res.items.length} more</div>` : ""}</div>
          <label class="small"><input type="checkbox" id="rc-sure"> These recordings are gone for good once deleted</label>
          <div class="row"><button class="primary" id="rc-delete" disabled style="background:var(--fail);border-color:var(--fail)">Delete ${res.count} recordings</button>
            <button id="rc-cancel">Cancel</button></div></div>`
      : `<div class="muted small">Nothing to delete with these choices${left ? ` (${left} left alone)` : ""}.</div>`;
    if (!res.count) return;
    $("rc-sure").addEventListener("change", (e) => { $("rc-delete").disabled = !e.target.checked || !info.allow_delete; });
    $("rc-cancel").addEventListener("click", () => { plan = null; $("rc-plan").innerHTML = ""; });
    $("rc-delete").addEventListener("click", remove);
  }

  async function remove() {
    const done = sdrbox.running($("rc-delete"), "Deleting");
    const r = await api("/api/recordings/delete", {method: "POST", json: {...choices, token: plan.token}});
    const res = await r.json();
    done();
    $("rc-plan").innerHTML = r.ok
      ? `<div class="small">Deleted ${res.deleted} recordings, freed ${size(res.freed_bytes)}.${res.errors.length ? `<div class="err">${res.errors.map(esc).join("<br>")}</div>` : ""}</div>`
      : `<div class="err">${esc(res.detail || r.statusText)}</div>`;
    plan = null;
    await load();
    if (viewing) view(viewing);
  }

  $("rc-folders").addEventListener("click", (e) => { const b = e.target.closest("button[data-view]"); if (b) view(b.dataset.view); });
  $("rc-pick").addEventListener("change", (e) => {
    const f = e.target.dataset.folder;
    if (f) { if (e.target.checked) picked.add(f); else picked.delete(f); }
  });
  $("rc-preview").addEventListener("click", () => {
    const folders = [...picked].filter((f) => info && info.folders.some((x) => x.name === f && x.exists));
    if (!folders.length) { $("rc-plan").innerHTML = `<div class="muted small">Pick at least one folder.</div>`; return; }
    preview({folders, older_than: $("rc-age").value, larger_than: $("rc-size").value || undefined});
  });
  $("rc-folder-view").addEventListener("click", async (e) => {
    const link = e.target.closest("a[data-capture]");
    if (link) {
      if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      sdrbox.openCapture(link.dataset.capture);
      return;
    }
    const b = e.target.closest("button[data-keep]");
    if (!b) return;
    b.disabled = true;
    const r = await api("/api/recordings/keep", {method: "POST", json: {id: b.dataset.keep, keep: b.dataset.on === "1"}});
    // A refused Keep (the file changed, or its metadata cannot be rewritten)
    // must say so: otherwise the recording silently stays unprotected.
    if (!r.ok) {
      const res = await r.json().catch(() => ({}));
      $("rc-plan").innerHTML = `<div class="err small">Keep failed: ${esc(res.detail || r.statusText)}</div>`;
    }
    view(viewing, $("rc-sort") ? $("rc-sort").value : "oldest");
    load();
  });
  sdrbox.panels.push({ render() { if (Date.now() - last > 60000 && !plan) return load(); } });
})();
