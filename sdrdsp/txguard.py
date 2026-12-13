"""Ask sdrbox to pause nearby receive radios before a transmission.

`sdrdsp tx-test` calls begin() before it keys up and end() when it is done
(see sdrbox's tx_guard). Only the standard library, so it works wherever
sdrdsp runs. The token is read from $SDRBOX_TOKEN or /etc/sdrbox/token when
sdrbox requires a login.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8080"
TOKEN_FILE = Path("/etc/sdrbox/token")


class GuardUnavailable(RuntimeError):
    pass


def _token(token_file: Path = TOKEN_FILE) -> str | None:
    if tok := os.environ.get("SDRBOX_TOKEN"):
        return tok.strip()
    try:
        return token_file.read_text().strip() or None
    except OSError:
        return None


def _post(url: str, path: str, body: dict, opener=urllib.request.urlopen, token=None) -> dict:
    req = urllib.request.Request(
        url.rstrip("/") + path,
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "X-Sdrbox": "1"},
    )
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with opener(req, timeout=15) as resp:
            return json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raise GuardUnavailable(f"sdrbox answered {exc.code} on {path}") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise GuardUnavailable(f"sdrbox not reachable at {url}: {exc}") from None


def begin(url: str, freq: float, device: str, seconds: float, opener=urllib.request.urlopen):
    body = {"freq": int(freq), "device": device, "seconds": seconds}
    return _post(url, "/api/tx/begin", body, opener, _token())


def end(url: str, opener=urllib.request.urlopen) -> dict:
    return _post(url, "/api/tx/end", {}, opener, _token())
