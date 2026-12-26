import os
import sys

from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.processio import MAX_LINE_BYTES
from sdrbox.web import create_app

from sdrbox import health
from sdrbox import metrics as mx


def ext_for(manager, tmp_path, **kw):
    e = mx.MetricsExtension(manager, data_dir=tmp_path, kernel_cmd=None, **kw)
    e.attach(manager)
    return e


def test_overflow_patterns():
    hits = [
        "O",
        "OOOO",
        " D ",
        "SoapySDR: overflow",
        "Lost at least 128 bytes",
        "rtl_433: async read failed",
        "airspy: dropped 512 samples",
        "Buffer is full",
    ]
    misses = ["OK", "Opened rtlsdr", "Found 1 device", '{"model": "x"}']
    assert all(mx.OVERFLOW_RE.search(h) for h in hits)
    assert not any(mx.OVERFLOW_RE.search(m) for m in misses)


def test_usb_patterns():
    e = mx.MetricsExtension(manager=None, kernel_cmd=None)
    assert e.kernel_line("usb 1-1.2: reset high-speed USB device number 5 using xhci_hcd")
    assert e.kernel_line("usb 2-1: USB disconnect, device number 3")
    assert e.kernel_line("xhci_hcd 0000:00:14.0: WARN Event TRB for slot 3 ep 2 with no TDs")
    assert e.kernel_line("hub 1-0:1.0: over-current change on port 4")
    assert not e.kernel_line("usb 1-1.2: New USB device found, idVendor=0bda")
    assert e.usb_errors == 4 and len(e.usb_recent) == 4


def test_a_bladerf_reset_at_opening_is_no_usb_error(tmp_path):
    """libbladeRF resets the board each time a program opens it."""
    for port, vendor, product in (("2-3", "2cf0", "5246"), ("1-1", "1d50", "60a1")):
        (tmp_path / port).mkdir()
        (tmp_path / port / "idVendor").write_text(vendor + "\n")
        (tmp_path / port / "idProduct").write_text(product + "\n")
    e = mx.MetricsExtension(manager=None, kernel_cmd=None, sysfs_usb=tmp_path)
    reset = "usb {}: reset SuperSpeed USB device number 9 using xhci_hcd"
    assert not e.kernel_line(reset.format("2-3")) and e.usb_errors == 0
    assert e.kernel_line(reset.format("1-1"))  # another radio does not do this
    assert e.kernel_line(reset.format("4-1"))  # nothing known about this port
    assert e.kernel_line("usb 2-3: USB disconnect, device number 9")


def test_counts_lines_and_messages_from_jobs(client, tmp_path):
    m = client.manager
    e = ext_for(m, tmp_path)
    m.emit("line", station="adsb", received=0.0, line="OOO")
    m.emit("line", station="adsb", received=0.0, line="all good")
    m.publish("adsb", {"hex": "4b1805"})
    assert e.overflows == {"adsb": 1} and e.messages == {"adsb": 1}


def test_health_warns_once_per_new_problem(client, tmp_path):
    m = client.manager
    e = ext_for(m, tmp_path, min_free_gb=0)
    m.emit("line", station="adsb", received=0.0, line="overflow")
    e.kernel_line("usb 1-1: reset full-speed USB device")
    first = [(r.device, r.check, r.status) for r in health.check(m)]
    assert ("adsb", "dropped samples", "WARN") in first
    assert ("usb", "kernel errors", "WARN") in first
    again = [(r.device, r.check) for r in health.check(m)]
    assert ("adsb", "dropped samples") not in again and ("usb", "kernel errors") not in again


def test_health_disk_levels(client, tmp_path, monkeypatch):
    m = client.manager
    e = ext_for(m, tmp_path, min_free_gb=20)
    monkeypatch.setattr(e, "disk", lambda: (int(10e9), int(100e9)))
    assert [r.status for r in e.health() if r.device == "disk"] == ["WARN"]
    monkeypatch.setattr(e, "disk", lambda: (int(1e9), int(100e9)))
    assert [r.status for r in e.health() if r.device == "disk"] == ["FAIL"]
    monkeypatch.setattr(e, "disk", lambda: None)
    assert e.health() == []


