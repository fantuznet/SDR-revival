// Shared by the main dashboard, traffic map, TX console, point page and touch kiosk.
function postDashboard(path, json) {
  return fetch(path, {
    method: "POST",
    headers: {"X-Sdrbox": "1", "Content-Type": "application/json"},
    body: JSON.stringify(json),
  });
}
const postDashboardToken = (token) => postDashboard("/api/login", {token: token.trim()});

// Who is logged in here, if that is needed. On a box with accounts (accounts.py) this also
// brings whoami.js: the name at the top, and controls greyed out that a role may not use.
let dashboardWhoFile = null;
async function dashboardAuth() {
  const auth = await (await fetch("/api/auth")).json().catch(() => ({}));
  if (auth.accounts || dashboardWhoFile) {
    dashboardWhoFile ||= new Promise((done) => {
      const file = document.createElement("script");
      file.src = "/static/whoami.js";
      file.onload = file.onerror = done;
      document.head.append(file);
    });
    dashboardWhoFile.then(() => document.dispatchEvent(new CustomEvent("sdrbox-auth", {detail: auth})));
  }
  return auth;
}

// A person's own new password. Why not, or "" when it is changed.
async function dashboardChoosePassword(old, next) {
  try {
    const response = await postDashboard("/api/account/password", {old, new: next});
    if (response.ok) return "";
    if (response.status === 429) return "Too many wrong passwords. Wait a moment and retry.";
    const answer = await response.json().catch(() => ({}));
    return answer.detail || "That failed (HTTP " + response.status + ").";
  } catch {
    return "Cannot reach the dashboard. Check the connection and retry.";
  }
}

// fetch() for the box's answers; `ask` shows the login form when the box refuses one.
// A slow box can refuse what the page asked before the last login only after it. That
// refusal says nothing about the login since: it must not bring the form back.
let dashboardLogins = 0;
async function dashboardFetch(url, options, ask) {
  const logins = dashboardLogins;
  const response = await fetch(url, options);
  if (response.status === 403) document.dispatchEvent(new Event("sdrbox-refused"));
  if (response.status !== 401) return response;
  if (logins === dashboardLogins) ask();
  throw new Error("login required");
}

