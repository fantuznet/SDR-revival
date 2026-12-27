// The covered space of the 3D reception map as a file for a 3D printer or for Blender
// (reachsolid.py makes it): a button beside "File for Google Earth" opens one row.
"use strict";
(window.sdrboxReach ||= []).push((r3) => {
  const {$, num, SHAPE} = r3, kml = $("r3-kml");
  const both = document.createElement("span");
  both.style.cssText = "display:flex;flex-wrap:wrap;align-items:center;gap:4px 14px";
  kml.before(both);
  both.append(kml);
  both.insertAdjacentHTML("beforeend", `<button class="small" id="r3-solid-open" aria-expanded="false" aria-controls="r3-solid" hidden>File for a 3D printer or Blender</button>`);
  both.parentElement.insertAdjacentHTML("afterend", `<div id="r3-solid" class="small" hidden style="margin-top:6px;border:1px solid var(--line);border-radius:8px;padding:8px 10px">
      <div class="row" style="flex-wrap:wrap;align-items:center;gap:8px 12px">
        <label>For <select id="r3-solid-format"><option value="stl">a 3D printer (STL)</option><option value="glb">Blender and other 3D programs (glTF)</option></select></label>
        <label data-for="stl">Shape <select id="r3-solid-shape">${["half", "most", "far"].map((k) => `<option value="${k}">${SHAPE.SHAPES[k]}</option>`).join("")}</select></label>
        <label data-for="stl">Largest side <select id="r3-solid-size">${[80, 120, 160, 200, 250].map((mm) => `<option value="${mm}"${mm === 120 ? " selected" : ""}>${mm} mm</option>`).join("")}</select></label>
        <label data-for="stl">Heights <select id="r3-solid-tall"><option value="0">as tall as prints well</option><option value="1"></option></select></label>
        <label data-for="glb" id="r3-solid-land-box"><input type="checkbox" id="r3-solid-land"> with terrain (it shows where the antenna stands)</label>
        <a id="r3-solid-get" download>Download the file</a>
      </div>
      <div class="muted" id="r3-solid-words" style="margin-top:6px"></div></div>`);
  const open = $("r3-solid-open"), row = $("r3-solid");
  const some = () => !!(r3.shape && r3.shape.far && r3.shape.far.outer.some((v) => v.some((km) => km > 0))) && !r3.survey && !window.SDRBOX_REPLAY && r3.view === "space";
  function show() {
    const there = some(), format = $("r3-solid-format").value, sure = there && r3.shape.missed, land = $("r3-solid-land");
    open.hidden = !there;
    row.hidden = !there || open.getAttribute("aria-expanded") !== "true";
    if (!there) return;
    for (const e of row.querySelectorAll("[data-for]")) e.hidden = e.dataset.for !== format;
    for (const o of $("r3-solid-shape").options) o.disabled = o.value !== "far" && !sure;
    if (!sure) $("r3-solid-shape").value = "far";
    $("r3-solid-tall").options[1].textContent = `×${num(r3.stretch)}, as in the picture`;
    if (!r3.data.terrain) { $("r3-solid-land-box").hidden = true; land.checked = false; }
    const stl = format === "stl", q = stl
      ? {format, shape: $("r3-solid-shape").value, size: $("r3-solid-size").value, stretch: $("r3-solid-tall").value === "1" ? r3.stretch : null}
      : {format, stretch: r3.stretch, terrain: land.checked ? "true" : null};
    $("r3-solid-get").href = `/api/reception/solid?${r3.query(q)}`;
    $("r3-solid-words").textContent = stl
      ? "The file lies on its head, because it prints without support that way. Turned over, the print stands on its foot, and the notch in the foot points north. The file holds no position, name or address."
      : land.checked ? "All shapes inside each other, an arrow to the north, and the land around. Anybody who knows the mountains can find the antenna with it: think of that before you pass the file on."
        : "All shapes inside each other, and an arrow to the north. The file holds no position, name or address.";
  }
  open.addEventListener("click", () => { open.setAttribute("aria-expanded", open.getAttribute("aria-expanded") !== "true"); show(); });
  row.addEventListener("change", show);
  $("r3-stretch").addEventListener("input", show);
  r3.on("show", show);
  r3.on("shape", show);
});