def test_health_disk_threshold_matches_clean_by_default(client, tmp_path, monkeypatch):
    """A 32 GB SD card with 6 GB free: clean has nothing to do (15 % cap), so the
    health check must not WARN forever and send the user to clean."""
    from sdrbox import wear

    monkeypatch.setattr(wear, "conf_value", lambda key, default, conf=None: default)
    m = client.manager
    e = ext_for(m, tmp_path)  # no --min-free-gb
    assert e.min_free_gb is None
    card = int(32e9)
    monkeypatch.setattr(e, "disk", lambda: (int(6e9), card))
    assert [r for r in e.health() if r.device == "disk"] == []
    monkeypatch.setattr(e, "disk", lambda: (int(3e9), card))  # below 15 % = 4.8 GB
    assert [r.status for r in e.health() if r.device == "disk"] == ["WARN"]
    monkeypatch.setattr(e, "disk", lambda: (int(1e9), card))  # below a quarter of that
    assert [r.status for r in e.health() if r.device == "disk"] == ["FAIL"]
    # A big disk keeps MIN_FREE_GB (20 GB by default).
    monkeypatch.setattr(e, "disk", lambda: (int(15e9), int(1e12)))
    assert [r.status for r in e.health() if r.device == "disk"] == ["WARN"]
    monkeypatch.setattr(wear, "conf_value", lambda key, default, conf=None: "10")
    assert [r for r in e.health() if r.device == "disk"] == []


def test_broken_extra_check_is_reported(client):
    m = client.manager
    m.health_checks.append(lambda: 1 / 0)
    res = health.check(m)
    assert any(r.check == "health check" and r.status == "WARN" for r in res)


def test_render_prometheus_text(client, tmp_path):
    m = client.manager
    sys_class = tmp_path / "sys"
    (sys_class / "thermal" / "thermal_zone0").mkdir(parents=True)
    (sys_class / "thermal" / "thermal_zone0" / "temp").write_text("51500\n")
    (sys_class / "hwmon" / "hwmon1").mkdir(parents=True)
    (sys_class / "hwmon" / "hwmon1" / "temp1_input").write_text("63000\n")
    (sys_class / "hwmon" / "hwmon1" / "temp2_input").write_text("garbage\n")
    e = ext_for(m, tmp_path, sys_class=sys_class)
    m.emit("line", station="adsb", received=0.0, line="O")
    wait_for(lambda: m.supervisor.get("adsb") and m.supervisor.get("adsb").pid)
    text = e.render()
    assert 'sdrbox_info{version="' in text
    assert 'sdrbox_device_present{device="rtl-v3",driver="rtlsdr"} 1' in text
    assert 'sdrbox_stream_overflows_total{station="adsb"} 1' in text
    assert 'sdrbox_station_up{station="adsb",device="rtl-v3",run="decoder"} 1' in text
    assert "sdrbox_temperature_celsius 63" in text
    assert "sdrbox_disk_free_bytes{" in text
    assert "sdrbox_usb_errors_total" not in text  # no kernel log here: nobody counts them
    e.kernel_cmd = ["journalctl"]
    assert "sdrbox_usb_errors_total 0" in e.render() and e.status()["usb_errors"] == 0
    assert text.count("# TYPE sdrbox_station_up gauge") == 1
    if sys.platform.startswith("linux"):
        assert 'sdrbox_job_cpu_seconds_total{station="adsb"}' in text


def test_labels_are_escaped():
    assert mx._labels(a='x"y\\z\n') == '{a="x\\"y\\\\z\\n"}'
    assert mx._labels() == ""


