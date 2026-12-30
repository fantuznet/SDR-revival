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
import struct
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path, PurePosixPath
from typing import NamedTuple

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
# Bounds from LPC4370_M*_*.ld. Keep the final 32 bytes of each stack for IAP.
# M0 has a dedicated 4 KiB stack. Reserve the top 4 KiB of the other two
# RAM banks too. Static separation cannot establish a runtime high-water mark.
STACKS = {"airspy_m0": 0x20000FE0, "airspy_m0s": 0x180047E0, "airspy_rom_to_ram": 0x10091FE0}
SHARED = {
    "conf_data_share": 0x20001000,
    "conf_data_share_size": 0xC00,
    "cm4_data_share": 0x20001C00,
    "adchs_data": 0x20002000,
    "cm0_data_share": 0x20003000,
    "r2_adc_base": 0x20004000,
    "r2_usb_base": 0x20008000,
    "cm0_exec_baseaddr": 0x2000C000,
    "cm0s_exec_baseaddr": 0x18000000,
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
    # The pinned memory maps deliberately omit these two 16 KiB banks from
    # normal section allocation. Name their boundaries in both active cores.
    for name in ("LPC4370_M0_ram_only.ld", "LPC4370_M4_rom_to_ram.ld"):
        marker = "/* Include the common ld script. */"
        replace(
            common / name,
            marker,
            """r2_adc_base = ORIGIN(ram_ahb1_m0_share) + LENGTH(ram_ahb1_m0_share);
r2_usb_base = ORIGIN(ram_ahb2) - 16K;
ASSERT(r2_usb_base - r2_adc_base == 16K, "Unexpected R2 staging layout")
"""
            + marker,
        )
    # Calibration remains a mapped read at 0x80020000. The cross-link
    # cannot establish that mapped flash is available or its contents valid.
    if (
        "#define AIRSPY_FLASH_CALIB_OFFSET (0x20000)" not in (common / "airspy_calib.h").read_text()
        or "#define ROMFLASH_BASE_ADDR (0x80000000UL)" not in (common / "airspy_core.c").read_text()
    ):
        raise ValueError("Unexpected mapped calibration address")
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


class Segment(NamedTuple):
    vma: int
    lma: int
    flags: int
    memory: int
    data: bytes


def load_segments(elf: bytes) -> tuple[int, list[Segment]]:
    """Read only the ELF32 ARM entry and PT_LOAD records, excluding debug metadata."""
    header = struct.Struct("<16sHHIIIIIHHHHHH")
    program = struct.Struct("<8I")
    if len(elf) < header.size:
        raise ValueError("Truncated ELF")
    ident, kind, arch, _, entry, offset, _, _, _, stride, count, *_ = header.unpack_from(elf)
    if (
        not ident.startswith(b"\x7fELF\x01\x01\x01")
        or (kind, arch) != (2, 40)
        or stride != program.size
        or not 1 <= count <= 16
        or offset < header.size
        or offset + stride * count > len(elf)
    ):
        raise ValueError("Invalid ARM ELF header")
    segments = []
    for i in range(count):
        tag, start, vma, lma, size, memory, flags, _ = program.unpack_from(elf, offset + stride * i)
        if tag != 1:
            continue
        if not memory or size > memory or start + size > len(elf):
            raise ValueError("Invalid load segment length")
        segments.append(Segment(vma, lma, flags, memory, elf[start : start + size]))
    if not segments:
        raise ValueError("No loadable segments")
    return entry, sorted(segments)


def check_layout(
    core: str, addresses: dict[str, int], entry: int, segments: list[Segment]
) -> bytes:
    base, limit = CORES[core]
    m4 = core == "airspy_rom_to_ram"
    expected = {"vector_table": base, "_stack": STACKS[core], "__StackTop": STACKS[core]}
    if core != "airspy_m0s":
        expected.update(SHARED)
    if any(addresses.get(key) != value for key, value in expected.items()):
        raise ValueError(f"{core} linker symbols disagree with the memory map")

    # Validate runtime addresses including zero-fill, and physical addresses
    # of the bytes actually loaded. A BSS-only segment has no load payload.
    previous = base
    for segment in segments:
        end = segment.vma + segment.memory
        if m4 and segment.vma >= 0x10080000:
            ceiling = 0x10091000
        else:
            ceiling = 0x18003800 if core == "airspy_m0s" else base + limit
            if segment.lma != segment.vma:
                raise ValueError(f"{core} unexpected load address")
        if segment.vma < previous or end > ceiling:
            raise ValueError(f"{core} segment overlaps another region or stack")
        previous = end
    payload = bytearray()
    for segment in sorted(segments, key=lambda s: s.lma):
        if not segment.data:
            continue
        pos = segment.lma - base
        if pos < len(payload) or pos + len(segment.data) > limit:
            raise ValueError(f"{core} overlapping or out-of-range load payload")
        payload.extend(bytes(pos - len(payload)))
        payload.extend(segment.data)

    # Validate the actual Cortex-M vectors, including Thumb state. The pinned
    # libopencm3 tables have 16 exceptions plus 53 external IRQs on M4, 32 on M0.
    count = 69 if m4 else 48
    first = segments[0]
    if first.vma != base or not first.flags & 1 or len(first.data) < 4 * count:
        raise ValueError(f"{core} missing executable vector table")
    vectors = struct.unpack_from(f"<{count}I", first.data)
    if (
        vectors[0] != STACKS[core]
        or vectors[1] != entry
        or entry != (addresses.get("reset_handler", -1) | 1)
        or any(
            addr and (not addr & 1 or not base + 4 * count <= addr < base + len(first.data))
            for addr in vectors[1:]
        )
    ):
        raise ValueError(f"{core} invalid stack, reset or interrupt vector")
    if core != "airspy_m0s":
        irq, name = (2, "dma_isr") if m4 else (8, "usb0_isr")
        handler = addresses.get(name, -1)
        if vectors[16 + irq] != (handler | 1) or handler == addresses.get("blocking_handler"):
            raise ValueError(f"{core} missing active {name} vector")
    if m4:
        # The shadow alias at zero is copied from SPIFI to local SRAM. Keep
        # the entire mapped payload in the first 64 KiB, below the spare bank.
        text = addresses.get("_etext", -1)
        if (
            not 0 < text <= len(payload)
            or addresses.get("_text_ram") != 0x10000000
            or addresses.get("_etext_ram") != 0x10000000 + text
            or addresses.get("_etext_rom") != 0x80000000 + text
            or addresses.get("_enocopy_data_rom") != 0x80000000 + len(payload)
        ):
            raise ValueError("Unexpected M4 ROM-to-RAM mapping")
    return bytes(payload)


def inspect_elf(source: Path, core: str) -> tuple[dict[str, int], list[Segment], bytes]:
    elf = source / core / f"{core}.elf"
    if elf.stat().st_size > 2 << 20:
        raise ValueError("Unexpectedly large ARM ELF")
    _, limit = CORES[core]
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
        # Prefer the actual object over a later weak file marker with the
        # same stem (airspy_nos_conf.c.<hash>), retaining LTO aliases.
        if "." in symbol:
            addresses.setdefault(symbol.split(".")[0], int(addr, 16))
        else:
            addresses[symbol] = int(addr, 16)
    if bad := FORBIDDEN.intersection(addresses):
        raise ValueError(f"{core} contains forbidden flash or USB functions {sorted(bad)}")
    if core == "airspy_m0" and not {"r2_complete", "r2_diag"} <= addresses.keys():
        raise ValueError("R2 completion callback or diagnostics missing from the linked M0")
    if core == "airspy_rom_to_ram" and "si5351c_read" not in addresses:
        raise ValueError("Missing reference-clock snapshots")
    entry, segments = load_segments(elf.read_bytes())
    return addresses, segments, check_layout(core, addresses, entry, segments)


def build(directory: Path, *, repeat: bool = False) -> None:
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
    with urllib.request.urlopen(URL, timeout=30) as response:
        archive = response.read((2 << 20) + 1)
    first = cross_link(directory / "source", archive, label)
    if repeat:
        second = cross_link(directory / "repeat", archive, label)
        for core in CORES:
            if first[core] != second[core]:
                raise ValueError(f"{core} loadable segments differ across clean builds")
        print("All three ARM loadable images matched across two clean builds.")
    print(f"Cross-link checks passed for {label}. No device or boot test performed.")


def cross_link(source: Path, archive: bytes, label: str) -> dict[str, list[Segment]]:
    unpack(source, archive)
    subprocess.run([sys.executable, HERE / "overlay.py", source], check=True, timeout=30)
    prepare(source)

    # Only build specific link targets. Do not inherit caller make flags or
    # run the upstream default, image-generation or device targets.
    def make(component: str, *targets: str) -> None:
        subprocess.run(
            ["make", "-j1", *targets],
            cwd=source / component,
            env={"PATH": os.environ["PATH"], "LC_ALL": "C", "TMPDIR": str(source)},
            check=True,
            timeout=120,
        )

    make("libopencm3", "lib")
    images = {}
    for core in ("airspy_m0", "airspy_m0s"):
        # A 64 KiB default ELF page can pull the headers and padding into the
        # M0 PT_LOAD record, covering its stack, mailbox and both buffer banks.
        make(
            core,
            "LD=arm-none-eabi-gcc -Wl,-z,max-page-size=4096",
            "-o",
            f"{core}.hdr",
            f"{core}.bin",
        )
        _, images[core], payload = inspect_elf(source, core)
        if (source / core / f"{core}.bin").read_bytes() != payload:
            raise ValueError(f"{core} binary disagrees with loaded bytes")
    make("airspy_rom_to_ram", "airspy_rom_to_ram.elf")
    symbols, images["airspy_rom_to_ram"], m4 = inspect_elf(source, "airspy_rom_to_ram")
    # M0s is compiled separately but deliberately halted by upstream M4.
    m0 = (source / "airspy_m0/airspy_m0.bin").read_bytes()
    check_embedded_m0(symbols, m0, m4, label)
    return images


def check_embedded_m0(symbols: dict[str, int], m0: bytes, m4: bytes, label: str) -> None:
    # m0_bin.s pads to 16 bytes and stores the transfer count just after the blob.
    start, stop = symbols.get("m0_bin", -1), symbols.get("m0_bin_size", -1)
    if (
        not 0 <= start < stop <= symbols["_etext"] - 4
        or stop - start != ((len(m0) + 15) & ~15)
        or int.from_bytes(m4[stop : stop + 4], "little") != stop - start
        or label.encode() not in m0
        or m4[start : start + len(m0)] != m0
    ):
        raise ValueError("The linked M4 lacks the labelled M0 image")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--repeat", action="store_true", help="compare two clean links from one download"
    )
    args = parser.parse_args()
    build(args.directory, repeat=args.repeat)
