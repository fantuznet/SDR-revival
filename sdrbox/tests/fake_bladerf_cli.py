"""A stand-in for `bladeRF-cli` that logs and exits like the real one.

No radio is involved. The behaviour copied from Nuand's 2024.05 sources
(libbladeRF 2.5.0, the version Debian 13 and Ubuntu 26.04 ship):

- backend/usb/usb.c logs one INFO line per flash page or block to stderr,
  ended by \\r, with \\n only on the last one. The x115 FPGA region is 14080
  pages: about 1.2 MB of log for one backup.
- usb_read_flash_pages drops a page read error on its way out, so the CLI
  still saves the image, padded with zeros. "Done reading" is then missing.
- input_loop returns 0 for commands given with -e even when they failed. Only
  the "Error:" text tells. -f and -L do return their status.

FAKE_BLADERF picks a fault: read-error, no-file, truncated, restore-error,
write-error, ctrl-c (its parent gets one in the middle of a write). FAKE_BLADERF_INFO is the file printed for `info`, FAKE_BLADERF_LOG
gets one line per finished flash operation.
"""

import hashlib
import os
import signal
import struct
import sys
import time

SERIAL = "f12ce1037830a1b27f3ceeba1f521413"
SRC = "host/libraries/libbladeRF/src/"
# region -> (image type, address, length), as in flash_backup.c
REGIONS = {
    "fw": (1, 0x0, 0x30000),
    "fpga115": (3, 0x40000, 0x370000),
    "cal": (6, 0x30000, 0x100),
}
FAULT = os.environ.get("FAKE_BLADERF", "")


def image(region, data=None, serial=SERIAL):
    """The file `flash_backup` writes (image.c, pack_image)."""
    kind, address, length = REGIONS[region]
    data = b"\xff" * length if data is None else data
    head = struct.pack(">HHHQ", 0, 1, 0, 1766573432) + serial.encode().ljust(33, b"\0")
    body = head + bytes(128) + struct.pack(">III", kind, address, len(data)) + data
    digest = hashlib.sha256(b"bladeRF" + bytes(32) + body).digest()
    return b"bladeRF" + digest + body


def info(line, text, end="\n"):
    sys.stderr.write(f"[INFO @ {SRC}backend/usb/usb.c:{line}] {text}{end}")


def done(what):
    with open(os.environ["FAKE_BLADERF_LOG"], "a") as log:
        log.write(what + "\n")


def sweep(verb, first, count, unit="page", stop=None):
    ing = verb + "ing"
    info(619, f"{ing} {count} {unit}{'' if count == 1 else 's'} starting at {unit} {first}")
    for i in range(count):
        if i == stop:
            return
        last = i + 1 == count
        percent = 100 if last else 100 * i // count
        info(623, f"{ing} {unit} {first + i} ({percent}%)...", "\n" if last else "\r")
    info(636, f"Done {ing.lower()} {count} {unit}{'' if count == 1 else 's'}")


def flash_backup(path, region):
    _, address, length = REGIONS[region]
    pages = length // 256
    if FAULT == "no-file" and region != "cal":
        sys.stderr.write("\n  flash_backup: Failed to write image file.\n\n")
        sys.stderr.write("\n  Error: File or device I/O failure\n\n")
        return
    stop = pages // 2 if FAULT == "read-error" and region != "cal" else None
    sweep("Read", address // 256, pages, stop=stop)
    blob = image(region)
    if FAULT == "truncated" and region != "cal":
        blob = blob[: len(blob) // 2]
    with open(path, "wb") as f:
        f.write(blob)
    done(f"backup {region}")


def flash_restore(path):
    if FAULT == "restore-error":
        sys.stderr.write("\n  Error: Checksum mismatch\n\n")
        return
    sweep("Eras", 4, 55, "block")
    sweep("Writ", 1024, 14080)
    done("restore")


def write(option, value):
    if FAULT == "write-error":
        sys.stderr.write("Error: An unexpected error occurred\n")
        return 255
    sweep("Eras", 4, 55, "block")
    if FAULT == "ctrl-c":
        os.kill(os.getppid(), signal.SIGINT)
        time.sleep(0.3)
    if value != "X":
        sweep("Writ", 1024, 1)
        sweep("Writ", 1025, 13952)
        sweep("Read", 1024, 1)
        sweep("Read", 1025, 13952)
        print("Successfully wrote FPGA bitstream to flash!")
    done(f"{option} {os.path.basename(value)}")
    return 0


def main(argv):
    if argv == ["-p"]:
        print(f"\n  Description:    Nuand bladeRF\n  Serial:         {SERIAL}\n")
        return 0
    if argv[0] == "-d":
        argv = argv[2:]
    if argv[0] in ("-L", "-f"):
        return write(*argv)
    for command in argv[1::2]:
        name, *rest = command.split()
        if name == "info":
            with open(os.environ["FAKE_BLADERF_INFO"]) as f:
                print(f.read())
        elif name in ("flash_backup", "flash_restore"):
            globals()[name](*rest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
