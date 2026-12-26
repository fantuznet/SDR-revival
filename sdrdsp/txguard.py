"""Ask sdrbox to pause nearby receive radios before a transmission.

`sdrdsp tx-test` calls begin() before it keys up and end() when it is done
(see sdrbox's tx_guard). Only the standard library, so it works wherever
sdrdsp runs. The token is read from $SDRBOX_TOKEN or /etc/sdrbox/token when
sdrbox requires a login.
"""

from __future__ import annotations

import json
import math
import os
import ssl
import urllib.error
import urllib.request
from pathlib import Path

from .boxpaths import native

DEFAULT_URL = "https://127.0.0.1:8080"
TOKEN_FILE = native("/etc/sdrbox/token")
CA_FILE = native("/etc/sdrbox/tls/server.crt")


class GuardUnavailable(RuntimeError):
    pass


def _token(token_file: Path = TOKEN_FILE) -> str | None:
    if tok := os.environ.get("SDRBOX_TOKEN"):
        return tok.strip()
    try:
        return token_file.read_text().strip() or None
    except OSError:
        return None


def _urlopen(request, timeout: float):
    """Verify HTTPS with the explicit operator CA or packaged leaf cert."""
    if request.full_url.startswith("https://"):
        configured = os.environ.get("SDRBOX_CA_CERT")
        cafile = Path(configured) if configured else CA_FILE
        if configured and not cafile.is_file():
            raise OSError(f"SDRBOX_CA_CERT is not a readable file: {cafile}")
        context = ssl.create_default_context(cafile=str(cafile) if cafile.is_file() else None)
        return urllib.request.urlopen(request, timeout=timeout, context=context)
    return urllib.request.urlopen(request, timeout=timeout)


def _post(url: str, path: str, body: dict, opener=None, token=None) -> dict:
    req = urllib.request.Request(
        url.rstrip("/") + path,
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "X-Sdrbox": "1"},
    )
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with (opener or _urlopen)(req, timeout=15) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raise GuardUnavailable(f"sdrbox answered {exc.code} on {path}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise GuardUnavailable(f"sdrbox not reachable at {url}: {exc}") from None


def begin(url: str, freq: float, device: str, seconds: float, opener=None, span=None):
    """`span` (low, high): everything that goes on air, the LO leak included."""
    body = {"freq": int(freq), "device": device, "seconds": seconds}
    if span is not None:
        body["low"], body["high"] = math.floor(span[0]), math.ceil(span[1])
    return _post(url, "/api/tx/begin", body, opener, _token())


def end(url: str, opener=None) -> dict:
    return _post(url, "/api/tx/end", {}, opener, _token())


def told(back: dict) -> list[str]:
    """What end() answered, for the terminal: who came back, who did not and why."""
    return [
        f"resumed {', '.join(back.get('resumed') or []) or 'none'}",
        *(
            f"{name} stays stopped, {other} uses its radio now"
            for name, other in (back.get("left") or {}).items()
        ),
        *(f"{name} did not start again: {why}" for name, why in (back.get("errors") or {}).items()),
    ]
