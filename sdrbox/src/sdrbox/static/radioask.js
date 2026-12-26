// A start that would cut something short is answered with a question first
// (manager.RadioKept, docs/radio-plan.md): a planned recording, somebody's booking,
// what a person at another computer started. The box says what it is about in the
// header X-Sdrbox-Kept; the same request with X-Sdrbox-Radio is the answer.
//
// window.sdrboxAskFirst(response, options) shows the question and resolves to
// "take", "after" or "" (leave it, or there was nothing to ask). The api() of a
// page sends its request again with the answer.
window.sdrboxAskFirst = (() => {
  let open = null;

  function ask(kept, text) {
    const dialog = document.createElement("dialog");
    dialog.id = "radio-ask";
    dialog.style.cssText = "border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--text);padding:18px;width:min(460px,94vw)";
    dialog.setAttribute("aria-labelledby", "radio-ask-title");
    const part = (tag, content, more = {}) => Object.assign(document.createElement(tag), {textContent: content, ...more});
    const at = kept.until && new Date(kept.until).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
    const row = part("div", "");
    row.style.cssText = "display:flex;flex-wrap:wrap;gap:8px;margin-top:14px";
    const choice = (value, label, more) => row.append(part("button", label, {type: "button", value, ...more}));
    choice("", "Leave it", {className: "primary", autofocus: true});
    if (kept.after) choice("after", at ? `Start it at ${at}` : "Start it afterwards");
    choice("take", "Take the radio now");
    dialog.append(part("h3", `${kept.radio} is in use`, {id: "radio-ask-title"}), part("div", text + "."), row);
    document.body.append(dialog);
    return new Promise((done) => {
      row.addEventListener("click", (e) => { if (e.target.value !== undefined && e.target !== row) dialog.close(e.target.value); });
      dialog.addEventListener("close", () => { dialog.remove(); open = null; done(dialog.returnValue || ""); });
      dialog.showModal();
    });
  }

  return async (response, opts = {}) => {
    const head = response.status === 409 && response.headers.get("X-Sdrbox-Kept");
    if (!head || opts.ask === false || (opts.headers || {})["X-Sdrbox-Radio"] || open) return "";
    let kept, text;
    try { kept = JSON.parse(head); text = (await response.clone().json()).detail; } catch { return ""; }
    if (!kept.radio || kept.later) return "";
    open = ask(kept, String(text || ""));
    return open;
  };
})();
