# Satellite telemetry from a Leo Bodnar clock

The GPS receiver inside a reference clock can report a navigation fix
and individual satellites over the clock's USB connection. SDR box can
decode these u-blox UBX messages without gpsd. By default it only listens
for an existing stream. With `--ask` it asks the receiver once for its fix
and its satellites. SDR box never sends a command that enables a stream.

## Take a sample

On Linux, open **Spectrum & RF → Clock reference**. Choose **Read satellites**
beside a supported clock with a USB serial. The panel displays signal
strengths in dB-Hz. A sample does not require station editing. The same
read is available with a valid stations file at the console.

```sh
sdrbox gpsdo status
sdrbox gpsdo telemetry
sdrbox gpsdo telemetry --ask
sdrbox gpsdo --json telemetry
```

An LBE-1418 does not stream by itself, so a passive sample stays empty.
Use `--ask` there. It passes up to three UBX polls to the receiver. A poll
reads a value and changes no setting of the clock, its outputs or the
receiver. The dashboard button stays passive.

Select one LBE-1418 or Mini with `--serial` before `telemetry` when needed.
Check that it matches the configured serial. The CLI exits 0 if it decoded
a supported navigation message, 3 for no usable sample and 1 on an access
or configuration error. These codes say nothing about the 10 MHz output.

## Interpreting a sample

| Observation | Meaning |
| --- | --- |
| Fix | NAV-PVT reports the solution type. Check `fix_ok` to see if the receiver considers the solution valid. A timing receiver may report a time-only fix. |
| Seen | Number of satellite entries in the latest valid list. It includes satellites the receiver only searches for, at 0 dB-Hz. Zero is a real count. A missing list gives an unknown count. |
| Used | Number of entries marked as used in that navigation solution. With only NAV-PVT available, its own satellite count is used. |
| C/N₀ | Each satellite's carrier-to-noise density in dB-Hz. A stronger signal usually gives a higher value. |

The two message types can arrive at different rates. Their latest samples
may describe different instants. A valid message may report no fix.
Check GPS and PLL lock using [Clock reference](clock-reference.md) and
check each radio's reference input separately. Satellite counts alone
cannot establish either lock or delivery of 10 MHz at a receiver.

## When no satellites appear

- **No clock reports** means the sample window ended without any USB
  input. Check that the selected clock is present and accessible.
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
