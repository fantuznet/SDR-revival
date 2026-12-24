// Feature menus: every receiver's dropdown lists, under its own stations,
// everything that radio can do (from the capability table, /api/status
// "features", with the names in "feature_names"). What the hardware cannot do stays in the list, greyed out
// with the reason, so the menu also shows what each radio is for.
(() => {
  const {esc, post} = sdrbox;

  // Extra <optgroup>s for the device select of `dev` (a /api/status device).
  // `pick` is the value the select shows. Deterministic, so the live update
  // can patch it in place.
  sdrbox.featureOptions = (status, dev, pick) => {
    const entry = (status.features || {})[dev.name];
    if (!entry) return "";
    const groups = [];
    const names = status.feature_names || {};
    for (const own of entry.features) {
      const f = {...names[own.id], ...own};
      let g = groups.find((x) => x.name === f.group);
      if (!g) groups.push(g = {name: f.group, items: []});
      g.items.push(f);
    }
    const opt = (f) => {
      const value = "feature:" + f.id;
      const note = f.ok ? (f.why ? " · " + f.why : "") : " · " + f.why;
      return `<option value="${esc(value)}" ${f.ok ? "" : "disabled"} title="${esc(f.why || "")}" ${value === pick ? "selected" : ""}>${esc(f.label)}${esc(note)}</option>`;
    };
    const facts = entry.hardware.map((line, i) => `<option value="info:${i}" disabled>${esc(line)}</option>`).join("");
    return groups.map((g) => `<optgroup label="${esc(g.name)}">${g.items.map(opt).join("")}</optgroup>`).join("") +
      `<optgroup label="About this radio">${facts}</optgroup>`;
  };

  // What the select shows for a running quick station ("adsb@hackrf").
  sdrbox.featurePick = (dev) => {
    const a = dev.active || "";
    return a.endsWith("@" + dev.name) ? "feature:" + a.slice(0, -dev.name.length - 1) : a;
  };

  sdrbox.startFeature = (device, id) => {
    const d = encodeURIComponent(device);
    if (id === "explore") return post(`/api/devices/${d}/free`);
    if (id === "spectrum") {
      const src = document.getElementById("sp-source"), card = document.getElementById("sp-card");
      if (!src || !card) {
        // The receiver menu lives on Overview. Keep the receiver name
        // in the fragment so it stays out of HTTP requests and logs.
        location.assign(sdrboxNav.href("spectrum") + "#p-live-spectrum?radio=" + d);
        return;
      }
      const want = "device:" + device, o = [...src.options].find((x) => x.value === want);
      if (o && !o.disabled) { src.value = want; src.dispatchEvent(new Event("change")); }
      else document.getElementById("error").textContent =
        `Spectrum: ${o ? o.title || "radio busy" : "radio not available"}. Press Free first, then Start in the spectrum panel.`;
      card.scrollIntoView({behavior: "smooth", block: "start"});
      return;
    }
    return post(`/api/devices/${d}/features/${encodeURIComponent(id)}/start`);
  };

  sdrbox.panels.push({render() {}});
})();
