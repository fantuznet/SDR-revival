# Amateur satellites and the ISS

Amateur satellites send pictures (SSTV), packets with their battery voltage and
temperatures, and Morse beacons, most of them between 435 and 438 MHz. The ISS sends
APRS packets and, some weeks a year, pictures. This page is about receiving them with
the box; nothing here transmits.

## Read a recorded pass by hand

```bash
python3 -m sdrdsp downlink pass.sigmf-meta out --plan plan.json
python3 -m sdrdsp downlink pass.sigmf-meta out --freq 437.625M --mode sstv
```

`sdrdsp downlink` cuts the satellite's channel out of a recording, takes the Doppler
shift off and runs the decoders:

| `--mode` | What it reads |
| --- | --- |
| `sstv` | Pictures: Robot 24, 36 and 72, PD 50 to 290, Martin 1 and 2, Scottie 1, 2 and DX. Robot 36, PD 120, Martin 1 and Scottie 1 also without the header, when the pass begins inside a picture |
| `afsk` | AX.25 packets at 1200 baud in tones, as APRS is |
| `fsk` | AX.25 packets at 1200 to 9600 baud, scrambled (G3RUH). `--baud` says which |
| `cw` | Morse beacons, 8 to 40 words a minute, anywhere within 3 kHz |

It writes the pictures as PNG, the packets as `packets.jsonl` and as `packets.kss` (KISS,
for `gr_satellites NAME --kiss_in packets.kss`), and says how long a signal was there and
how strong. A steady carrier from the ground does not count as a signal.

At 437 MHz the Doppler shift moves a satellite by up to 10 kHz to either side.
`plan.json` tells `sdrdsp downlink` how; the box writes it from the satellite's orbit.
Without it (`--freq`) the frequency is taken as steady, which finds little of a real pass.

## How well the decoders work

Measured with made-up signals in noise:

| Signal | Read down to |
| --- | --- |
| Robot 36 picture, 3 kHz deviation | whole at 6 dB over the noise in 15 kHz, parts of it at 4 dB |
| 9600 baud packets of 80 bytes | all at 12 dB for each bit (Eb/N0), 35 of 40 at 10 dB |
| 9600 baud packets of 240 bytes | 37 of 40 at 12 dB, 34 of 40 at 11 dB |
| Morse beacon, 12 or 20 words a minute | without errors at 3 dB over the noise in 500 Hz, about 1 % wrong letters at 0 dB |

Ten minutes of noise gave no Morse text and 40 seconds no packet and no picture. Two
published recordings of real satellites give the packets in them (KOYO, US01), and a
published Martin 1 picture comes out whole
([scripts/ci/recordings.sh](../scripts/ci/recordings.sh)).
