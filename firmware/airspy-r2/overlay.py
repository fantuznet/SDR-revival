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
NOS = "common/airspy_nos_conf.c"
USB = "common/usb.c"
M4 = "airspy_m4/airspy_m4.c"
ADC = "airspy_m4/adchs.c"
GEOMETRY = "airspy_m4/adchs.h"
IPC = "libopencm3/lib/lpc43xx/ipc.c"
I2C = "libopencm3/lib/lpc43xx/i2c.c"
ORIGINAL = {
    I2C: "859e50a87ec8610e7a5716c77ec501a561aaf12dc860fdd15f43bfb6d9f13846",
    IPC: "14819e2647fd8bef882279f7c0dad48a2578989e5acc3e2fbd2fde3f28743f01",
    NOS: "e11c902b4b92fbbbc7664d2c438682fcf7eccfcd3affad22559d5d6cde3f790e",
    M4: "e277ea76a5d1c4002c71d69b6adc433342f6168ddd76158c9d331aca90a28a7c",
    ADC: "f59afc35866a98fc9320c413b57d6cb120b6b1a1ebf367948bee80f99b921e4e",
    GEOMETRY: "d40b275006979d02f8b219943b1e0cbd0683f63e9ea951b85f09765f16f077a5",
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


def guard_stream_changes(source):
    # Stock accepts packing 0/1. Upstream 4ddd73b also accepts 2 without
    # a distinct M4 format. Never silently drop the idle guard on a rebase.
    for command, marker in (
        ("set_packing_command", "    if(endpoint->setup.index > 1)"),
        ("set_samplerate", "    conf_no = endpoint->setup.index;"),
    ):
        start = source.index(f"usb_request_status_t usb_vendor_request_{command}(")
        end = source.index("\n}", start)
        if source.count(marker, start, end) != 1:
            raise ValueError(f"unexpected {command} selector")
        at = source.index(marker, start, end)
        guard = """    if (get_receiver_mode() != RECEIVER_MODE_OFF || !r2_idle())
      return USB_REQUEST_STATUS_STALL;
"""
        source = source[:at] + guard + source[at:]
    return source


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
    # The stock rate and packing handlers can restart the ADC without
    # draining bulk IN. Refuse live changes before any state is modified.
    source = source.replace('#include "airspy_rx.h"', '#include "airspy_rx.h"\nbool r2_idle(void);')
    source = guard_stream_changes(source)
    return source.replace(
        "    switch( endpoint->setup.value )",
        """    if (endpoint->setup.value == RECEIVER_MODE_RX &&
        (!endpoint->device || !endpoint->device->configuration ||
         !endpoint->device->configuration->number ||
         airspy_conf->conf_hw.hardware_type != HW_TYPE_AIRSPY_NOS ||
         get_receiver_mode() != RECEIVER_MODE_OFF || !r2_idle()))
      return USB_REQUEST_STATUS_STALL;
    switch( endpoint->setup.value )""",
    )


def mailbox(source):
    # The linker reserves three aligned command words. Use whole-word
    # accesses so an unrelated wake cannot combine parts of two requests.
    source = source.replace(
        "extern uint32_t cm0_data_share;",
        """extern volatile airspy_mcore_t cm0_data_share[3];
_Static_assert(sizeof(airspy_mcore_t) == 4, "unexpected mailbox word");""",
    )
    for index, ptr in enumerate(
        ("(&cm0_data_share)", "((&cm0_data_share)+1)", "((&cm0_data_share)+2)")
    ):
        source = source.replace("(airspy_mcore_t *)" + ptr, "&cm0_data_share[" + str(index) + "]")
    return source


def consumer(source, version):
    source = section(
        source,
        "extern uint32_t cm4_data_share;",
        "extern uint32_t cm0_data_share;",
        """#include <libopencm3/cm3/cortex.h>
#include "rx_shared.h"
void r2_service(void);
""",
    )
    source = section(
        source, "volatile uint32_t *usb_bulk_buffer_offset", "volatile airspy_mcore_t *start_adchs"
    )
    source = section(source, "#define get_usb_buffer_offset()", "#define MASTER_TXEV_FLAG")
    source = section(source, "uint8_t* const usb_bulk_buffer =", "const char version_string[]")
    source = source.replace(
        '" " AIRSPY_FW_GIT_TAG " " AIRSPY_FW_CHECKIN_DATE', f'" SDR-revival lab {version}"'
    )
    source = mailbox(source)
    source = re.sub(
        r"(\w+)->conf = (\w+);\s+\1->cmd = (\w+);", r"\1->raw = ((uint32_t)\2 << 8) | \3;", source
    )
    source = section(
        source,
        "  if( device->configuration->number )",
        "\n}\n",
        """  /* NULL is a USB bus reset. A new configuration must not auto-start RX. */
  (void)device;
  set_receiver_mode(RECEIVER_MODE_OFF);""",
    )
    source = source.replace("  phase = 1;", "  phase = 1;\n  r2_tuner_ready();")
    return section(
        source,
        "    uint32_t offset = get_usb_buffer_offset();",
        "\n  }\n}",
        """    cm_disable_interrupts();
    __asm__ volatile ("" ::: "memory");
    if (get_receiver_mode() == RECEIVER_MODE_RX)
      r2_service();
    __asm__ volatile ("" ::: "memory");
    cm_enable_interrupts();""",
    )


def producer(source):
    # Remove both old offset clocks and the in-place foreground packer.
    source = section(source, "#undef DMA_ISR_DEBUG", "#define SLAVE_TXEV_FLAG")
    source = section(source, "extern uint32_t cm4_data_share;", "extern uint32_t adchs_data;")
    source = section(
        source,
        "volatile uint32_t *usb_bulk_buffer_offset =",
        "volatile airspy_mcore_t *start_adchs",
    )
    source = section(
        source, "#ifdef DMA_ISR_DEBUG", "static __inline__ uint32_t get_start_stop_adchs"
    )
    source = section(
        source,
        "void set_packing_state(",
        "void adchs_start(",
        """void set_packing_state(uint8_t state)
{
  use_packing = state != 0;
}

""",
    )
    source = mailbox(source)
    source = re.sub(
        r"\*(\w+) = (\w+)->conf;\s+return\(\2->cmd\);",
        r"uint32_t word = \2->raw;\n  *\1 = (uint8_t)(word >> 8);\n  return (uint8_t)word;",
        source,
    )
    source = section(source, "void dma_isr(void)", "void m0core_isr(void)")
    source = source.replace("  clr_usb_buffer_offset();", "", 1)
    source = source.replace("  LPC_ADCHS->TRIGGER = 1;", "  r2_start();\n  LPC_ADCHS->TRIGGER = 1;")
    source = source.replace("  ADCHS_deinit();", "  r2_stop();\n  ADCHS_deinit();")
    source = source.replace("  clr_usb_buffer_offset();", "  cm4_data_share = (struct r2_pipe){0};")
    source = source.replace("  *usb_bulk_buffer_length = 0x4000;", "")
    return (
        source[: source.index("  usb_bulk_buffer_offset_m4 = &usb_bulk_buffer_offset_uint32_m4;")]
        + """
  while (true)
    signal_wfe();
}
"""
    )


def startup(source):
    # Only the R2 is in scope. A failed clock-chip probe is not identification
    # of a Mini. The pinned NOS definition includes all expansion records.
    source = section(
        source,
        "  if (si5351c_disable_oeb_pin_control() == true)",
        "  /* Compute & update 1st",
        """  if (!si5351c_disable_oeb_pin_control())
    r2_boot_stop(R2_NO_SI5351C);
  if (r2_nos_size != 620 || r2_nos_size > AIRSPY_CONF_MAX_DATA_SIZE)
    r2_boot_stop(R2_BAD_CONFIG);
  src = (unsigned char *)((uint32_t)&airspy_nos_conf | ROMFLASH_BASE_ADDR);
  dest = (unsigned char *)airspy_conf;
  for (uint32_t i = 0; i < AIRSPY_CONF_MAX_DATA_SIZE; ++i)
    dest[i] = i < r2_nos_size ? src[i] : 0;
  r2_check_nos(dest);

""",
    )
    # Use the four existing status reads without changing the selected table.
    if source.count("si5351c_read_single(0)") != 4:
        raise ValueError("unexpected Si5351 status reads")
    for i in range(4):
        source = source.replace("si5351c_read_single(0)", f"r2_clock_read({i})", 1)
    # Only the first PLL1 wait is on the low-speed startup path.
    for old, new in (
        (
            "#define ROMFLASH_BASE_ADDR",
            '#define R2_BOOT_OWNER\n#include "rx_boot.h"\n#define ROMFLASH_BASE_ADDR',
        ),
        (
            "  GPIO1_DIR |= PIN_EN_BIAST;\n  disable_biast_power();",
            "  disable_biast_power();\n  GPIO1_DIR |= PIN_EN_BIAST;",
        ),
        (
            "while (!(CGU_PLL1_STAT & CGU_PLL1_STAT_LOCK));",
            "r2_boot_wait(&CGU_PLL1_STAT, CGU_PLL1_STAT_LOCK, true, R2_PLL1_LOCK);",
        ),
        (
            "while (CGU_PLL0USB_STAT & CGU_PLL0USB_STAT_LOCK);",
            "r2_boot_wait(&CGU_PLL0USB_STAT, CGU_PLL0USB_STAT_LOCK, false, R2_USB_UNLOCK);",
        ),
        (
            "while (!(CGU_PLL0USB_STAT & CGU_PLL0USB_STAT_LOCK));",
            "r2_boot_wait(&CGU_PLL0USB_STAT, CGU_PLL0USB_STAT_LOCK, true, R2_USB_LOCK);",
        ),
    ):
        if old not in source:
            raise ValueError(f"missing R2 startup statement {old}")
        source = source.replace(old, new, 1)
    return source


def clock_bus(source):
    # The vendor driver returns DAT even after SI times out. Replace only
    # the three I2C0 waits. I2C1 drives the tuner and remains independent.
    marker = "#define I2C_TIMEOUT (10000)"
    source = source.replace(
        marker, marker + '\n#define R2_CLOCK_BUS\n#include "../../../common/rx_boot.h"'
    )
    wait = """  timeout = 0;
  while( (!(I2C0_CONSET & I2C_CONSET_SI)) && (timeout < I2C_TIMEOUT) )
  {
    timeout++;
  }"""
    for function, expected in (
        ("tx_start", "r2_i2c_state ? 0x10 : 0x08"),  # repeated or initial START
        ("tx_byte", "r2_address_ack(byte)"),
        ("rx_byte", "0x58"),  # final byte received, master sent NACK
    ):
        start = source.index("  uint32_t timeout;", source.index(f"i2c0_{function}("))
        end = source.index("\n}", start)
        body = source[start:end]
        if body.count(wait) != 1:
            raise ValueError(f"unexpected I2C0 wait in {function}")
        body = body.replace("  uint32_t timeout;\n\n", "").replace(
            wait, f"  r2_i2c_wait({expected});"
        )
        source = source[:start] + body + source[end:]
    return source.replace("void i2c0_stop(void)\n{", "void i2c0_stop(void)\n{\n  r2_i2c_state = 0;")


def peripheral_waits(sources):
    # Keep the vendor register conditions and reset writes. Other waits
    # (including those in running streams) are outside this startup replay.
    for path, waits in (
        (
            ADC,
            (
                ("!(LPC_GPDMA->CONFIG & 0x01)", "DMA_ENABLE"),
                ("(RESET_ACTIVE_STATUS1 & RESET_CTRL1_ADCHS) != RESET_CTRL1_ADCHS", "ADC_RESET"),
                ("LPC_ADCHS->STATUS0 & STATUS0_CLEAR", "ADC_STATUS0"),
                ("LPC_ADCHS->STATUS1", "ADC_STATUS1"),
            ),
        ),
        (
            USB,
            (
                ("(RESET_ACTIVE_STATUS0 & RESET_CTRL0_USB0_RST) == 0", "USB_RESET"),
                ("USB0_ENDPTPRIME & mask", "USB_PRIME"),
                ("USB0_ENDPTFLUSH & mask", "USB_FLUSH"),
                ("usb_controller_is_resetting()", "USB_CONTROLLER"),
            ),
        ),
    ):
        source = '#include "rx_boot.h"\n' + sources[path]
        for condition, code in waits:
            original = r"while\s*\(\s*" + re.escape(condition) + r"\s*\);"
            cleanup = "LPC_GPDMA->CONFIG = 0" if code == "DMA_ENABLE" else "(void)0"
            source, count = re.subn(
                original, f"R2_WAIT_WHILE({condition}, R2_{code}, {cleanup});", source
            )
            if count != 1:
                raise ValueError(f"expected one wait for {code}")
        sources[path] = source

    # Confirm M0SUB is parked before the M0APP copy and release. Otherwise
    # a timeout while parking M0SUB could race the peer's USB startup.
    sources[M0] = '#include "rx_boot.h"\n' + sources[M0].replace(
        "  usb_run(&usb_device);", "  r2_live_io = 1;\n  usb_run(&usb_device);"
    )
    sources[M4] = '#include "rx_boot.h"\n' + section(
        sources[M4],
        "  /* Start M0 */",
        "  while (true)",
        """  ipc_halt_m0s();
  CCU1_CLK_PERIPH_CORE_CFG &= ~(1);
  r2_live_io = 1;
  m0_startup();

""",
    )
    ipc = '#include "../../../common/rx_boot.h"\n' + sources[IPC]
    for condition, code in (
        ("rst_active_status0 & RESET_CTRL0_M0_SUB_RST", "SUB_HALT"),
        ("rst_active_status1 & RESET_CTRL1_M0APP_RST", "PEER_HALT"),
        ("!(rst_active_status1 & RESET_CTRL1_M0APP_RST)", "PEER_RELEASE"),
    ):
        marker = f"while ({condition}) {{"
        if ipc.count(marker) != 1:
            raise ValueError(f"unexpected IPC wait for {code}")
        # Withdraw a timed-out release. A reset request alone cannot
        # establish that a delayed peer is physically quiescent.
        cleanup = ""
        if code == "PEER_RELEASE":
            cleanup = "RESET_CTRL1 = (~rst_active_status1) | RESET_CTRL1_M0APP_RST;"
        ipc = ipc.replace(
            marker,
            f"""uint32_t remaining = R2_IO_POLLS;
    {marker}
        if (--remaining == 0) {{
            {cleanup}
            r2_boot_stop(R2_{code});
        }}""",
        )
    sources[IPC] = ipc

    # A finite attempt count alone does not bound a blocked SPI byte.
    # Retain the SSP0 order and release chip select even on a stalled read.
    flash = section(
        sources[FLASH],
        "  device_id = 0;",
        "\n}\n",
        """  for (unsigned i = 0; r2_live_io || i < R2_ID_ATTEMPTS; ++i) {
    device_id = w25q80bv_get_device_id();
    if (device_id == W25Q80BV_DEVICE_ID_RES || device_id == S25FL032P_DEVICE_ID_RES)
      return;
  }
  r2_boot_stop(R2_FLASH_ID);""",
    )
    flash = flash.replace("ssp_transfer(SSP0_NUM, ", "r2_flash_byte(")
    sources[FLASH] = flash.replace(
        "uint8_t device_id;",
        """#include "rx_boot.h"
uint8_t device_id;

static void r2_flash_wait(uint32_t mask, uint32_t expected, uint32_t reason)
{
  for (uint32_t i = 0; i < R2_IO_POLLS; ++i)
    if ((SSP0_SR & mask) == expected)
      return;
  gpio_set(PORT_SSP0_SSEL, PIN_SSP0_SSEL);
  r2_boot_stop(reason);
}

static uint8_t r2_flash_byte(uint8_t value)
{
  if (r2_live_io)
    return ssp_transfer(SSP0_NUM, value);
  r2_flash_wait(SSP_SR_TNF, SSP_SR_TNF, R2_FLASH_TX);
  SSP0_DR = value;
  r2_flash_wait(SSP_SR_BSY, 0, R2_FLASH_BUSY);
  r2_flash_wait(SSP_SR_RNE, SSP_SR_RNE, R2_FLASH_RX);
  return SSP0_DR;
}""",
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
    sources[M0] = consumer(sources[M0], version)
    sources[M4] = producer(sources[M4])
    sources[GEOMETRY] = (
        sources[GEOMETRY]
        .replace("#define USB_BULK_BUFFER_START (0x20004000)", '#include "rx_shared.h"')
        .replace("ADCHS_DATA_BUFFER (USB_BULK_BUFFER_START)", "ADCHS_DATA_BUFFER (r2_adc_base)")
        .replace("ADCHS_DATA_BUFFER_SIZE_BYTE (32768)", "ADCHS_DATA_BUFFER_SIZE_BYTE (16384)")
        .replace("ADCHS_DMA_NUM_LLI (4)", "ADCHS_DMA_NUM_LLI (2)")
    )
    # Both two-entry branches of the vendor LLI setup request a terminal
    # count after each descriptor. Keep that linking logic and DMA settings.
    sources[ADC] += """
_Static_assert(ADCHS_DATA_BUFFER_SIZE_BYTE == 2 * R2_BYTES, "wrong ADC ring size");
_Static_assert(ADCHS_DMA_NUM_LLI == 2, "expected alternating DMA halves");
#include "rx_capture.h"
"""
    # Order the controller-visible descriptor and queue head before the MMIO prime.
    marker = "USB_TD_DTD_TOKEN_STATUS_ACTIVE | USB_TD_DTD_TOKEN_STATUS_HALTED );"
    sources[USB] = sources[USB].replace(
        marker, marker + '\n  __asm__ volatile ("dmb" ::: "memory");', 1
    )
    # A bus reset invalidates the setup and completion bits in the same
    # status snapshot. Dispatching UI first can start a stale RX request.
    reset = """  if( status & USB0_USBSTS_D_URI ) {
    // USB reset received.
    usb_bus_reset(usb_device_usb0);
  }
"""
    ui = "  if( status & USB0_USBSTS_D_UI ) {"
    if sources[USB].count(reset) != 1 or sources[USB].count(ui) != 1:
        raise ValueError("unexpected USB interrupt dispatch")
    sources[USB] = (
        sources[USB]
        .replace(reset, "")
        .replace(
            ui,
            """  if (status & USB0_USBSTS_D_URI) {
    usb_bus_reset(usb_device_usb0);
    return;
  }

"""
            + ui,
        )
    )
    sources[NOS] += "\nconst uint32_t r2_nos_size = sizeof(airspy_nos_conf);\n"
    sources[CORE] = startup(sources[CORE])
    sources[I2C] = clock_bus(sources[I2C])
    # Keep the four existing M4 status observations visible to a debugger.
    # Do not introduce I2C traffic, change clock selection or export a USB command.
    sources[CORE] = sources[CORE].replace(
        "uint8_t si5351c_read[4]", "volatile uint8_t si5351c_read[4]"
    )
    sources[REQUESTS] = requests(sources[REQUESTS])
    sources[FLASH] = section(sources[FLASH], "void w25q80bv_write_enable(void)", "/* read data */")
    peripheral_waits(sources)
    for target in (
        "airspy_m0/rx_queue.h",
        "common/rx_shared.h",
        "airspy_m4/rx_capture.h",
        "common/rx_boot.h",
    ):
        with (root / target).open("xb") as header:
            header.write((HERE / Path(target).name).read_bytes())
    for name, source in sources.items():
        (root / name).write_text(
            f"/* Modified 2026-12-29 by SDR-revival, source lab {version}. */\n" + source
        )


if __name__ == "__main__":
    apply(Path(sys.argv[1]))
