"""An update replaces an unversioned script between ordinary page visits."""

import os
import threading
import time

import pytest
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager
from test_dashboard import EXAMPLE, free_port, playwright

from sdrbox import config, web

uvicorn = pytest.importorskip("uvicorn")


def test_next_visit_uses_updated_script(tmp_path, monkeypatch):
    # Playwright routing disables the HTTP cache. Serve a private copy of the
    # page through the dashboard's own static mount, with no interception.
    monkeypatch.setattr(web, "STATIC", tmp_path)
    (tmp_path / "index.html").write_text('<script src="/static/test.js"></script>')
    script = tmp_path / "test.js"
    script.write_text('document.title = "old"')
    yesterday = time.time() - 86400  # old enough for heuristic caching
    os.utime(script, (yesterday, yesterday))
    app = web.create_app(Manager(config.load(EXAMPLE), SimulatedBackend()), autostart=False)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{port}/")
            assert page.title() == "old"
            # Reproducible packages can have the same timestamps and byte
            # counts even when the scripts changed. Replace as an upgrade does.
            replacement = tmp_path / "next.js"
            replacement.write_text('document.title = "new"')
            os.utime(replacement, (yesterday, yesterday))
            assert replacement.stat().st_size == script.stat().st_size
            replacement.replace(script)
            page.goto(f"http://127.0.0.1:{port}/spectrum")
            assert page.title() == "new"
            browser.close()
    finally:
        server.should_exit = True
        thread.join(10)
        assert not thread.is_alive()
