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

The [example stations file](../sdrbox/examples/stations.yaml) uses
`options: {xb200: auto}`. Keep the J9–J8 path connected for HF or broadcast
FM when automatic selection falls outside the built-in banks. If reception
is weak, check J3–J53 and the selected filter path first.

The board's switches keep their position until the bladeRF loses power.
After reception below 300 MHz the antenna stays on the transverter, and a
program that does not ask for the XB-200 then hears next to nothing at
300 MHz and up. `sdrdsp` detects this and selects the bypass. For
OpenWebRX+ and other programs, keep `xb200=auto` set on every band, or
unplug the bladeRF once.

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

## Nuand references

- [XB-200 connectors and filter selection](https://github.com/Nuand/bladeRF/wiki/Getting-Started%3A-XB200-Transverter-Board#sma-connectors)
- [Classic schematic, sheet 3](https://www.nuand.com/bladerf.pdf#page=3) and [J71 voltage warning](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___v_c_t_c_x_o___t_a_m_e_r.html)
- [SMB clock restrictions](https://www.nuand.com/libbladeRF-doc/v2.6.0/group___f_n___s_m_b___c_l_o_c_k.html) and [CLI implementation](https://github.com/Nuand/bladeRF/blob/master/host/utilities/bladeRF-cli/src/cmd/printset_impl.c)
- [Two-radio synchronization and triggering](https://github.com/Nuand/bladeRF/blob/master/host/examples/bladeRF-cli/sync_trx/README.md#synchronized-trx)
