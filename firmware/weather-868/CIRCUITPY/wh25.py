"""One reading as the Fine Offset WH25 sends it, a common indoor weather sensor.

rtl_433 knows that sensor, so nothing has to be added on the receiving side. FSK, one bit
every 58 microseconds, not coded: a run of 1010 for the receiver to settle, the two bytes
2D D4, and these eight:

    E i  i s t t  h h  p p p p  c c  x x
    |    |   |    |    |        |    the bytes before the sum, XORed, halves swapped
    |    |   |    |    |        sum of the six bytes before, modulo 256
    |    |   |    |    pressure in tenths of a hectopascal
    |    |   |    humidity in percent
    |    |   temperature in tenths of a degree, plus 400: ten bits
    |    battery is low (8), and the two highest bits of the temperature
    kind of sensor, then the number of this one (0 to 255)
"""

SYNC = b"\x2d\xd4"
PREAMBLE_BYTES = 50  # 480 bits with the rest; rtl_433 takes 440 to 510 for this sensor
BITS = 8 * (PREAMBLE_BYTES + len(SYNC) + 8)


def _within(value, low, high):
    return min(high, max(low, round(value)))


def message(number, celsius, percent, hpa, low_battery=False):
    """The eight bytes. Readings outside what fits (-40 to 62.3 degrees) stop at the edge."""
    t = _within(celsius * 10 + 400, 0, 1023)
    p = _within(hpa * 10, 0, 65534)
    b = bytes(
        (
            0xE0 | number >> 4 & 15,
            (number & 15) << 4 | (8 if low_battery else 0) | t >> 8,
            t & 255,
            _within(percent, 0, 100),
            p >> 8,
            p & 255,
        )
    )
    x = 0
    for v in b:
        x ^= v
    return b + bytes((sum(b) & 255, (x & 15) << 4 | x >> 4))
