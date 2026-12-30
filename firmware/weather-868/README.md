# An own weather sensor at 868 MHz

A small board that measures temperature, humidity and air pressure and sends them once a minute,
the way a Fine Offset WH25 does. rtl_433 knows that sensor, so the reading appears in the
[Sensors panel](../../docs/dashboard.md#sensors-panel), in the
[station report](../../docs/station-report.md) and in
[Home Assistant](../../docs/home-assistant.md) like one from a shop. Nothing has to be added to the
box.

> [!NOTE]
> Not tried on a real board yet. The signal that the program asks the radio chip for was
> calculated, and rtl_433 23.11 reads it. The program itself ran against made-up pins.

## Parts

| Part | Adafruit number |
| --- | --- |
| Feather RP2040 with RFM69 radio, 868 or 915 MHz | 5712 |
| BME280 sensor board with STEMMA QT sockets | 2652 |
| STEMMA QT cable | 4210 |
| 8.2 cm of wire, soldered into the hole **ANT**, or an antenna with a uFL plug | |

Never let it send without an antenna. No other soldering is needed: plug the cable into both
boards. Power comes from any USB charger.

## Put the program on it

1. Download CircuitPython for this board (a `.uf2` file) from
   [circuitpython.org](https://circuitpython.org/board/adafruit_feather_rp2040_rfm69/).
2. Hold the button **BOOT**, press **RESET** once, and keep holding BOOT until a drive with the name
   `RPI-RP2` appears. Drag the file onto it. A drive with the name `CIRCUITPY` follows.
3. Copy the five files in [CIRCUITPY](CIRCUITPY) onto that drive.

The red light blinks once for each message. Three blinks mean that something failed, mostly the
cable; the board tries again by itself.

`settings.toml` on the drive has the sensor's number, how often it sends, the frequency and the
power. Change it with any editor and save: the board starts again.

## Receive it

The box needs a station at 868 MHz, for example on an RTL-SDR stick:

```yaml
stations:
  weather: {device: nesdr, run: decoder, decoder: rtl_433, freq: 868.3M}
```

The panel shows `Fineoffset-WH25` with the sensor's number after three messages. Click its name to
call it `Balcony`. Two things differ from a bought sensor: the battery always shows as good,
because the board cannot measure its own, and temperatures stop at 62.3 °C, because the format ends
there. The air pressure is that of the place, not at sea level.

Outdoors, keep rain and sun away from both boards, and let air reach the sensor.

## The rules for sending

The band 868.0 to 868.6 MHz is free for small devices like this one, without a licence, with at
most 25 mW and on the air at most 1 % of the time: in Switzerland by
[RIR1008-06](https://www.ofcomnet.ch/api/rir/1008/06), and in most of Europe by the
recommendation [ERC/REC 70-03](https://docdb.cept.org/document/845). In North America and other
places the band is **not** free; do not use the board there.

The program keeps to that whatever the settings say: it refuses other frequencies and more than
13 dBm (20 mW), and sends at most every 10 seconds. A message takes 28 ms, so once a minute is
0.05 % of the time. You remain responsible for what your device sends.

This board has nothing to do with [transmitting from the box](../../docs/transmit.md). The box
only listens to it.
