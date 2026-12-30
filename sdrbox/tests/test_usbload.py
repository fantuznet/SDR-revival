"""Which radios share one USB 2 link, and whether it carries their stations."""

import io

import pytest
from sdrbox.cli import main
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager

from sdrbox import board, health, usbload
from sdrbox import config as cfg

R2 = ("1d50", "60a1")
IDS = {"airspy": R2, "rtlsdr": ("0bda", "2838"), "hackrf": ("1d50", "6089")}
A = "a74068c82f531693"
B = "b7f3b2c9a1d0e8f6"


def usb(root, port, driver, serial, speed="480"):
    d = root / port
    d.mkdir(parents=True)
    vid, pid = IDS[driver]
    if driver == "airspy":
        serial = f"AIRSPY SN:{serial.upper()}"
    for name, text in {
        "idVendor": vid, "idProduct": pid, "serial": serial, "speed": speed, "busnum": port[0],
    }.items():  # fmt: skip
        (d / name).write_text(text + "\n")


def controller(root, bus, name):
    d = root / f"usb{bus}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "product").write_text(f"{name} Host Controller\n")


def two_airspys(rate="10M", **options):
    match = [{"driver": "airspy", "serial": s} for s in (A, B)]
    return cfg.parse(
        {
            "devices": {
                "one": {"match": match[0], "options": options},
                "two": {"match": match[1], "options": options},
            },
            "stations": {
                "rec-1": {"device": "one", "run": "recorder", "freq": "137.9M", "rate": rate},
                "rec-2": {"device": "two", "run": "recorder", "freq": "145M", "rate": rate},
            },
        }
    )


RADIOS = [{"driver": "airspy", "serial": A}, {"driver": "airspy", "serial": B}]


def look(root, conf, radios=RADIOS, **kw):
    found = SimulatedBackend(radios).enumerate()
    return usbload.check(conf, cfg.resolve(conf, found), sysfs=root, **kw)


def test_two_airspys_behind_one_hub_are_too_much(tmp_path):
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-2.1", "airspy", A)
    usb(tmp_path, "1-2.3", "airspy", B)
    (f,) = look(tmp_path, two_airspys())
    assert f.status == "WARN"
    assert "one and two" in f.detail and "80 MB/s" in f.detail
    assert "port of its own" in f.detail and "2.5M" in f.detail


def test_each_port_of_an_xhci_controller_counts_alone(tmp_path):
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-1", "airspy", A)
    usb(tmp_path, "1-2", "airspy", B)
    (f,) = look(tmp_path, two_airspys())
    assert f.status == "PASS" and "40 MB/s" in f.detail


def test_all_ports_of_an_ehci_controller_share_one_link(tmp_path):
    controller(tmp_path, 1, "EHCI")
    usb(tmp_path, "1-1.1", "airspy", A)
    usb(tmp_path, "1-1.2", "airspy", B)
    (f,) = look(tmp_path, two_airspys())
    assert f.status == "WARN" and "another USB controller" in f.detail


def test_two_airspys_at_the_low_rate_fit_behind_one_hub(tmp_path):
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-2.1", "airspy", A)
    usb(tmp_path, "1-2.3", "airspy", B)
    (f,) = look(tmp_path, two_airspys("2.5M"))
    assert f.status == "PASS" and "20 MB/s" in f.detail


def test_an_airspy_and_a_stick_fit_when_the_airspy_packs(tmp_path):
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-2.1", "airspy", A)
    usb(tmp_path, "1-2.3", "rtlsdr", "1")
    radios = [RADIOS[0], {"driver": "rtlsdr", "serial": "1"}]

    def conf(options):
        return cfg.parse(
            {
                "devices": {
                    "air": {"match": radios[0], "options": options},
                    "rtl": {"match": radios[1]},
                },
                "stations": {
                    "rec": {"device": "air", "run": "recorder", "freq": "137M", "rate": "10M"},
                    "adsb": {
                        "device": "rtl", "run": "decoder", "decoder": "readsb", "freq": "1090M",
                    },
                },
            }
        )  # fmt: skip

    (f,) = look(tmp_path, conf({}), radios)
    assert f.status == "WARN" and "bitpack: true" in f.detail
    (f,) = look(tmp_path, conf({"bitpack": True}), radios)
    assert f.status == "PASS" and "34.8 MB/s" in f.detail


