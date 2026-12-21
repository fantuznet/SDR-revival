# Leo Bodnar LBE-142x status

On Linux, use `sdrbox gpsdo status` for a first check or
`sdrbox gpsdo --json status` for individual flags. These USB reads work
independently of the cable between the clock and a receiver. Keep that
cable disconnected until the receiver input requirements and the clock's
output signal have been verified.

| Product | USB ID | Information available |
| --- | --- | --- |
| LBE-1420 | `1dd2:2443` | GPS, PLL and antenna flags, loop mode, one frequency and its normal or low power setting. Firmware does not reliably report whether this output is enabled. |
| LBE-1421 | `1dd2:2444` | GPS, PLL and antenna flags, loop mode, frequency, enable and power per output, and the OUT1 pulse mode. A pulse output appears as `1 PPS` even if a square-wave frequency is stored. |
| LBE-1423 | `1dd2:226f` | GPS, PLL and antenna flags only. Its dedicated pulse and differential connectors differ from the LBE-1421. Their configuration remains unknown. |

The lock flags describe the clock. A receiver can still be running from
its own crystal. The mode field identifies the configured control loop,
phase-locked (PLL) or frequency-locked (FLL). It is separate from the
PLL status bit. An antenna warning identifies a device flag and calls
for checking the antenna path. USB cannot measure output voltage or prove
a receiver is using the signal. In JSON, `null` means unavailable, including
the signal-loss count and any drive estimates.

For an independent read on Linux, use
`sdrbox gpsdo compare --lbe142x /opt/lbgpsdo/lbe142x.py` with a trusted
executable. See [comparison fields and exit codes](bodnar-comparison.md).

## How the read works

Each device receives one 60-byte HID feature query for report `0x4B`.
A wrong report ID or length fails the read. An implausible frequency
leaves the independent lock flags available with an error. The status
reader sends no settings, opens no serial port and requests no GNSS
stream. The [LBE-1418 and Mini configuration commands](clock-reference.md#leo-bodnar-gps-reference-clock)
are unavailable for this family.

The implementation follows the published
[LBE-1420](https://github.com/bvernoux/lbe-142x/blob/baa66417338a9b71e1de8087996e28dd6f066d76/src/model_1420.c#L30-L50)
and [LBE-1421](https://github.com/bvernoux/lbe-142x/blob/baa66417338a9b71e1de8087996e28dd6f066d76/src/model_1421.c#L37-L54)
report layouts, with the [LBE-1423 field report](https://github.com/bvernoux/lbe-142x/pull/5#issuecomment-4150788834)
for the common flags. SDR box tests use synthetic replies. For physical
qualification, compare a read-only snapshot with the manufacturer's
tool on the same unit and record the model, firmware, kernel and any
discrepancies. Redact serial numbers before sharing diagnostics.
