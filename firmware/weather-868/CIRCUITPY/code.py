"""Weather sensor for the SDR box: a BME280 on an Adafruit Feather RP2040 RFM69 (868 MHz).

Measures once a minute and sends the reading the way a Fine Offset WH25 does, so rtl_433 and
the box's Sensors panel show it like any sensor from a shop. The settings are in
settings.toml. A red light blinks once for each message, three times when something failed.
"""

import os
import time

import board
import busio
import digitalio
import microcontroller
import wh25
from bme280 import BME280
from rfm69fsk import Radio

SHORTEST = 10  # seconds: 0.3 % of the time on the air, where 1 % is allowed


def setting(name, usual):
    try:
        return int(os.getenv(name) or usual)
    except ValueError:
        print(name, "in settings.toml is not a whole number, using", usual)
        return usual


NUMBER = setting("SENSOR_NUMBER", sum(microcontroller.cpu.uid)) & 255
SECONDS = max(SHORTEST, setting("EVERY_SECONDS", 60))
HERTZ = setting("FREQUENCY_KHZ", 868_350) * 1000
DBM = setting("POWER_DBM", 10)

light = digitalio.DigitalInOut(board.LED)
light.switch_to_output(False)
reset = digitalio.DigitalInOut(board.RFM_RST)
reset.switch_to_output(False)
select = digitalio.DigitalInOut(board.RFM_CS)
select.switch_to_output(True)
spi = busio.SPI(board.SCK, MOSI=board.MOSI, MISO=board.MISO)
while not spi.try_lock():
    pass
spi.configure(baudrate=4_000_000)
i2c = board.STEMMA_I2C()
while not i2c.try_lock():
    pass


def blink(times):
    for _ in range(times):
        light.value = True
        time.sleep(0.05)
        light.value = False
        time.sleep(0.15)


def radio_read(register):
    got = bytearray(1)
    select.value = False
    try:
        spi.write(bytes((register,)))
        spi.readinto(got)
    finally:
        select.value = True
    return got[0]


def radio_write(register, data):
    select.value = False
    try:
        spi.write(bytes((register | 0x80,)) + data)
    finally:
        select.value = True


def start_radio():
    reset.value = True
    time.sleep(0.001)
    reset.value = False
    time.sleep(0.01)
    radio = Radio(radio_read, radio_write)
    radio.setup(HERTZ, DBM, wh25.SYNC, wh25.PREAMBLE_BYTES, 8)
    return radio


def start_sensor():
    found = [a for a in i2c.scan() if a in (0x76, 0x77)]
    if not found:
        raise RuntimeError("no BME280 on the cable")

    def read(register, count):
        got = bytearray(count)
        i2c.writeto_then_readfrom(found[0], bytes((register,)), got)
        return got

    return BME280(read, lambda register, value: i2c.writeto(found[0], bytes((register, value))))


radio = sensor = None
print("Sensor number", NUMBER, "every", SECONDS, "s on", HERTZ // 1000, "kHz,", DBM, "dBm")
while True:
    try:
        # Everything is set up again after a fault: a loose cable must not end it.
        radio = radio or start_radio()
        sensor = sensor or start_sensor()
        celsius, percent, hpa = sensor.measure()
        radio.send(wh25.message(NUMBER, celsius, percent, hpa))
        print(f"{celsius:.1f} C  {percent:.0f} %  {hpa:.1f} hPa")
        blink(1)
    except (OSError, RuntimeError, ValueError) as problem:
        print("Problem:", problem)
        radio = sensor = None
        blink(3)
    time.sleep(SECONDS)