def test_nothing_to_say_about_one_radio(tmp_path):
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-2", "airspy", A)
    assert look(tmp_path, two_airspys(), RADIOS[:1]) == []


def test_nothing_to_say_without_sysfs(tmp_path):
    assert look(tmp_path / "none", two_airspys()) == []


def test_a_running_station_counts_instead_of_the_one_that_starts_by_itself(tmp_path):
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-2.1", "airspy", A)
    usb(tmp_path, "1-2.3", "airspy", B)
    conf = two_airspys()
    low = cfg.Station("low", "two", "recorder", freq=145_000_000, rate=2_500_000)
    (f,) = look(tmp_path, conf, running={"two": low})
    assert "50 MB/s" in f.detail


@pytest.mark.parametrize(
    ("driver", "station", "rate"),
    [
        # OpenWebRX+ takes the rate of the widest band a listener can pick.
        ("airspy", {"run": "openwebrx", "profiles": ["all"]}, 10e6),
        ("airspy", {"run": "openwebrx", "profiles": ["all"], "rate": "2.5M"}, 2.5e6),
        ("airspy", {"run": "decoder", "decoder": "ais-catcher", "freq": "162M"}, 2.5e6),
        # airspy_adsb: 12 MS/s of real samples, two bytes each
        ("airspy", {"run": "decoder", "decoder": "readsb", "freq": "1090M"}, 6e6),
        ("rtlsdr", {"run": "decoder", "decoder": "rtl_433", "freq": "433.92M"}, 250e3),
        ("hackrf", {"run": "decoder", "decoder": "ais-catcher", "freq": "162M"}, 8e6),
        ("airspy", {"run": "free"}, 0),
    ],
)
@pytest.mark.usefixtures("as_linux")
def test_rate_of_a_station(driver, station, rate):
    conf = cfg.parse(
        {
            "devices": {"r": {"match": {"driver": driver}}},
            "stations": {"s": {"device": "r"} | station},
        }
    )
    assert usbload.stream_rate(conf, conf.stations["s"], driver) == rate


def test_board_command_names_the_shared_link(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    monkeypatch.setattr(board, "throttled", lambda: None)
    sysfs = tmp_path / "usb"
    controller(sysfs, 1, "xHCI")
    usb(sysfs, "1-2.1", "airspy", A)
    usb(sysfs, "1-2.3", "airspy", B)
    monkeypatch.setattr(usbload, "SYSFS_USB", sysfs)
    (tmp_path / "s.yaml").write_text(
        f"devices:\n  one: {{match: {{driver: airspy, serial: {A}}}}}\n"
        f"  two: {{match: {{driver: airspy, serial: {B}}}}}\n"
        "stations:\n  v1: {device: one, run: openwebrx, profiles: [all]}\n"
        "  v2: {device: two, run: openwebrx, profiles: [all]}\n"
    )
    (tmp_path / "sim.yaml").write_text(
        f"- {{driver: airspy, serial: {A}}}\n- {{driver: airspy, serial: {B}}}\n"
    )
    out = io.StringIO()
    argv = ["--config", str(tmp_path / "s.yaml"), "--simulate", str(tmp_path / "sim.yaml"), "board"]
    assert main(argv, out) == 0
    assert "WARN usb link: one and two" in out.getvalue()


def test_the_health_check_of_a_pc_names_it_too(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    controller(tmp_path, 1, "xHCI")
    usb(tmp_path, "1-2.1", "airspy", A)
    usb(tmp_path, "1-2.3", "airspy", B)
    monkeypatch.setattr(usbload, "SYSFS_USB", tmp_path)
    m = Manager(two_airspys(), SimulatedBackend(RADIOS))
    board.make_extension(None, m.config, m)
    (r,) = [r for r in health.check(m) if r.device == "board"]
    assert (r.check, r.status) == ("usb link", "WARN")
