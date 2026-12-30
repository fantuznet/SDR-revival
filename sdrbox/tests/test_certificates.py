import io
import json
import os
import shutil
import ssl
import stat
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from sdrbox import certificates

pytestmark = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("openssl"),
    reason="managed certificate generation uses POSIX openat and openssl",
)


def generate(folder: Path, **kwargs):
    group = "unused-for-non-root-tests"
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        import grp

        group = grp.getgrgid(os.getgid()).gr_name
    cert = folder / "server.crt"
    key = folder / "server.key"
    changed = certificates.ensure_certificate(
        cert,
        key,
        group=group,
        out=io.StringIO(),
        **kwargs,
    )
    return cert, key, changed


def test_managed_certificate_is_valid_private_and_idempotent(tmp_path, monkeypatch):
    def resolver_must_not_run(*_args, **_kwargs):
        raise AssertionError("certificate generation must not depend on DNS/NSS")

    monkeypatch.setattr(certificates.socket, "getfqdn", resolver_must_not_run)
    monkeypatch.setattr(certificates.socket, "getaddrinfo", resolver_must_not_run)
    cert, key, changed = generate(
        tmp_path / "tls",
        if_missing=True,
        dns_sans=("vpn-node.example",),
        ip_sans=("10.8.0.2",),
    )
    assert changed
    certificates.validate_server_pair(cert, key)
    assert stat.S_IMODE(key.stat().st_mode) == 0o640
    assert stat.S_IMODE(cert.stat().st_mode) == 0o644
    marker = json.loads((cert.parent / certificates.MANAGED_NAME).read_text())
    assert marker["managed_by"] == "sdrbox"
    assert "localhost" in marker["dns"]
    assert "vpn-node.example" in marker["dns"]
    assert {"127.0.0.1", "::1"} <= set(marker["ips"])
    assert "10.8.0.2" in marker["ips"]
    before = cert.read_bytes(), key.read_bytes()
    monkeypatch.setattr(
        certificates,
        "certificate_names",
        lambda: (_ for _ in ()).throw(AssertionError("name discovery on idempotent start")),
    )
    assert not generate(cert.parent, if_missing=True)[2]
    assert (cert.read_bytes(), key.read_bytes()) == before

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)


def test_a_sound_pair_is_kept_when_its_marker_is_damaged(tmp_path):
    """A power cut must not keep the dashboard, and the radios with it, from starting."""
    cert, _key, _ = generate(tmp_path / "tls", if_missing=True)
    before, marker = cert.read_bytes(), cert.parent / certificates.MANAGED_NAME
    marker.write_bytes(b"\0" * 300)
    os.chmod(marker, 0o600)
    assert generate(tmp_path / "tls", if_missing=True)[2] is False
    assert cert.read_bytes() == before
    with pytest.raises(certificates.CertificateError, match="marker is corrupt"):
        generate(tmp_path / "tls")
    cert.write_bytes(b"")  # now it is not sound either: nothing is replaced unasked
    with pytest.raises(certificates.CertificateError, match="refusing to replace"):
        generate(tmp_path / "tls", if_missing=True)


def test_operator_material_is_preserved_or_requires_explicit_force(tmp_path):
    managed_cert, managed_key, _ = generate(tmp_path / "source", if_missing=True)
    target = tmp_path / "operator"
    target.mkdir()
    cert, key = target / "server.crt", target / "server.key"
    cert.write_bytes(managed_cert.read_bytes())
    key.write_bytes(managed_key.read_bytes())
    before = cert.read_bytes(), key.read_bytes()

    assert not generate(target, if_missing=True)[2]
    assert (cert.read_bytes(), key.read_bytes()) == before
    key.write_text("not a private key")
    with pytest.raises(certificates.CertificateError, match="operator TLS material"):
        generate(target, if_missing=True)
    assert generate(target, if_missing=True, force=True)[2]
    certificates.validate_server_pair(cert, key)


def test_managed_mismatch_and_interrupted_publication_repair(tmp_path, monkeypatch):
    folder = tmp_path / "tls"
    cert, key, _ = generate(folder, if_missing=True)
    other_cert, _, _ = generate(tmp_path / "other", if_missing=True)
    cert.write_bytes(other_cert.read_bytes())
    assert generate(folder, if_missing=True)[2]
    certificates.validate_server_pair(cert, key)


