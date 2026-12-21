# Satellite telemetry from a Leo Bodnar clock

The GPS receiver inside a reference clock can report a navigation fix
and individual satellites over the clock's USB connection. SDR box can
decode these u-blox UBX messages without gpsd. By default it only listens
for an existing stream. With `--ask` it asks the receiver once for its fix
and its satellites. SDR box never sends a command that enables a stream.

## Take a sample

On Linux, open **Spectrum & RF → Clock reference**. Check the displayed
model and USB serial before selecting a clock.

- **Read satellites** listens for an existing stream. It sends nothing
  to the receiver and works without station editing.
- **Ask receiver once** requests the fix and satellite list on a compatible
  LBE-1418 or Mini. It needs `--allow-edit`, a writable stations file and a
  verified clock identity because polls use the USB command interface.
  Opening or refreshing the page never triggers a poll.

Both controls share a five-second cooldown. A sample includes a local
display time, signal strengths in dB-Hz where available and the latest
clock flags observed during that sample. The panel expires the result
after 15 seconds or when the page is left, including during back navigation.
The regular clock status snapshot refreshes separately.

The CLI accepts the same sample modes with a valid stations file.

```sh
sdrbox gpsdo status
sdrbox gpsdo telemetry
sdrbox gpsdo telemetry --ask
sdrbox gpsdo --json telemetry
```

An LBE-1418 may send only status until asked. In that case choose
**Ask receiver once** or use `--ask`. The command sends up to three UBX
polls. No output, drive, PLL or receiver setting changes. Firmware 1.05
on the LBE-1418 cannot pass receiver replies through its two-byte status
reports. Use `sdrbox gpsdo status` for its lock flags. Neither the CLI
nor the dashboard polls this firmware. On other units, a poll requires
an actual report with space for receiver data.

Select one LBE-1418 or Mini with `--serial` before `telemetry` when needed.
Check that it matches the configured serial. The CLI exits 0 if it decoded
a supported navigation message, 3 for no usable sample and 1 on an access
or configuration error. These codes say nothing about the 10 MHz output.

## Interpreting a sample

| Observation | Meaning |
| --- | --- |
| Clock | The latest usable status report supplies `clock.sat_lock`, `clock.pll_lock` and `clock.loss_count`. They remain unknown if no usable report arrived. |
| Receiver data | `receiver_data` indicates whether a status report had space for receiver data. Unknown means that no usable report arrived. |
| Fix | NAV-PVT reports the solution type. Check `fix_ok` to see if the receiver considers the solution valid. A timing receiver may report a time-only fix. |
| Seen | Number of satellite entries in the latest valid list. It includes satellites the receiver only searches for, at 0 dB-Hz. Zero is a real count. A missing list gives an unknown count. |
| Used | Number of entries marked as used in that navigation solution. With only NAV-PVT available, its own satellite count is used. |
| C/N₀ | Each satellite's carrier-to-noise density in dB-Hz. A stronger signal usually gives a higher value. |

The fix and satellite list can arrive at different rates. Their latest samples
may describe different instants. A valid message may report no fix.
Check GPS and PLL lock using [Clock reference](clock-reference.md) and
check each radio's reference input separately. Satellite counts alone
cannot establish either lock or delivery of 10 MHz at a receiver.
When a valid receiver fix accompanies a negative clock GPS flag, the
dashboard and CLI flag the discrepancy. Health checks continue to use
the clock's lock flags. A telemetry sample never clears a warning.

## When no satellites appear

- **No clock reports** means the sample window ended without any USB
  input. Check that the selected clock is present and accessible.
- **Receiver unavailable** means the reports leave no room for navigation
  messages. The clock may still report GPS and PLL lock.
- **No UBX stream observed** means no report carried the UBX flag during
  this sample. Leave the clock configuration unchanged and try
  `sdrbox gpsdo telemetry --ask`.
- **The receiver did not answer** means no poll brought an answer within
  the sample. Check normal lock status.
- **UBX data present** with no valid navigation message can indicate an
  incomplete sample, a different message type or damaged data. The
  statistics separate checksum errors, malformed input, truncated packets
  and unknown message types.
- **Only one message type** gives a partial sample. An absent fix report
  leaves the solution type unknown. An absent satellite list leaves
  individual signal strengths unknown.

## Protocol and test evidence

The [documented Mini transport](https://github.com/bvernoux/lbe-142x/blob/baa66417338a9b71e1de8087996e28dd6f066d76/src/model_mini.c#L255-L417)
uses bit 7 of the second status byte to mark UBX data. The decoder joins
the bytes following both status bytes across reports, skips keepalives
and checks the UBX length and both checksum bytes. It accepts NAV-PVT
payloads of 92 bytes or, from a u-blox 7, 84 bytes. Satellite lists can be
version 1 NAV-SAT or the older NAV-SVINFO, with at most 64 satellites.

Each sample lasts at most two seconds and 2048 input reports of up to 64
bytes. It finishes early after the fix and a satellite list arrive. Raw reports stay local to one sample. The result omits positions,
timestamps, orbit angles and raw message data.

Synthetic HID reports cover reassembly, corruption, missing messages,
time limits and disconnects. The Mini's documented initialization includes
vendor commands. One physical LBE-1418 (u-blox 7) sent about 250 reports per
second and no UBX data by itself in 12 s. With `--ask` it answered three
times out of three, with a valid 3D fix and nine satellites in use. Its
outputs and drive level read the same before and after. An empty sample does
not establish that the receiver has no fix. The Mini still needs field
verification.
