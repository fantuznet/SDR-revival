# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply the R2 experiment to a clean, disposable Airspy One source tree."""

import hashlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
M0 = "airspy_m0/airspy_m0.c"
ENDPOINTS = "airspy_m0/usb_endpoint.c"
REQUESTS = "airspy_m0/airspy_usb_req.c"
FLASH = "common/w25q80bv.c"
CORE = "common/airspy_core.c"
USB = "common/usb.c"
ORIGINAL = {
    USB: "433030d991538f2dc429e93ebc27021d0591c4626bca1c8b442076dd75cb40c4",
    CORE: "060efce2c6d9ca3fd0be5714739e54c9f64b13c3d8f45dde6a8f78b708fddc98",
    M0: "5db70849d7360bbd18c8d3b39b85d1b4b71124a59ecbfbd62943dd40c67d46d4",
    ENDPOINTS: "2d95149f17d5310830842f61daa1a0a7d3814876e260af417a278b1de835a1fa",
    REQUESTS: "d19ed73319ac8d2080bfd5a3662a9ce4a23b415f20c565a2abbaf22401f7e655",
    FLASH: "d827c1f0abd2a4d177ec65f56c74191af8a10bc18e1a3e26e6b9ace438f973eb",
}
ALLOWED = frozenset(
    [
        "RECEIVER_MODE",
        "SI5351C_READ",
        "R820T_READ",
        "BOARD_ID_READ",
        "VERSION_STRING_READ",
        "BOARD_PARTID_SERIALNO_READ",
        "SET_SAMPLERATE",
        "SET_FREQ",
        "SET_LNA_GAIN",
        "SET_MIXER_GAIN",
        "SET_VGA_GAIN",
        "SET_LNA_AGC",
        "SET_MIXER_AGC",
        "SET_RF_BIAS_CMD",
        "GET_SAMPLERATES",
        "SET_PACKING",
    ]
)


def section(source, start, stop, replacement=""):
    first = source.index(start)
    return source[:first] + replacement + source[source.index(stop, first + len(start)) :]


def requests(source):
    # Each transfer stage goes through the same dispatch table. Empty entries stall.
    entries = re.findall(
        r"^  vendor_request_handler\[AIRSPY_(\w+)\] = (usb_vendor_request_\w+);$",
        source,
        re.MULTILINE,
    )
    keep = {cmd: handler for cmd, handler in entries if cmd in ALLOWED}
    if keep.keys() != ALLOWED or len(entries) != 28:
        raise ValueError("unrecognized Airspy command table")
    for command, handler in entries:
        if command not in ALLOWED:
            start = "usb_request_status_t " + handler + "("
            first = source.index(start)
            source = source[:first] + source[source.index("\n}\n", first) + 3 :]
    source = section(
        source,
        "  /* TODO remove this code, for test",
        "\n}\n",
        "".join(
            f"  vendor_request_handler[AIRSPY_{key}] = {name};\n" for key, name in keep.items()
        ),
    )
    source = section(
        source,
        "    if(endpoint->setup.index == 1)",
        "    usb_transfer_schedule_ack",
        """    if (endpoint->setup.index != 0)
      return USB_REQUEST_STATUS_STALL;
    disable_biast_power();
""",
    )
    return source.replace(
        "    switch( endpoint->setup.value )",
        """    if (endpoint->setup.value == RECEIVER_MODE_RX &&
        airspy_conf->conf_hw.hardware_type != HW_TYPE_AIRSPY_NOS)
      return USB_REQUEST_STATUS_STALL;
    switch( endpoint->setup.value )""",
    )


def apply(root):
    sources = {}
    for path, expected in ORIGINAL.items():
        data = (root / path).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"expected pristine upstream {path}")
        sources[path] = data.decode("utf-8").replace("\r\n", "\n")
    version = (HERE / "VERSION").read_text().strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+-alpha\.\d+", version) or len(version) > 24:
        raise ValueError("invalid lab version")
    sources[ENDPOINTS] = (
        sources[ENDPOINTS]
        .replace(
            '#include "usb_device.h"',
            '#include "usb_device.h"\n#include "usb.h"\n#include "rx_queue.h"',
        )
        .replace(
            ".transfer_complete = usb_queue_transfer_complete,",
            ".transfer_complete = r2_complete,",
            1,
        )
    )
    sources[M0] = (
        sources[M0]
        .replace(
            '#include "airspy_m0.hdr"',
            """#include "airspy_m0.hdr"
#include <libopencm3/cm3/cortex.h>
void r2_submit(uint32_t base, uint32_t offset, uint32_t length);""",
        )
        .replace(
            '" " AIRSPY_FW_GIT_TAG " " AIRSPY_FW_CHECKIN_DATE', f'" SDR-revival lab {version}"'
        )
    )
    sources[M0] = section(
        sources[M0],
        "    uint32_t offset = get_usb_buffer_offset();",
        "\n  }\n}",
        """    cm_disable_interrupts();
    __asm__ volatile ("" ::: "memory");
    if (get_receiver_mode() == RECEIVER_MODE_RX) {
      const uint32_t offset = get_usb_buffer_offset();
      const uint32_t length = get_usb_buffer_length();
      if (offset != *last_offset_m0 && get_usb_buffer_offset() == offset) {
        r2_submit((uint32_t)usb_bulk_buffer, offset, length);
        *last_offset_m0 = offset;
      }
    }
    __asm__ volatile ("" ::: "memory");
    cm_enable_interrupts();""",
    )
    # Order the controller-visible descriptor and queue head before the MMIO prime.
    marker = "USB_TD_DTD_TOKEN_STATUS_ACTIVE | USB_TD_DTD_TOKEN_STATUS_HALTED );"
    sources[USB] = sources[USB].replace(
        marker, marker + '\n  __asm__ volatile ("dmb" ::: "memory");', 1
    )
    # Keep the four existing M4 status observations visible to a debugger.
    # Do not introduce I2C traffic, change clock selection or export a USB command.
    sources[CORE] = sources[CORE].replace(
        "uint8_t si5351c_read[4]", "volatile uint8_t si5351c_read[4]"
    )
    sources[REQUESTS] = requests(sources[REQUESTS])
    sources[FLASH] = section(sources[FLASH], "void w25q80bv_write_enable(void)", "/* read data */")
    with (root / "airspy_m0/rx_queue.h").open("xb") as header:
        header.write((HERE / "rx_queue.h").read_bytes())
    for name, source in sources.items():
        (root / name).write_text(
            f"/* Modified 2026-12-28 by SDR-revival, source lab {version}. */\n" + source
        )


if __name__ == "__main__":
    apply(Path(sys.argv[1]))
