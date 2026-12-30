"""The board's RFM69HCW radio (chip SX1231H), used only to send short plain FSK messages.

The usual RFM69 libraries put a header of their own before each message, which a weather
sensor does not have, so this sets the few registers itself. Names and numbers are those of
the SX1231H data sheet.

The limits are for the band 868.0 to 868.6 MHz, which short-range devices may use without a
licence in Switzerland and the EU (ERC/REC 70-03: at most 25 mW, on the air for at most 1 %
of the time). Elsewhere other rules hold: do not run this where that band is not free.
"""

import time

BAND = (868_000_000, 868_600_000)
MOST_DBM = 13  # 20 mW into the antenna
BITRATE = 17241  # 58 microseconds a bit
DEVIATION = 35_000
CRYSTAL = 32_000_000
STEP = CRYSTAL / 2**19

OP_MODE, DATA_MODUL, BITRATE_MSB, FDEV_MSB, FRF_MSB = 0x01, 0x02, 0x03, 0x05, 0x07
VERSION, PA_LEVEL, IRQ_FLAGS_2 = 0x10, 0x11, 0x28
PREAMBLE_MSB, SYNC_CONFIG, PACKET_CONFIG_1, PAYLOAD_LENGTH = 0x2C, 0x2E, 0x37, 0x38
FIFO_THRESH, PACKET_CONFIG_2, TEST_PA_1, TEST_PA_2 = 0x3C, 0x3D, 0x5A, 0x5C
SLEEP, STANDBY, TRANSMIT = 0x00, 0x04, 0x0C
PACKET_SENT = 0x08
CHIP = 0x24


class Radio:
    """`read(register)` gives a byte, `write(register, bytes)` writes from there on."""

    def __init__(self, read, write):
        self.read, self.write = read, write
        if read(VERSION) != CHIP:
            raise RuntimeError("the radio on the board does not answer")

    def setup(self, hertz, dbm, sync, preamble_bytes, length):
        half = DEVIATION + BITRATE // 2
        if not BAND[0] + half <= hertz <= BAND[1] - half:
            raise ValueError("the frequency is outside 868.0 to 868.6 MHz")
        if not -2 <= dbm <= MOST_DBM:
            raise ValueError("the power is -2 to 13 dBm")
        self.write(OP_MODE, bytes((STANDBY,)))
        self.write(DATA_MODUL, bytes((0,)))  # packets, FSK, no shaping
        self.write(BITRATE_MSB, round(CRYSTAL / BITRATE).to_bytes(2, "big"))
        self.write(FDEV_MSB, round(DEVIATION / STEP).to_bytes(2, "big"))
        self.write(FRF_MSB, round(hertz / STEP).to_bytes(3, "big"))
        self.write(PA_LEVEL, bytes((0x40 | int(dbm) + 18,)))  # the HCW has only output PA1
        self.write(TEST_PA_1, bytes((0x55,)))  # its 100 mW mode stays off
        self.write(TEST_PA_2, bytes((0x70,)))
        self.write(PREAMBLE_MSB, preamble_bytes.to_bytes(2, "big"))
        self.write(SYNC_CONFIG, bytes((0x80 | len(sync) - 1 << 3,)) + sync)
        self.write(PACKET_CONFIG_1, bytes((0,)))  # as long as said, no whitening, no CRC
        self.write(PAYLOAD_LENGTH, bytes((length,)))
        self.write(FIFO_THRESH, bytes((0x80 | length - 1,)))  # start when something is there
        self.write(PACKET_CONFIG_2, bytes((0,)))  # no encryption

    def send(self, data, wait=time.sleep):
        """Put one message on the air. The transmitter is off again when this returns, also
        when something goes wrong."""
        try:
            self.write(OP_MODE, bytes((STANDBY,)))
            self.write(0x00, data)
            self.write(OP_MODE, bytes((TRANSMIT,)))
            for _ in range(20):  # it takes 28 ms
                wait(0.005)
                if self.read(IRQ_FLAGS_2) & PACKET_SENT:
                    return
            raise RuntimeError("the radio did not finish sending")
        finally:
            self.write(OP_MODE, bytes((STANDBY,)))
            self.write(OP_MODE, bytes((SLEEP,)))