def test_process_group_usage_reads_proc(tmp_path):
    proc = tmp_path / "proc"
    for pid, pgrp in ((10, 10), (11, 10), (12, 99)):
        d = proc / str(pid)
        d.mkdir(parents=True)
        fields = ["S", "1", str(pgrp)] + ["0"] * 8 + ["100", "50"] + ["0"] * 8 + ["25", "0"]
        (d / "stat").write_text(f"{pid} (my prog) " + " ".join(fields))
    (proc / "self").mkdir()
    (proc / "13").mkdir()  # no stat file
    cpu, rss = mx.process_group_usage(10, proc)
    tick = os.sysconf("SC_CLK_TCK")
    assert cpu == 2 * 150 / tick
    assert rss == 2 * 25 * os.sysconf("SC_PAGE_SIZE")
    assert mx.process_group_usage(10, tmp_path / "missing") == (0.0, 0)


def test_max_temperature_none(tmp_path):
    assert mx.max_temperature(tmp_path) is None


def test_kernel_watcher_with_a_fake_command(client, tmp_path):
    m = client.manager
    lines = "usb 1-1: reset high-speed USB device\\nnothing\\nusb 1-2: USB disconnect"
    e = mx.MetricsExtension(
        m, data_dir=tmp_path, kernel_cmd=[sys.executable, "-c", f"print('{lines}')"]
    )
    e.start()
    assert wait_for(lambda: e.usb_errors == 2)
    e.stop()
    bad = mx.MetricsExtension(m, data_dir=tmp_path, kernel_cmd=["/nonexistent/journalctl"])
    bad.start()
    assert wait_for(lambda: bad.usb_recent and "unavailable" in bad.usb_recent[-1]["line"])
    bad.stop()


def test_stop_kills_a_follower(client, tmp_path):
    e = mx.MetricsExtension(
        client.manager,
        data_dir=tmp_path,
        kernel_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
    )
    e.start()
    assert wait_for(lambda: e._proc is not None)
    e.stop()
    assert e._proc.poll() is not None


def test_kernel_watcher_stops_an_unterminated_output_flood(client, tmp_path):
    code = f"import os,time; os.write(1,b'x'*({MAX_LINE_BYTES}+1)); time.sleep(60)"
    e = mx.MetricsExtension(
        client.manager,
        data_dir=tmp_path,
        kernel_cmd=[sys.executable, "-c", code],
    )
    e.start()
    assert wait_for(lambda: e.usb_recent and "output refused" in e.usb_recent[-1]["line"])
    assert wait_for(lambda: e._proc is not None and e._proc.poll() is not None)
    e.stop()


def test_endpoint_status_and_auth(client, tmp_path):
    m = client.manager
    e = ext_for(m, tmp_path)
    app = create_app(m, autostart=False, health_interval=3600, extensions=[e], token="s3cret")
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        assert c.get("/metrics").status_code == 401
        r = c.get("/metrics", headers={"Authorization": "Bearer s3cret"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
        assert "sdrbox_device_present" in r.text
        st = c.get("/api/status", headers={"Authorization": "Bearer s3cret"}).json()
        assert st["metrics"]["usb_errors"] is None  # no kernel log to read


def test_make_extension_options(client, monkeypatch):
    import argparse

    p = argparse.ArgumentParser()
    mx.add_serve_args(p)
    p.add_argument("--data-dir")
    m = client.manager
    e = mx.make_extension(p.parse_args(["--kernel-log-cmd", ""]), m.config, m)
    assert e.kernel_cmd is None
    e = mx.make_extension(p.parse_args(["--kernel-log-cmd", "cat /x"]), m.config, m)
    assert e.kernel_cmd == ["cat", "/x"]
    for windows, usual in ((False, list(mx.KERNEL_CMD)), (True, None)):  # Windows has none
        with monkeypatch.context() as here:  # the stations of the demo stop as on this system
            here.setattr(mx.oscompat, "WINDOWS", windows)
            assert mx.make_extension(p.parse_args([]), m.config, m).kernel_cmd == usual
    assert mx.make_extension(p.parse_args(["--no-metrics"]), m.config, m) is None
