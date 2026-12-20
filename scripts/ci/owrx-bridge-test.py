"""Exercise the real bridge against the CI-only OpenWebRX+ compose fixture."""

import json
import os
import secrets
import sys
import time
from pathlib import Path

from sdrbox.config import DeviceSpec, Station

from sdrbox import openwebrx as ow


def fixture(name):
    station = Station("test", name, "openwebrx", profiles=("2m",))
    radio = DeviceSpec(name, {"driver": "rtlsdr", "serial": "ci-only"})
    entry, _ = ow.render_device(station, radio, None, ow.BridgeConfig())
    entry["enabled"] = False
    manual = {**entry, "name": "Manual entry", "device": "ci-untouched"}
    return ow.merge(
        {"receiver_name": name, "sdrs": {"manual": manual}}, {ow.device_id(name): entry}
    )


def check(root, endpoint):
    settings = root / "state" / "settings.json"
    login = root / "login"
    expected = fixture(root.name)
    if endpoint == "seed":
        settings.parent.mkdir()
        settings.write_text(json.dumps(expected))
        # Only state/ is mounted. Keep the login outside the container.
        login.touch(mode=0o600, exist_ok=False)
        login.write_text(secrets.token_urlsafe(24))
        return

    if not endpoint.startswith("127.0.0.1:"):
        raise RuntimeError("expected an isolated IPv4 loopback mapping")
    client = ow.OwrxClient(
        ow.BridgeConfig(url=f"http://{endpoint}", login_user="ci-user", login_password_file=login)
    )
    deadline = time.monotonic() + 60
    while (count := client.listeners()) is None:
        if time.monotonic() >= deadline:
            raise RuntimeError("no OpenWebRX+ listener metric within one minute")
        time.sleep(1)
    if count != 0 or ow.read_settings(settings) != expected:
        raise RuntimeError("refusing to change an unexpected or occupied fixture")

    def session_status(cookie=None):
        return client._open("/settings/sdr", time.monotonic() + client.timeout, cookie=cookie)[0]

    if session_status() not in (301, 302, 303):
        raise RuntimeError("settings did not require login")
    # An independent admin session must survive the bridge's login and logout.
    cookie = client._login(time.monotonic() + client.timeout)
    try:
        if session_status(cookie) != 200:
            raise RuntimeError("the server did not accept its own session cookie")
        target = ow.device_id(root.name)
        ok, detail = client.remove([target])
        if not ok:
            raise RuntimeError(detail)
        del expected["sdrs"][target]
        if ow.read_settings(settings) != expected:
            raise RuntimeError("wrong device or unrelated setting changed")
        if session_status(cookie) != 200 or client.listeners() != count:
            raise RuntimeError("another session or the listener count changed")
    finally:
        client._open("/logout", time.monotonic() + client.timeout, cookie=cookie)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
        or root.parent != Path(os.environ["RUNNER_TEMP"]).resolve()
        or not root.name.startswith("owrx-ci-")
    ):
        sys.exit("requires the disposable GitHub Actions fixture")
    check(root, sys.argv[2])
