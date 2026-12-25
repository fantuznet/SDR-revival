"""TETRA MAC/MLE broadcast PDUs: build them (for test signals) and read them.

Only what a monitor needs to describe a network: the SYNC PDU in the BSCH
(country and network code, colour code, timing), SYSINFO in the BNCH
(carriers, location area, services, security class), the access-assignment
field (whether a slot carries control or traffic) and the MAC-RESOURCE
header's encryption mode. Addresses in MAC-RESOURCE are skipped, never
returned: the monitor counts PDUs, it does not follow who talks. The one
message it opens, the network's broadcast to everybody, is in mle.py. ETSI
EN 300 392-2 clauses 18 and 21, EN 300 392-7 clause A.8.77.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


def put(value: int, width: int) -> list[int]:
    if not 0 <= int(value) < (1 << width):
        raise ValueError(f"{value} does not fit in {width} bits")
    return [(int(value) >> (width - 1 - i)) & 1 for i in range(width)]


class Reader:
    def __init__(self, bits):
        self.bits = np.asarray(bits, np.uint8)
        self.pos = 0

    def take(self, width: int) -> int:
        if self.pos + width > len(self.bits):
            raise ValueError("PDU shorter than its fields")
        v = 0
        for b in self.bits[self.pos : self.pos + width]:
            v = (v << 1) | int(b)
        self.pos += width
        return v


# --- Frequencies (EN 300 392-2 21.4.4.1, TS 100 392-15 table 2) ----------

CARRIER_OFFSET_HZ = (0, 6250, -6250, 12500)
# Duplex spacing in kHz per [duplex spacing field][frequency band]; None = reserved.
_DUPLEX_KHZ = (
    (None, 1600, 10000, 10000, 10000, 10000, 10000, None),
    (None, 4500, None, 36000, 7000, None, None, None, 45000, 45000),
    (0,) * 16,
    (None, None, None, 8000, 8000, None, None, None, 18000, 18000),
    (None, None, None, 18000, 5000, None, 30000, 30000, None, 39000),
    (None, None, None, None, 9500),
)


def downlink_hz(band: int, carrier: int, offset: int) -> int:
    return band * 100_000_000 + carrier * 25_000 + CARRIER_OFFSET_HZ[offset & 3]


def uplink_hz(band: int, carrier: int, offset: int, duplex: int, reverse: int) -> int | None:
    row = _DUPLEX_KHZ[duplex] if duplex < len(_DUPLEX_KHZ) else ()
    spacing = row[band] if band < len(row) else None
    if spacing is None:
        return None
    dl = downlink_hz(band, carrier, offset)
    return dl + spacing * 1000 if reverse else dl - spacing * 1000


def carrier_fields(dl_hz: float) -> tuple[int, int, int]:
    """(band, carrier number, offset code) for a downlink frequency on the TETRA raster."""
    band = int(dl_hz // 100_000_000)
    rest = dl_hz - band * 100_000_000
    for code, off in enumerate(CARRIER_OFFSET_HZ):
        n = (rest - off) / 25_000
        if abs(n - round(n)) < 1e-6 and 0 <= round(n) < 4096:
            return band, round(n), code
    raise ValueError(f"{dl_hz / 1e6:.5f} MHz is not on the TETRA 25 kHz raster")


# --- SYNC PDU (BSCH, 60 bits: MAC SYNC 31 + D-MLE-SYNC 29) ----------------

SHARING = ("continuous", "carrier sharing", "MCCH sharing", "traffic carrier sharing")
SERVICE_LEVEL = ("unknown", "low", "medium", "high")


@dataclass
class Sync:
    mcc: int
    mnc: int
    colour: int
    tn: int = 1  # timeslot 1..4
    fn: int = 18  # frame 1..18
    mn: int = 1  # multiframe 1..60
    system_code: int = 0
    sharing: int = 0
    ts_reserved: int = 0
    dtx: int = 0
    frame18_ext: int = 0
    nwrk_broadcast: int = 0  # 2 bits: broadcast supported, enquiry supported
    service_level: int = 0
    late_entry: int = 0

    def bits(self) -> list[int]:
        return (
            put(self.system_code, 4)
            + put(self.colour, 6)
            + put(self.tn - 1, 2)
            + put(self.fn, 5)
            + put(self.mn, 6)
            + put(self.sharing, 2)
            + put(self.ts_reserved, 3)
            + put(self.dtx, 1)
            + put(self.frame18_ext, 1)
            + put(0, 1)
            + put(self.mcc, 10)
            + put(self.mnc, 14)
            + put(self.nwrk_broadcast, 2)
            + put(self.service_level, 2)
            + put(self.late_entry, 1)
        )

    @classmethod
    def parse(cls, bits) -> Sync:
        r = Reader(bits)
        sc, cc, tn, fn, mn = r.take(4), r.take(6), r.take(2) + 1, r.take(5), r.take(6)
        sharing, tsr, dtx, f18 = r.take(2), r.take(3), r.take(1), r.take(1)
        r.take(1)
        mcc, mnc = r.take(10), r.take(14)
        return cls(
            mcc=mcc,
            mnc=mnc,
            colour=cc,
            tn=tn,
            fn=fn,
            mn=mn,
            system_code=sc,
            sharing=sharing,
            ts_reserved=tsr,
            dtx=dtx,
            frame18_ext=f18,
            nwrk_broadcast=r.take(2),
            service_level=r.take(2),
            late_entry=r.take(1),
        )


# --- SYSINFO (BNCH, 124 bits) ---------------------------------------------

SERVICES = (  # BS service details, first transmitted bit first (18.5.2)
    "registration mandatory",
    "de-registration mandatory",
    "priority cell",
    "never uses minimum mode",
    "migration supported",
    "system-wide services",
    "voice service",
    "circuit mode data",
    None,  # reserved
    "packet data (SNDCP)",
    "air interface encryption",
    "advanced link",
)
AIR_ENCRYPTION = "air interface encryption"
EXTENDED_SERVICES = 3  # the SYSINFO option that carries the security information


@dataclass
class Security:
    """Security information in SYSINFO's extended services.

    The class bits count only on a cell that offers air interface
    encryption. Class 1 is clear, class 2 uses fixed keys (SCK) and class 3
    keys that change (DCK, CCK). The key numbers that follow are left out.
    """

    authentication: bool = False
    class1: bool = False  # radios without encryption are accepted
    class3: bool = False  # class 3, otherwise class 2

    def raw(self) -> int:
        return self.authentication << 19 | self.class1 << 18 | self.class3 << 17

    @classmethod
    def parse(cls, raw: int) -> Security:
        return cls(*(bool(raw >> bit & 1) for bit in (19, 18, 17)))

    def describe(self, encrypts: bool) -> dict:
        if not encrypts:
            classes, words = [1], ["class 1 (no encryption)"]
        else:
            own = 3 if self.class3 else 2
            classes = [1, own] if self.class1 else [own]
            words = [f"class {own} ({'changing keys' if own == 3 else 'fixed key'})"]
            if self.class1:
                words.append("clear radios accepted too")
        if self.authentication:
            words.append("authentication required")
        return {
            "authentication_required": self.authentication,
            "classes": classes,
            "text": ", ".join(words),
        }


@dataclass
class SysInfo:
    main_carrier: int
    band: int
    offset: int = 0
    duplex: int = 0
    reverse: int = 0
    num_csch: int = 0
    ms_txpwr: int = 1
    rxlev_min: int = 0
    access_param: int = 0
    dl_timeout: int = 0
    cck_flag: int = 0
    hyperframe: int = 0  # or CCK id when cck_flag
    option: int = 2  # 0/1 frame bitmap, 2 access code, 3 extended services
    option_value: int = 0
    la: int = 0
    subscriber_class: int = 0xFFFF
    services: int = 0  # 12-bit BS service details

    def bits(self) -> list[int]:
        b = (
            put(2, 2)  # MAC PDU type: broadcast
            + put(0, 2)  # broadcast type: SYSINFO
            + put(self.main_carrier, 12)
            + put(self.band, 4)
            + put(self.offset, 2)
            + put(self.duplex, 3)
            + put(self.reverse, 1)
            + put(self.num_csch, 2)
            + put(self.ms_txpwr, 3)
            + put(self.rxlev_min, 4)
            + put(self.access_param, 4)
            + put(self.dl_timeout, 4)
            + put(self.cck_flag, 1)
            + put(self.hyperframe, 16)
            + put(self.option, 2)
            + put(self.option_value, 20)
            + put(self.la, 14)
            + put(self.subscriber_class, 16)
            + put(self.services, 12)
        )
        assert len(b) == 124
        return b

    @classmethod
    def parse(cls, bits) -> SysInfo:
        r = Reader(bits)
        if r.take(2) != 2 or r.take(2) != 0:
            raise ValueError("not a SYSINFO PDU")
        return cls(
            main_carrier=r.take(12),
            band=r.take(4),
            offset=r.take(2),
            duplex=r.take(3),
            reverse=r.take(1),
            num_csch=r.take(2),
            ms_txpwr=r.take(3),
            rxlev_min=r.take(4),
            access_param=r.take(4),
            dl_timeout=r.take(4),
            cck_flag=r.take(1),
            hyperframe=r.take(16),
            option=r.take(2),
            option_value=r.take(20),
            la=r.take(14),
            subscriber_class=r.take(16),
            services=r.take(12),
        )

    def service_names(self) -> list[str]:
        return [name for i, name in enumerate(SERVICES) if name and self.services >> (11 - i) & 1]

    def describe(self) -> dict:
        dl = downlink_hz(self.band, self.main_carrier, self.offset)
        return {
            "main_carrier_hz": dl,
            "uplink_hz": uplink_hz(
                self.band, self.main_carrier, self.offset, self.duplex, self.reverse
            ),
            "location_area": self.la,
            "services": self.service_names(),
            "air_encryption": AIR_ENCRYPTION in self.service_names(),
            "ms_max_power_dbm": 10 + 5 * self.ms_txpwr if self.ms_txpwr else None,
            "rx_level_access_min_dbm": -125 + 5 * self.rxlev_min,
            "common_secondary_control_channels": self.num_csch,
        }

    def security(self) -> dict | None:
        """The security class, in the SYSINFOs that carry it (cells alternate the options)."""
        if self.option != EXTENDED_SERVICES:
            return None
        return Security.parse(self.option_value).describe(AIR_ENCRYPTION in self.service_names())


def services_mask(names) -> int:
    v = 0
    for n in names:
        i = SERVICES.index(n)
        v |= 1 << (11 - i)
    return v


# --- ACCESS-ASSIGN (AACH, 14 bits) ----------------------------------------


@dataclass
class AccessAssign:
    header: int = 0
    field1: int = 0
    field2: int = 0

    def bits(self) -> list[int]:
        return put(self.header, 2) + put(self.field1, 6) + put(self.field2, 6)

    @classmethod
    def parse(cls, bits) -> AccessAssign:
        r = Reader(bits)
        return cls(r.take(2), r.take(6), r.take(6))

    @property
    def downlink(self) -> str:
        """What the downlink slot carries: control, traffic, unallocated or reserved."""
        if self.header == 0:
            return "control"
        u = self.field1
        return ("unallocated", "control", "control", "reserved")[u] if u < 4 else "traffic"


# --- MAC-RESOURCE header (21.4.3.1) ----------------------------------------

ENCRYPTION_MODE = ("clear", "encrypted (mode 1)", "encrypted (mode 2)", "encrypted (mode 3)")


@dataclass
class PduSummary:
    kind: str  # resource, null, broadcast, frag, other
    encryption: int | None = None
    extra: dict = field(default_factory=dict)


def resource_header(
    encryption: int, length_ind: int = 0x3F, address_type: int = 1, fill: int = 0
) -> list[int]:
    """Start of a MAC-RESOURCE PDU (the rest is up to the caller)."""
    return (
        put(0, 2)  # MAC-RESOURCE
        + put(fill, 1)  # fill bits
        + put(0, 1)  # position of grant
        + put(encryption, 2)
        + put(0, 1)  # random access flag
        + put(length_ind, 6)
        + put(address_type, 3)
    )


def null_pdu_bits(n: int) -> list[int]:
    """A slot of nothing: a MAC-RESOURCE null PDU followed by fill bits."""
    b = [*resource_header(0, length_ind=2, address_type=0), 1]
    return b + [0] * (n - len(b))


def summarise(bits) -> PduSummary:
    r = Reader(bits)
    t = r.take(2)
    if t == 0:
        r.take(2)
        enc = r.take(2)
        r.take(7)
        if r.take(3) == 0:
            return PduSummary("null")
        return PduSummary("resource", encryption=enc)
    if t == 1:
        return PduSummary("frag")
    if t == 2:
        sub = r.take(2)
        return PduSummary(
            "broadcast", extra={"type": ("sysinfo", "access-define", "sysinfo-da", "reserved")[sub]}
        )
    return PduSummary("other")
