# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-link the Airspy R2 source preview in an empty scratch directory.

Linux dependencies: make, python3-yaml, gcc-arm-none-eabi, binutils-arm-none-eabi
and libnewlib-arm-none-eabi. No programming utilities or devices are used.
"""

import argparse
import hashlib
import io
import os
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
COMMIT = "400818502ffe782d81d561122f3e4b73390564d7"
URL = f"https://codeload.github.com/airspy/airspyone_firmware/tar.gz/{COMMIT}"
SHA256 = "fe41eed1608e5fab54ce974f4431e485c1887d84980e51e42a69b05158ed8a78"
ROOT = f"airspyone_firmware-{COMMIT}"
# Bound the two SRAM images and keep the linked M4 below the first 64 KiB.
CORES = {
    "airspy_m0": (0x2000C000, 16 * 1024),
    "airspy_m0s": (0x18000000, 18 * 1024),
    "airspy_rom_to_ram": (0, 64 * 1024),
}
SOURCE_PATHS = {*CORES, "airspy_m4", "common", "libopencm3", "LICENSE", "README.md"}
FORBIDDEN = {
    "enable_biast_power",
    "usb_vendor_request_ms_vendor_command",
    "usb_vendor_request_write_gpio_command",
    "usb_vendor_request_gpiodir_write_command",
    "usb_vendor_request_write_si5351c",
    "usb_vendor_request_write_r820t",
    "usb_vendor_request_reset",
    "w25q80bv_write_enable",
    "w25q80bv_chip_erase",
    "w25q80bv_sector_erase",
    "w25q80bv_page_program",
    "w25q80bv_program",
    "usb_vendor_request_write_spiflash",
    "usb_vendor_request_erase_spiflash",
    "usb_vendor_request_erase_sector_spiflash",
    "usb_vendor_request_read_spiflash",
    "usb_vendor_request_read_gpio_command",
    "usb_vendor_request_gpiodir_read_command",
}


def unpack(source: Path, data: bytes) -> None:
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Unexpected Airspy archive. Check upstream before updating the pin.")
    source.mkdir(mode=0o700)
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for index, item in enumerate(archive):
            total += item.size
            if index >= 320 or not 0 <= item.size <= 2 << 20 or total > 6 << 20:
                raise ValueError("Airspy source exceeds extraction limits")
            path = PurePosixPath(item.name)
            if (
                not path.is_relative_to(ROOT)
                or ".." in path.parts
                or "\\" in item.name
                or not (item.isdir() or item.isfile())
            ):
                raise ValueError("Unexpected Airspy archive member")
            if item.isdir():
                continue
            relative = path.relative_to(ROOT)
            # Omit bundled programming tools, bootstrappers and IDE metadata.
            if not relative.parts or relative.parts[0] not in SOURCE_PATHS:
                continue
            if relative.name.startswith(".") or (
                relative.parts[0] == "airspy_rom_to_ram" and len(relative.parts) > 2
            ):
                continue
            if relative.is_relative_to("libopencm3/scripts") and relative.name != "irq2nvic_h":
                continue
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as stream, target.open("xb") as output:
                output.write(stream.read(item.size))


def replace(path: Path, before: str, after: str) -> None:
    text = path.read_text()
    if text.count(before) != 1:
        raise ValueError(f"Missing or ambiguous portability patch in {path.name}")
    path.write_text(text.replace(before, after))


def prepare(source: Path) -> None:
    library = source / "libopencm3"
    replace(library / "scripts/irq2nvic_h", "yaml.load(infile)", "yaml.safe_load(infile)")
    replace(
        library / "Makefile", "@./scripts/irq2nvic_h ./$*", "@python3 ./scripts/irq2nvic_h ./$*"
    )

    # Modern GCC rejects duplicate tentative definitions. Keep the active one
    # in airspy_usb_req.c and describe the linker-provided shared region as an array.
    replace(source / "airspy_m0/airspy_m0.c", "set_freq_params_t set_freq_params;", "")
    common = source / "common"
    replace(common / "airspy_conf.h", "uint32_t conf_data_share;", "uint32_t conf_data_share[];")
    replace(common / "airspy_conf.h", "(&conf_data_share)", "(conf_data_share)")
    replace(
        common / "usb_type.h",
        "uint8_t** descriptor_strings;",
        "uint8_t* const* descriptor_strings;",
    )

    # The core only needs each configuration's address. Link-time optimisation
    # must not see a smaller, incompatible definition in that translation unit.
    for model in ("nos", "mini"):
        name = f"airspy_{model}_conf"
        replace(common / f"{name}.c", "typedef struct\n{", f"typedef struct {name}\n{{")
        replace(
            common / "airspy_core.c",
            "typedef struct \n{\n  airspy_conf_t airspy_conf;\n}" + name + "_t;",
            f"typedef struct {name} {name}_t;",
        )
    # The overlay supplies the USB label. Satisfy the old header includes
    # without running upstream's GitPython version generator.
    for core in ("airspy_m0", "airspy_m0s"):
        (source / core / f"{core}.hdr").touch(exist_ok=False)


def inspect_elf(source: Path, core: str) -> None:
    elf = source / core / f"{core}.elf"
    base, limit = CORES[core]
    report = subprocess.check_output(["arm-none-eabi-size", elf], timeout=10, text=True)
    print(report, end="")
    size = sum(map(int, report.splitlines()[1].split()[:3]))
    if not 0 < size <= limit:
        raise ValueError(f"{core} exceeds its {limit} byte budget")
    # Supplement source checks. Inlining can elide symbols, so this check
    # alone cannot certify an absence of flash writes.
    symbols = subprocess.check_output(
        ["arm-none-eabi-nm", "--defined-only", elf], timeout=10, text=True
    )
    addresses = {}
    for row in symbols.splitlines():
        fields = row.split(maxsplit=2)
        if len(fields) != 3:  # Skip unnamed debug sections.
            continue
        addr, _, symbol = fields
        addresses[symbol.split(".")[0]] = int(addr, 16)
    if bad := FORBIDDEN.intersection(addresses):
        raise ValueError(f"{core} contains forbidden flash or USB functions {sorted(bad)}")
    if (
        addresses.get("vector_table") != base
        or not base <= addresses.get("reset_handler", -1) < base + limit
    ):
        raise ValueError(f"Unexpected {core} vector table or missing reset handler")
    if core == "airspy_m0" and not {"r2_complete", "r2_diag"} <= addresses.keys():
        raise ValueError("R2 completion callback or diagnostics missing from the linked M0")
    if core == "airspy_rom_to_ram" and "si5351c_read" not in addresses:
        raise ValueError("Missing reference-clock snapshots")
    if core == "airspy_rom_to_ram" and "m0_bin" not in addresses:
        raise ValueError("M0 payload symbol missing from M4")


def build(directory: Path) -> None:
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("Use an absolute path to an empty scratch directory")
    directory = directory.resolve()
    if not re.fullmatch(r"[a-zA-Z0-9_./-]+", str(directory)):
        raise ValueError("Use a simple path without spaces or shell metacharacters for GNU make")
    directory.mkdir(mode=0o700, exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError("Build directory must be empty")
    version = (HERE / "VERSION").read_text().strip()
    if not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}-alpha\.\d{1,3}", version, re.ASCII):
        raise ValueError("Expected an experimental alpha version")
    label = f"SDR-revival lab {version}"
    source = directory / "source"
    with urllib.request.urlopen(URL, timeout=30) as response:
        unpack(source, response.read((2 << 20) + 1))
    subprocess.run([sys.executable, HERE / "overlay.py", source], check=True, timeout=30)
    prepare(source)

    # Only build specific link targets. Do not inherit caller make flags or
    # run the upstream default, image-generation or device targets.
    def make(component: str, *targets: str) -> None:
        subprocess.run(
            ["make", "-j1", *targets],
            cwd=source / component,
            env={"PATH": os.environ["PATH"], "LC_ALL": "C", "TMPDIR": str(directory)},
            check=True,
            timeout=120,
        )

    make("libopencm3", "lib")
    for core in ("airspy_m0", "airspy_m0s"):
        make(core, "-o", f"{core}.hdr", f"{core}.bin")
        inspect_elf(source, core)
    make("airspy_rom_to_ram", "airspy_rom_to_ram.elf")
    inspect_elf(source, "airspy_rom_to_ram")
    # M0s is compiled separately but deliberately halted by upstream M4.
    m0 = (source / "airspy_m0/airspy_m0.bin").read_bytes()
    m4 = (source / "airspy_rom_to_ram/airspy_rom_to_ram.elf").read_bytes()
    if label.encode() not in m0 or m0 not in m4:
        raise ValueError("The linked M4 lacks the labelled M0 image")
    print(f"Cross-link checks passed for {label}. No device or boot test performed.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    build(parser.parse_args().directory)
