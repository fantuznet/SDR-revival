"""HTTPS to one known machine: by the key of its certificate.

An sdrbox makes its own certificate (certificates.py), so no authority vouches
for it. A box that was paired once is known by the SHA-256 of its certificate's
public key instead (its *pin*, as in RFC 7469). The box renews its certificate
every year and when its addresses change, with the same key: the pin stays.

The check runs right after the TLS handshake, in which the other side proves
that it holds that key, and before anything is sent. Names, dates and
authorities do not count here: the key alone says which machine it is.

The pin of a certificate, by hand::

    openssl x509 -in server.crt -noout -pubkey |
        openssl pkey -pubin -outform DER | sha256sum
"""

from __future__ import annotations

import hashlib
import hmac
import re
import ssl
from pathlib import Path

PIN_RE = re.compile(r"[0-9a-f]{64}")
OTHER_KEY = "certificate verification failed: another key than the paired one"
MAX_PEM = 256 << 10


def _element(der: bytes, at: int) -> tuple[int, int, int]:
    """(tag, start of its content, end) of the DER element at `at`."""
    tag, length = der[at], der[at + 1]
    start = at + 2
    if length & 0x80:
        size = length & 0x7F
        if not 1 <= size <= 4:
            raise ValueError("not a certificate")
        length = int.from_bytes(der[start : start + size], "big")
        start += size
    if start + length > len(der):
        raise ValueError("not a certificate")
    return tag, start, start + length


def pin_of(der: bytes) -> str:
    """SHA-256 of the public key (SubjectPublicKeyInfo) of a DER certificate."""
    try:
        _, at, _ = _element(der, 0)  # Certificate
        _, at, _ = _element(der, at)  # TBSCertificate
        if der[at] == 0xA0:  # its version, when given
            at = _element(der, at)[2]
        for _ in range(5):  # serial number, algorithm, issuer, validity, subject
            at = _element(der, at)[2]
        tag, _, end = _element(der, at)
    except IndexError:
        raise ValueError("not a certificate") from None
    if tag != 0x30:
        raise ValueError("not a certificate")
    return hashlib.sha256(der[at:end]).hexdigest()


def pin_of_file(path: str | Path) -> str:
    """The pin of the first certificate in a PEM file: the server's own."""
    with open(path, encoding="ascii", errors="replace") as fh:
        text = fh.read(MAX_PEM)
    found = re.search(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text, re.DOTALL)
    if not found:
        raise ValueError("no certificate in it")
    return pin_of(ssl.PEM_cert_to_DER_cert(found[0]))


class PinnedContext(ssl.SSLContext):
    """A client context that accepts exactly the machine with this pin."""

    def __new__(cls, pin: str):
        return super().__new__(cls, ssl.PROTOCOL_TLS_CLIENT)

    def __init__(self, pin: str):
        if not PIN_RE.fullmatch(pin):
            raise ValueError("a pin is 64 hexadecimal digits")
        self.pin = pin
        self.minimum_version = ssl.TLSVersion.TLSv1_2
        # wrap_socket below decides instead of OpenSSL, which would ask for an
        # authority and a name.
        self.check_hostname = False
        self.verify_mode = ssl.CERT_NONE

    def wrap_socket(self, sock, *args, **kwargs):
        kwargs["do_handshake_on_connect"] = True
        tls = super().wrap_socket(sock, *args, **kwargs)
        try:
            shown = tls.getpeercert(binary_form=True)
            if not shown or not hmac.compare_digest(pin_of(shown), self.pin):
                raise ssl.SSLCertVerificationError(OTHER_KEY)
        except BaseException:
            tls.close()
            raise
        return tls

    def wrap_bio(self, *args, **kwargs):
        raise NotImplementedError("a pinned connection uses wrap_socket")
