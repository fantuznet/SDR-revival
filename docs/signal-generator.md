# A small signal generator for testing receivers

A small board with the clock chip Si5351A makes a steady signal from 8 kHz to
160 MHz. With an attenuator and a cable it answers questions that an antenna leaves open: is this
radio deaf or is nobody on the air, how far is its clock off, does the filter or the converter
work. `sdrbox siggen` drives it from the box.

Not tried on a real board yet: the program was tested against a simulated chip and adapter that
follow the makers' documents.

> [!WARNING]
> **By cable only, never on an antenna.** The signal is a square wave: it would be heard on many
> frequencies at once, where you have no right to send.
>
> **Never without an attenuator.** The board gives up to about 14 dBm. A HackRF can break above
> -5 dBm. Put at least 30 dB into the cable; 60 dB is right for most tests.

## Parts

| Part | Adafruit number |
| --- | --- |
| Si5351A clock generator board | 5640 |
| USB to I2C adapter with MCP2221A | 4471 |
| STEMMA QT cable between the two | 4210 |
| SMA socket for the edge of the board, soldered to output **0** | |
| Attenuators of 30 dB or more in all, SMA cable | |

It needs Linux. On Debian and Ubuntu the kernel knows the adapter, on Raspberry Pi OS the box
speaks to it directly. With the box's packages installed, members of the group `plugdev` can use
it. A computer's own I2C pins work too when you name them, for example
`sdrbox siggen --bus /dev/i2c-1 status` on a Raspberry Pi. The box never tries other I2C buses by
itself, because chips that control voltages sit on them.

## Use it

```bash
sdrbox siggen status
```

says whether the board is there. The program cannot see the attenuator, so you name what is in the
cable each time, and it refuses less than 30 dB:

```bash
sdrbox siggen on 10M --attenuator 60            # until Ctrl-C
sdrbox siggen on 144.3M --attenuator 60 --time 10m
sdrbox siggen off
```

The signal ends with the program, also when it is stopped or its terminal closes. Only a crash of
the computer can leave it on; `sdrbox siggen off` ends that. `--drive` takes 2, 4, 6 or 8 mA; 2 is
the usual one.

**Test a radio.** Stop its station first. This makes one signal after another and lets the radio
look for each:

```bash
sdrbox siggen check nesdr 28M 100M 432.9M --attenuator 60
```

```text
FREQUENCY                  SIGNAL     ABOVE NOISE  OFF BY
28 MHz                     heard      52 dB        +1.24 ppm
100 MHz                    heard      55 dB        +1.21 ppm
432.9 MHz (3 x 144.3 MHz)  not heard
```

(Made-up numbers.) Above 160 MHz the box uses an odd multiple of a lower signal: 432.9 MHz is the
third one of 144.3 MHz. These are weaker, the third by 10 dB and the ninth by 19 dB, and the
strongest signal in the cable is then the lower one. The highest is 1.44 GHz.

## How exact it is

The board has a plain crystal, up to about 30 ppm off, so at 100 MHz the signal may be 3 kHz
beside. Good enough to see whether a radio hears, not to set its clock. With a radio that runs on
[the GPS clock](clock-reference.md) (`clock: external` in the stations file) the box can measure that error
once and correct it from then on:

```bash
sudo sdrbox siggen calibrate hackrf --attenuator 60
```

The crystal still moves by a few ppm with the temperature. Do it again before you measure other
radios, with the board warmed up. For a better clock signal see
[the best carriers](bringup.md#carriers-for-the-other-radios).

The correction is kept in `/var/lib/sdrbox/siggen.json`.

## When it does not work

| It says | Do this |
| --- | --- |
| no signal generator found | Plug in the USB adapter. `lsusb` must show `04d8:00dd`. |
| no permission to open | Add yourself to the group (`sudo usermod -aG plugdev $USER`), log out and in, plug the adapter in again. |
| no Si5351A answers on its cable | The small cable between the boards is loose. |
| the generator does not answer | The same, seen by the kernel's driver. |
| the loop does not lock | It may be another chip at the same address, or its power is too weak: use another USB port. |
| could not be read (does a station use it?) | Stop the station that uses the radio. |
| not heard | The radio is deaf there, or there is too much attenuation, or a filter stands between. Try a frequency that it surely receives first. |