@pytest.mark.parametrize("interrupted_target", ["server.key", "server.crt"])
def test_first_generation_interruption_is_recoverable(tmp_path, monkeypatch, interrupted_target):
    folder = tmp_path / "first"
    real_replace = certificates.os.replace

    def fail_before_key(source, target, **kwargs):
        if target == interrupted_target:
            raise OSError("simulated first-generation interruption")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(certificates.os, "replace", fail_before_key)
    with pytest.raises(OSError, match="first-generation interruption"):
        generate(folder, if_missing=True)
    assert (folder / certificates.MANAGED_NAME).is_file()
    monkeypatch.setattr(certificates.os, "replace", real_replace)
    cert, key, changed = generate(folder, if_missing=True)
    assert changed
    certificates.validate_server_pair(cert, key)

    real_replace = certificates.os.replace
    target_cert = cert.name

    def fail_before_certificate(source, target, **kwargs):
        if target == target_cert:
            raise OSError("simulated interruption")
        return real_replace(source, target, **kwargs)

    monkeypatch.setattr(certificates.os, "replace", fail_before_certificate)
    with pytest.raises(OSError, match="simulated interruption"):
        generate(folder, force=True)
    monkeypatch.setattr(certificates.os, "replace", real_replace)
    assert generate(folder, if_missing=True)[2]
    certificates.validate_server_pair(cert, key)


@pytest.mark.parametrize("name", ["server.crt", "server.key"])
def test_symlink_destination_is_never_followed(tmp_path, name):
    folder = tmp_path / "tls"
    folder.mkdir()
    victim = tmp_path / "victim"
    victim.write_text("do not replace")
    (folder / name).symlink_to(victim)
    with pytest.raises(certificates.CertificateError, match="non-regular TLS path"):
        generate(folder, if_missing=True, force=True)
    assert victim.read_text() == "do not replace"


def test_implausible_clock_and_invalid_pair_are_rejected(tmp_path):
    with pytest.raises(certificates.CertificateError, match="synchronize time"):
        certificates.ensure_certificate(
            tmp_path / "server.crt",
            tmp_path / "server.key",
            group="unused",
            if_missing=True,
            now=1,
        )
    cert = tmp_path / "bad.crt"
    key = tmp_path / "bad.key"
    cert.write_text("bad")
    key.write_text("bad")
    with pytest.raises(certificates.CertificateError, match="cannot load TLS"):
        certificates.validate_server_pair(cert, key)
    with pytest.raises(certificates.CertificateError, match="invalid DNS SAN"):
        generate(tmp_path / "bad-dns", if_missing=True, dns_sans=("bad\nname",))
    with pytest.raises(certificates.CertificateError, match="unsafe IP SAN"):
        generate(tmp_path / "bad-ip", if_missing=True, ip_sans=("0.0.0.0",))


def test_root_may_traverse_but_never_repurpose_the_sticky_tmp_directory(monkeypatch):
    import grp

    before = os.stat("/tmp")
    if before.st_uid != 0:
        pytest.skip("this sandbox's /tmp is not root-owned")
    monkeypatch.setattr(certificates.os, "geteuid", lambda: 0)
    group = grp.getgrgid(os.getgid()).gr_name
    with (
        pytest.raises(certificates.CertificateError, match="destination directory"),
        certificates._open_directory(Path("/tmp"), group),
    ):
        pytest.fail("a writable sticky directory cannot hold managed TLS material directly")
    after = os.stat("/tmp")
    assert stat.S_IMODE(after.st_mode) == stat.S_IMODE(before.st_mode)


def test_concurrent_certificate_operation_has_a_bounded_wait(tmp_path, monkeypatch):
    import fcntl

    cert, _, _ = generate(tmp_path / "tls", if_missing=True)
    lock = os.open(cert.parent / ".sdrbox-certificate.lock", os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        monkeypatch.setattr(certificates, "LOCK_TIMEOUT", 0)
        with pytest.raises(certificates.CertificateError, match="timed out"):
            generate(cert.parent, if_missing=True)
    finally:
        os.close(lock)


def test_short_marker_write_is_detected_before_publication(tmp_path, monkeypatch):
    folder = tmp_path / "tls"

    def short_write(fd, value):
        os.write(fd, value[:8])

    monkeypatch.setattr(certificates, "_write_all", short_write)
    with pytest.raises(certificates.CertificateError, match="marker is corrupt"):
        generate(folder, if_missing=True)
    assert not (folder / certificates.MANAGED_NAME).exists()
    assert not (folder / "server.key").exists()
    assert not (folder / "server.crt").exists()


def test_explicit_ip_san_supports_verified_tdoa_https(tmp_path):
    from sdrbox import tdoa

    cert, key, _ = generate(tmp_path / "tls", if_missing=True, ip_sans=("127.0.0.2",))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.2", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, body = tdoa.http(
            "GET",
            f"https://127.0.0.2:{server.server_port}/api/tdoa-node",
            None,
            None,
            3,
            str(cert),
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
    assert status == 200 and body == b'{"ok":true}'
