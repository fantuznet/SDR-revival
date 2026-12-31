// Who is logged in, on every page of a box with accounts (accounts.py): the name at the
// top, "Change password", and controls that this person may not use are greyed out and
// say which role they need. On a box without accounts this file does nothing.
//
// The server decides (access.py): this only saves people a press that it would refuse.
// A control that is missing here still works for who may use it, and shows the server's
// refusal to everybody else.
"use strict";
const dashboardWho = (() => {
  // Selector -> what it needs. tests/test_access.py checks that each one still exists.
  const CONTROLS = {
    operate: `
      #rescan
      #overview [data-action="start"], #overview [data-action="stop"], #overview [data-action="free"], #overview [data-action="log"]
      #gnss-start, #gnss-stop
      #rp-form button.primary, #p-who-gets-which-radio [data-book], #p-who-gets-which-radio [data-more], #p-who-gets-which-radio [data-over]
      #p-schedule [data-schedule]
      #p-sensors [data-edit], #p-sensors [data-save], #p-sensors [data-hide]
      #tt-start, #tt-stop, #tt-scan, #tt-cancel, #tt-demo
      #dmr-start, #dmr-stop, #dmr-networks, #dmr-scan, #dmr-demo, #dmr-cancel
      #nw-start, #nw-plan, #nw-stop
      #sw-add-btn, #sw-heard-add, #p-station-watch button.small
      #dt-run, #dt-save, #dt-demo
      #p-satellites-worth-recording button[aria-label^="Record "], #p-satellites-worth-recording button[aria-label^="Do not record "], #p-satellites-worth-recording button[aria-label^="Let the schedule "]
      #p-satellite-pictures button[aria-label^="Decode "]
      #p-weather-satellites button[aria-label^="Record "], #p-weather-satellites button[aria-label^="Leave out "]
      #p-gps [data-gps-snap], #p-gps [data-gps-fix], #p-gps [data-gps-cancel]
      #tdoa-run, #tdoa-hunt
      #p-gadgets [data-fox]
      #fx-go, #fx-stop, #fx-mark, #fx-take, #fx-auto, #fx-drop, #p-fox-hunt [data-forget]
      #sp-go, #sp-stop
      #rm-find, #rm-fetch, #rm-wifi-go, #rm-wigle-go, #rm-m-refresh, #rm-m-go, #rm-m-walk, #rm-terrain-fetch, #rm-terrain-stop, #p-rf-map [data-register]
      #sv-start, #sv-finish, #sv-abandon
      #fm-start, #fm-stop
      #p-gain-sensitivity [data-tune], #p-gain-sensitivity [data-calibrate], #p-gain-sensitivity [data-ampcheck], #p-gain-sensitivity [data-cancel], #p-gain-sensitivity [data-pin], #p-gain-sensitivity [data-unpin]
      #cal-start, #cal-stop
      #clk-probe, #clk-proof-cancel, #clk-proof button
      #cs-save
      #hw-refresh, #p-ham-info [data-downlinks]
      #wb-replay, #wb-run-stop, #wb-ann, #wb-ann-rm, #p-captures [data-stop]
      #p-clean-up-recordings [data-keep]
      #iv-cancel, #iv-demo, #iv-run, #iv-start, #iv-stop
      #cu-go, #cu-cancel
      #p-fleet-stations [data-act]
      #p-steps [data-tick], #p-steps [data-untick], #gb-tick
      #p-field-tests [data-note]
      #r3-get
      [data-online]
      #m-go, #act, #s-done, #s-cancel, [data-half], [data-do="bearing"], [data-loud], #a-tune
      #receivers [data-act="start"], #receivers [data-act="stop"], #lv-stop, #health-run
      #audit-history
    `,
    manage: `
      #p-openwebrx-bridge .row button
      #ap-recover, #ap-usb, #ap-rules, #ap-test, #p-automation [data-rule]
      #ab-reset, [data-meter="zero"]
      #gps-moves, #p-gps [data-gps-use], #p-gps [data-gps-apply]
      #rm-save, #rm-import-go, #rm-ham-import, #rm-wigle-forget, #rm-terrain-clear, #rm-hearham-fetch, #rm-hearham-auto, #rm-hearham-forget, #rm-oevsv-fetch, #rm-oevsv-auto, #rm-oevsv-forget, #p-rf-map [data-forget], #p-rf-map [data-by-hand]
      #p-antenna-survey [data-del]
      #r3-new, #r3-restart
      #gn-policy-save, #p-gain-sensitivity [data-forget]
      #cal-save
      #hw-save, #hw-forget, #hw-restart
      #rc-preview, #rc-sel-preview, #rc-delete
      #calls-test, #p-clear-calls button[aria-label="End test mode"], #p-clear-calls button[aria-label^="Delete "]
      #sy-bk-now, #sy-dr-go, #sy-al-test, #p-sys-backups [data-verify], #p-sys-backups [data-plan]
      #on-offline, #on-releases
      #fr-find
      #p-fleet-boxes [data-keep]
      #p-field-tests [data-drop]
      #gps-save
    `,
    transmit: `
      #arm, #fire, #look-run, #gps-dismiss
    `,
  };
  const WHY = {
    operate: "This needs the operator role. An admin of this box can give it to you.",
    manage: "This needs the admin role.",
    transmit: "This needs a person with the right to transmit. It is given on the box: sudo sdrbox user transmit <name> --callsign <call>",
  };
  const ROLES = {
    viewer: "You see maps, decodes and reports. Pager texts and recorded calls are not shown.",
    operator: "You also start and stop stations, book radios and record.",
    admin: "You also change stations and settings, and add people.",
  };
  const list = (text) => text.split("\n").map((l) => l.trim()).filter(Boolean).join(", ");
  const lacks = [];  // [selector, why] for what this person may not do
  let seen = null;   // who this page was drawn for
  let you = null;

  const style = document.createElement("style");
  document.head.append(style);

  const note = document.createElement("div");
  note.id = "who-note";
  note.setAttribute("role", "status");
  let gone = 0;
  function say(text) {
    if (!note.isConnected) document.body.append(note);
    note.textContent = text;
    note.classList.add("on");
    clearTimeout(gone);
    gone = setTimeout(() => note.classList.remove("on"), 6000);
  }

  const reason = (target) => {
    if (!lacks.length || !target || !target.closest) return "";
    for (const [selector, why] of lacks) if (target.closest(selector)) return why;
    return "";
  };
  function stop(event) {
    // Enter in a form presses its button.
    const target = event.type === "submit"
      ? event.submitter || event.target.querySelector("button.primary, button[type=submit]") : event.target;
    const why = reason(target);
    if (!why) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    say(why);
  }
  for (const kind of ["click", "submit"]) document.addEventListener(kind, stop, true);
  // The reason also where somebody points or tabs to, before any press.
  for (const kind of ["pointerover", "focusin"]) document.addEventListener(kind, (event) => {
    const why = reason(event.target);
    if (!why) return;
    const control = event.target.closest(lacks.map((l) => l[0]).join(", "));
    if (control.title !== why) control.title = why;
    control.setAttribute("aria-disabled", "true");
  }, true);

  // -- the account of whoever is logged in ---------------------------------------
  function dialog() {
    let box = document.getElementById("who-dlg");
    if (!box) {
      box = document.createElement("dialog");
      box.id = "who-dlg";
      box.setAttribute("aria-labelledby", "who-title");
      box.innerHTML = `<h3 id="who-title"></h3><p class="muted small" id="who-role"></p>
        <form id="who-form"><input type="text" name="username" autocomplete="username" hidden>
          <label>Present password<input id="who-old" type="password" autocomplete="current-password" required></label>
          <label>New password<input id="who-new" type="password" autocomplete="new-password" minlength="10" maxlength="200" required></label>
          <label>New password again<input id="who-again" type="password" autocomplete="new-password" required></label>
          <div class="muted small">At least 10 characters. Your logins in other browsers end.</div>
          <div class="err" id="who-err" role="alert"></div>
          <div class="actions"><button class="left" type="button" id="who-out">Log out</button><button type="button" id="who-close">Close</button><button class="primary" type="submit">Change password</button></div></form>`;
      document.body.append(box);
      const get = (id) => box.querySelector("#" + id);
      get("who-close").onclick = () => box.close();
      get("who-out").onclick = () => { box.close(); document.getElementById("logout").click(); };
      box.addEventListener("close", () => get("who-form").reset());
      get("who-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = box.querySelector("button[type=submit]"), err = get("who-err");
        err.textContent = "";
        if (get("who-new").value !== get("who-again").value) { err.textContent = "The two new passwords are not the same."; return; }
        button.disabled = true;
        try {
          const why = await dashboardChoosePassword(get("who-old").value, get("who-new").value);
          if (why) { err.textContent = why; return; }
          box.close();
          say("Your password is changed.");
        } finally { button.disabled = false; }
      });
    }
    box.querySelector("#who-title").textContent = you.name;
    box.querySelector("[name=username]").value = you.name;
    box.querySelector("#who-role").textContent = `${you.role}. ${ROLES[you.role] || ""}${you.callsign ? ` You may transmit; the log shows ${you.callsign}.` : ""}`;
    box.querySelector("#who-err").textContent = "";
    if (!box.open) box.showModal();
  }

  function top() {
    const logout = document.getElementById("logout");
    if (!logout) return;  // the kiosk has no header
    let me = document.getElementById("who-me"), change = document.getElementById("who-change");
    if (!me) {
      me = document.createElement("button");
      me.id = "who-me"; me.type = "button";
      me.onclick = () => (you.name ? dialog() : say("Logged in with the box token: it opens everything except the transmitter."));
      change = document.createElement("button");
      change.id = "who-change"; change.type = "button"; change.textContent = "Change password";
      change.onclick = dialog;
      if (logout.classList.contains("small")) for (const b of [me, change]) b.className = "small";
      logout.before(me, change);
    }
    me.hidden = !you;
    change.hidden = !you || !you.name;
    // On a phone the name opens both, "Change password" and "Log out".
    document.body.classList.toggle("who-named", !!you && !!you.name);
    if (!you) return;
    me.textContent = you.name || "box token";
    me.title = you.name ? `Logged in as ${you.name}, ${you.role}` : "Logged in with the box token";
  }

  function draw(auth) {
    you = auth.accounts && auth.ok && auth.you ? auth.you : null;
    const now = auth.ok ? JSON.stringify([!!auth.accounts, you && [you.name, you.role, you.may]]) : null;
    if (now && seen && now !== seen) {
      // Somebody else, or another role: what is on the page was made for the one before.
      location.reload();
      return;
    }
    seen = now || seen;
    lacks.length = 0;
    if (you) for (const [right, text] of Object.entries(CONTROLS)) if (!you.may.includes(right)) lacks.push([list(text), WHY[right]]);
    style.textContent = lacks.map(([selector]) => `:is(${selector}) { opacity: .45; cursor: not-allowed; }`).join("\n");
    top();
  }
  let asking = null;
  function refresh() {
    return asking ||= fetch("/api/auth").then((r) => r.json()).then(draw).catch(() => {}).finally(() => { asking = null; });
  }
  document.addEventListener("sdrbox-login", refresh);
  document.addEventListener("sdrbox-refused", refresh);  // perhaps a role has changed since
  document.addEventListener("visibilitychange", () => { if (!document.hidden && you) refresh(); });
  if (!window.SDRBOX_REPLAY) refresh();
  return {refresh, say};
})();