function bindDashboardLogin(onSuccess) {
  const panel = document.getElementById("login");
  const input = document.getElementById("login-token");
  const error = document.getElementById("login-err");
  const submit = panel.querySelector("button[type=submit]");
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.setAttribute("aria-controls", input.id);
  function reveal(visible) {
    input.type = visible ? "text" : "password";
    toggle.textContent = visible ? "Hide token" : "Show token";
  }
  reveal(false);
  toggle.addEventListener("click", () => reveal(input.type === "password"));
  input.after(toggle);
  // Remask when leaving the page, including on back/forward cache restores.
  window.addEventListener("pagehide", () => reveal(false));
  document.addEventListener("visibilitychange", () => { if (document.hidden) reveal(false); });

  const help = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Trouble signing in?";
  const command = document.createElement("code");
  command.textContent = "sudo systemctl restart sdrbox";
  help.append(summary, "Paste the full line, including any - or _ characters. Check for an old saved password. " +
    "If the token changed, restart the dashboard on the box when the radios are idle: ", command,
    ". With a custom --token-file, ask the operator for that token. Keep it private.");
  input.form.append(help);

  // On a box with accounts people log in by name; the token stays, behind a link. Whoever
  // comes with a password that somebody made for them chooses their own first.
  const tokenHint = input.form.querySelector(".muted.small");
  const named = document.createElement("div");
  named.id = "login-named";
  named.hidden = true;
  named.innerHTML = `<div class="muted small" id="login-say" role="status"></div>
    <label>Name<input id="login-name" type="text" autocomplete="username" autocapitalize="off" spellcheck="false" maxlength="32"></label>
    <label>Password<input id="login-password" type="password" autocomplete="current-password" maxlength="200"></label>
    <div id="login-own" hidden>
      <label>New password<input id="login-new" type="password" autocomplete="new-password" maxlength="200"></label>
      <label>New password again<input id="login-again" type="password" autocomplete="new-password" maxlength="200"></label></div>`;
  error.before(named);
  const other = document.createElement("button");
  other.type = "button";
  other.id = "login-other";
  other.className = "link";
  other.hidden = true;
  input.form.append(other);
  const get = (id) => named.querySelector("#" + id);
  let mode = "token", accounts = false, preferToken = false;
  function show(next, focus = true) {
    mode = next;
    const token = mode === "token", own = mode === "own";
    for (const el of [tokenHint, input, toggle, help]) if (el) el.hidden = !token;
    input.required = token;
    named.hidden = token;
    get("login-name").parentElement.hidden = get("login-password").parentElement.hidden = own;
    get("login-own").hidden = !own;
    get("login-say").textContent = own
      ? "Welcome, " + get("login-name").value.trim().toLowerCase() + ". Choose a password of your own, at least 10 characters."
      : "";
    for (const id of ["login-name", "login-password"]) get(id).required = mode === "name";
    for (const id of ["login-new", "login-again"]) get(id).required = own;
    other.hidden = !accounts || own;
    other.textContent = token ? "Log in with your name instead" : "Use the box token instead";
    submit.textContent = own ? "Save and go on" : "Log in";
    if (focus && !panel.hidden) (token ? input : own ? get("login-new") : get("login-name")).focus();
  }
  other.addEventListener("click", () => {
    preferToken = mode === "name";
    error.textContent = "";
    show(preferToken ? "token" : "name");
  });
  // Pages open the form by taking `hidden` away: then ask which one this box needs.
  let asked = 0;
  async function which() {
    const turn = ++asked;
    const auth = await dashboardAuth().catch(() => null);
    if (turn !== asked || panel.hidden || !auth || mode === "own") return;
    accounts = !!auth.accounts;
    other.hidden = !accounts;
    if (auth.token === false) preferToken = false;
    const next = accounts && !preferToken ? "name" : "token";
    if (next !== mode) show(next);
    if (auth.token === false) other.hidden = true;
  }
  new MutationObserver(() => {
    if (panel.hidden) return;
    if (mode === "own") show("name");
    which();
  }).observe(panel, {attributes: true, attributeFilter: ["hidden"]});
  if (!panel.hidden) which();

  function done() {
    dashboardLogins++;
    input.value = "";
    for (const id of ["login-password", "login-new", "login-again"]) get(id).value = "";
    help.open = false;
    panel.hidden = true;
    if (mode === "own") show("name", false);
    if (accounts) dashboardAuth().catch(() => {});
    onSuccess();
  }
  async function byName() {
    const name = get("login-name").value, password = get("login-password").value;
    if (mode === "own") {
      if (get("login-new").value !== get("login-again").value) return "The two passwords are not the same.";
      const why = await dashboardChoosePassword(password, get("login-new").value);
      if (!why) done();
      return why;
    }
    const response = await postDashboard("/api/login", {name, password});
    if (response.ok) {
      if ((await response.json()).fresh) show("own"); else done();
      return "";
    }
    const wait = +response.headers.get("retry-after") || 1;
    return ({
      401: "Wrong name or password. An admin of this box can make you a new password.",
      403: "Open the dashboard directly on the box’s own address.",
      429: `Too many wrong passwords. Wait ${wait} s and retry.`,
    })[response.status] || "Login failed (HTTP " + response.status + ").";
  }

  input.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    if (mode !== "token") {
      submit.disabled = true;
      error.textContent = "";
      try { error.textContent = await byName(); }
      catch { error.textContent = "Cannot reach the dashboard. Check the connection and retry."; }
      finally { submit.disabled = false; }
      return;
    }
    reveal(false);
    input.value = input.value.trim();
    if (!input.value) {
      error.textContent = "Paste the dashboard token first.";
      input.focus();
      return;
    }
    submit.disabled = true;
    error.textContent = "";
    try {
      const response = await postDashboardToken(input.value);
      if (!response.ok) {
        error.textContent = ({
          401: "Wrong token. Check the full line from the box.",
          403: "Open the dashboard directly on the box’s own address.",
          429: "Too many login attempts. Wait a moment and retry.",
        })[response.status] || "Login failed (HTTP " + response.status + ").";
        input.focus();
        return;
      }
    } catch {
      error.textContent = "Cannot reach the dashboard. Check the connection and retry.";
      return;
    } finally {
      submit.disabled = false;
    }
    done();
  });
}
