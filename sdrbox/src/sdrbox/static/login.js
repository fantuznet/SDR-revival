// Shared by the main dashboard, traffic map, TX console and touch kiosk.
function postDashboardToken(token) {
  return fetch("/api/login", {
    method: "POST",
    headers: {"X-Sdrbox": "1", "Content-Type": "application/json"},
    body: JSON.stringify({token: token.trim()}),
  });
}

// fetch() for the box's answers; `ask` shows the login form when the box refuses one.
// A slow box can refuse what the page asked before the last login only after it. That
// refusal says nothing about the login since: it must not bring the form back.
let dashboardLogins = 0;
async function dashboardFetch(url, options, ask) {
  const logins = dashboardLogins;
  const response = await fetch(url, options);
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

  input.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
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
    dashboardLogins++;
    input.value = "";
    help.open = false;
    panel.hidden = true;
    onSuccess();
  });
}
