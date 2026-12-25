// First run (sdrbox/firstrun.py): this box has no radios yet. The button looks
// for them; when there are any, the setup wizard runs on the box and sdrbox
// comes back with stations for them.
(() => {
  const {api} = sdrbox;
  const box = document.createElement("div");
  box.className = "card";
  box.id = "fr-card";
  box.style.marginBottom = "16px";
  box.innerHTML = `<h2 style="margin-top:0">No radios found yet</h2>
    <p style="margin:0 0 10px">Plug your radios into this box, wait a few seconds and press the button.
      It finds them and sets up a first station for each.</p>
    <div class="row" style="flex-wrap:wrap;align-items:center">
      <button class="primary" id="fr-find" style="flex:none">Find radios</button>
      <span id="fr-say" class="small" role="status"></span>
    </div>`;
  document.getElementById("main-col").prepend(box);
  document.getElementById("rescan").hidden = true;  // looks only for radios of the stations file
  const button = document.getElementById("fr-find"), line = document.getElementById("fr-say");
  const say = (text, bad) => { line.textContent = text; line.className = bad ? "small err" : "small"; };
  const later = (ms) => new Promise((done) => setTimeout(done, ms));

  // sdrbox restarts with the new stations file: ask until that one answers.
  async function restarted() {
    for (let i = 0; i < 60; i++) {
      await later(2000);
      try {
        const r = await fetch("/api/firstrun", {cache: "no-store"});
        if (r.ok && !(await r.json()).pending) return true;
      } catch (e) { /* restarting */ }
    }
    return false;
  }

  button.addEventListener("click", async () => {
    const done = sdrbox.running(button, "Looking");
    say("");
    try {
      const r = await api("/api/firstrun/find", {method: "POST"});
      const res = await r.json().catch(() => ({}));
      if (!r.ok) { say(res.detail || r.statusText, true); return; }
      say((res.queued ? `Found ${res.found.join(", ")}. ` : "") + res.message);
      if (!res.queued) return;
      if (await restarted()) location.reload();
      else say("The setup did not finish. On the box, journalctl -u sdrbox-firstboot says why.", true);
    } catch (e) { /* login form shown */ } finally { done(); }
  });
  sdrbox.panels.push({render() {}});
})();
