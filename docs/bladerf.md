# bladeRF Classic with an XB-200

For the **x40 and x115**, start with the onboard oscillator. USB and the
receive cables are enough for a first test. **Leave CLK (J62) disconnected
with the XB-200 fitted**, even in RF bypass. The transverter shares its clock
driver. The bladeRF 2.0 micro uses [different clock inputs](clock-reference.md#how-each-radio-is-read-and-what-that-cannot-tell).

## Connect the receive path

![USB at the top, antenna on RXANT, RXIF to the lower RX socket, optional filter jumper](images/hardware/bladerf-xb200-cabling.svg)

With power off, keep the boards stacked and orient the USB socket at the
top. Use short 50 Ω coax jumpers with standard male SMA plugs at both ends.

| Connection | Where it goes |
| --- | --- |
| Antenna | **RXANT J12** on the upper right edge of the XB-200 |
| Receive jumper | **RXIF J3** on the lower right edge of the XB-200 to **RX J53** on the lower bladeRF board. Leave the upper board's ADC socket alone. |
| Custom filter path | Bridge **RXFILT-ANT J9** and **RXFILT J8** with a second jumper or a suitable filter. The built-in 50, 144 and 222 MHz banks need no bridge. |
| USB 3 data cable | Connect directly to the host after fitting the jumpers. Leave TX off and the transmit sockets unused. |

For a first listening test, fit the custom jumper and substitute a known
local FM station for 98.5 MHz. Run one receiver at a time.

```sh
sdrdsp rx bladerf 98.5M wbfm --setting xb200=custom --meter
```

Keep the J9–J8 path connected for HF or broadcast
FM when automatic selection falls outside the built-in banks. If reception
is weak, check J3–J53 and the selected filter path first.

The board's switches keep their position until the bladeRF loses power.
After reception below 300 MHz the antenna stays on the transverter, and a
program that does not ask for the XB-200 then hears next to nothing at
300 MHz and up. `sdrdsp` detects this and selects the bypass. For
OpenWebRX+ and other programs, keep `xb200=auto` set on every band, or
unplug the bladeRF once.

## Pick an FPGA image that keeps receiving

A bladeRF 1 (x40, x115) stops receiving within a second with the hosted FPGA
images v0.14.0 to v0.15.3, and v0.14.0 is the one Debian 13 and Ubuntu 26.04
install. `scripts/01-install.sh --with-debs`, the live images and the
Raspberry Pi images put a working one before it from the release after 0.23.0
on. `sdrbox firmware status` names the image your PC loads and prints the command
that replaces it: v0.11.1 with Debian's own libbladeRF 2.5.0, v0.16.0 with
libbladeRF 2.6.0. Details and measurements are in
[Which FPGA image the PC loads](firmware.md#which-fpga-image-the-pc-loads).

## Full-duplex RX/TX cabling

![USB at the top. Orange TX from J54 to J1, output J2. Green RX into J12, J3 to J53.](images/hardware/bladerf-xb200-duplex.svg)

**Power down before rewiring.** With USB at the top, the transmit sockets
are on the left and the receive sockets on the right. Keep J62 open.
Use two short 50 Ω SMA male-to-male jumpers between the stacked boards.

| Path | Inter-board jumper | Antenna or load |
| --- | --- | --- |
| TX, left | Lower bladeRF **TX J54** to upper XB-200 **TXIF J1** | **TXANT J2**, upper left. Use a rated 50 Ω dummy load for bench work. For authorized on-air use, fit the appropriate output filter and TX antenna. |
| RX, right | Upper XB-200 **RXIF J3** to lower bladeRF **RX J53** | Separate RX antenna on **RXANT J12**, upper right. Verify isolation from TX before use. |

Leave the purple paths open when using the onboard filters. If selecting
a **custom TX** path, put a suitable transmit filter between **TXFILT J11**
and **TXFILT-ANT J10**. A plain jumper provides no suppression of unwanted
emissions. The **custom RX** path from J9 to J8 accepts a receive filter or
jumper. Leave the ADC and DAC ports unused.

Never feed TX directly into RX or share an antenna with a simple splitter.
Keep TX off until the load, filtering and [receiver protection](rf-frontend.md#transmitting-in-the-same-box)
are verified. This drawing describes the two physical paths. It does not
enable simultaneous streams. The [TX controls](transmit.md) still apply
their normal device reservations and guard rules. OpenWebRX+ is receive-only.

## Select the expansion in setup

The [packaged example](../sdrbox/examples/stations.yaml), first boot and
`sdrbox setup --yes` start a new Classic at 300 MHz and above. With a fitted
XB-200 and **J62 disconnected**, stop other radio applications and check the
serial with `sdrbox devices`. Preview the proposal before saving.

```sh
sudo sdrbox setup --xb200-serial YOUR_SERIAL --dry-run
sudo sdrbox setup --xb200-serial YOUR_SERIAL
```

With just one bladeRF, `--xb200` also selects it. Setup pins the option to
that serial. Older versions could save `xb200: auto` on every board, even with
a serial in the file. When rerunning setup, confirm the intended serial
once or choose `--no-xb200` to remove the option. Setup records a confirmation
comment for each selected `auto` filter; it stays when a station is edited on
the dashboard. Without that comment an unattended
rerun stops and keeps the file intact. For a bladeRF that is not plugged in,
setup leaves the option as it is and says that nobody confirmed it. This check
applies only to setup.
Review existing station files before starting a radio. The wizard checks the FPGA size,
serial and SMB mode via `bladeRF-cli` before it saves an expansion that was
not confirmed before.
An active input, output or unreadable mode stops setup. **Unavailable** can
mean an expansion has reserved J62. Only the operator can confirm which
board is fitted. Recheck the cables and mode whenever hardware changes.

SoapyBladeRF accepts `auto`, `auto1db`, `auto3db`, `50M`, `144M`, `222M`,
`custom` and `disabled`. The alias `bypass` becomes `disabled`. Omit the
option to leave the driver setting untouched. Both omission and bypass
keep native tuning limits. A separate upconverter shifts the bench centre
and reference carrier by its LO only when native tuning cannot reach the
requested frequency.

Run `scripts/05-smoke-test.sh --devices bladerf --no-capture --no-sdrbox`
for identification and a read-only clock check with one board connected.
The script never enables the expansion. With capture requested it uses
433.92 MHz by default and skips a Classic whose J62 mode is anything other
than disabled. A native capture cannot establish that the XB-200 receives
correctly. Follow the receive test above to check the transverter separately.

## Add a GPS reference on J71

![GPSDO through a logic buffer to J71 pin 1, return to J71 pin 2, J62 left open](images/hardware/bladerf-xb200-clock.svg)

The FPGA can trim the onboard 38.4 MHz oscillator against a **10 MHz** square
wave or **1 PPS**. Find the pin 1 mark on the lower board's six-pin J71
header. The drawing shows the header location only.

1. Use a logic buffer or level converter compatible with the source. A 3.3 V
   output needs conversion. A fixed attenuator alone cannot guarantee safe
   logic levels.
2. **Before connecting J71**, check the waveform at the receiver end with an
   oscilloscope under the intended load. Keep the entire waveform within
   **0–1.8 V**, including overshoot and undershoot. Higher voltages can damage
   the FPGA. Keep this branch separate from any 3.3 V distribution line.
3. With power off, connect **J71 pin 2 to ground** and **J71 pin 1 to the
   conditioned signal**. Check access and clearance under the XB-200.
4. With the correct signal present and streaming stopped, open
   `bladeRF-cli -d '*:serial=SERIAL' -i` using the board's serial. For a
   10 MHz feed, run `set vctcxo_tamer 10MHz` and `print vctcxo_tamer`.
   Use `set vctcxo_tamer 1PPS` for a pulse-per-second source. To return to
   free running, run `set vctcxo_tamer disabled` before removing the feed.

Close the CLI before probing in SDR-revival. These manual steps require
no flash writes. Check the mode again after reloading the FPGA.

## When to use J62

On a **standalone Classic without an expansion board**, J62 is the SMB
clock connector. It can take an existing **38.4 MHz** reference or supply
a clock to another instrument. Check electrical compatibility first.
A 10 MHz GPSDO belongs on the conditioned J71 path. The J62 command
`set smb_mode output 10000000` supplies 10 MHz **out** only.

To share a 38.4 MHz reference between two standalone Classics:

1. Stop streaming. Open separate CLI sessions by serial. With the SMB
   cable disconnected, run `print smb_mode` on both. Start with both
   disabled. If either reports `Unavailable`, stop and check expansion use.
2. Connect J62 to J62 with an SMB coax cable. Never connect two outputs.
3. On A run `set smb_mode output` and `print smb_mode`. Verify the default
   38.4 MHz output is present **before** selecting input on B.
4. On B run `set smb_mode input` and `print smb_mode`. Keep A running
   while B uses its reference.
5. To disconnect, stop streaming. Run `set smb_mode disabled` on B first,
   then on A, and remove the cable.

A common clock aligns sample rates. For simultaneous start, configure a
common trigger on J71 pin 4 with ground on J71 pin 2. Phase-sensitive work
also requires measuring and compensating the RF phase offset.

## Check the result

Run `sdrbox clock` with the receiver idle. Compare the reported selection
with [the expected clock](clock-reference.md#set-the-expected-clock).
Use `clock: external` with zero `ppm:` for J62 input or an active J71 tamer.
Use `clock: internal` for the onboard oscillator alone, including a stored
trim. J62 output alone leaves the source unchanged.

Classic reports the selected modes. Verify the signal and frequency
separately. Hardware qualification is tracked in
[#11](https://github.com/fantuznet/SDR-revival/issues/11).

### Record a receive-only comparison

Use the [Classic qualification kit](../tools/bladerf/README.md) from the source
tree. Its `inspect` command checks the device and selected modes without
streaming. The paired test counts samples on USB, checks FPGA timestamps
and compares the same independent carrier before and after **manual** J71
selection. Keep J62 disconnected. The report records the measured error
separately from the GPSDO indicators and receiver settings. You can run
`demo` without hardware. Keep its simulated report separate from field evidence.

## Why decoders tune beside the signal

A bladeRF Classic adds a constant (a DC offset) at the frequency it is tuned
to. At gain stages 6/30/15 it was about ten times the noise on 2026-12-24. A
decoder that listens right there loses weak and medium signals, so sdrbox
keeps the offset out of the channel:

| Job | What sdrbox does |
| --- | --- |
| Pagers, APRS | tunes 250 kHz beside the channel and cuts it out |
| AIS, ACARS | tunes 250 kHz or more beside the slice with the channels |
| Sensors (rtl_433) | tunes 250 kHz beside a 250 kHz slice, with rtl_433's automatic level |
| DMR networks | removes the constant in software |
| OpenWebRX+ bands | tunes beside the band or its opening frequency; ADS-B samples at 10 MS/s to get its whole channel beside the offset |
| Recordings with `sdr-record` | sets the radio's own correction (`cal dc rx`) for the recording's frequency and gain |

A recording says in its metadata whether the offset was removed, and how much
signal is [missing](monitoring.md#recordings-by-sdr-record). It goes on when
the correction fails, with a warning. The last two rows were tested without a
radio ([#268](https://github.com/fantuznet/SDR-revival/issues/268)).

The sensor path was checked with artificial Nexus sensors and the offset
measured on the radio. Tuned on the sensors, rtl_433 found none, up to a level
of -12 dBFS. Tuned beside them it found all of them, down to -38 dBFS.
In the same kind of test the offset changed nothing for pagers and APRS.
`rate:` on an rtl_433 station sets the width of the slice, up to 2M.

## Nuand references

- [XB-200 connectors and filter selection](https://github.com/Nuand/bladeRF/wiki/Getting-Started%3A-XB200-Transverter-Board#sma-connectors)
- [Custom TX filter requirement](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___b_l_a_d_e_r_f1___x_b.html)
- [Classic schematic, sheet 3](https://www.nuand.com/bladerf.pdf#page=3) and [J71 voltage warning](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___v_c_t_c_x_o___t_a_m_e_r.html)
- [SMB clock restrictions](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___s_m_b___c_l_o_c_k.html) and [CLI implementation](https://github.com/Nuand/bladeRF/blob/master/host/utilities/bladeRF-cli/src/cmd/printset_impl.c)
- [Two-radio synchronization and triggering](https://github.com/Nuand/bladeRF/blob/master/host/examples/bladeRF-cli/sync_trx/README.md#synchronized-trx)
