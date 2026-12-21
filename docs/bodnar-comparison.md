# Compare Leo Bodnar clock readings on Linux

Use this optional diagnostic when checking a Precision GPS Reference
Clock (LBE-1418), Mini or [LBE-142x](bodnar-142x.md). The built-in reader and a separate program
interpret two consecutive USB reports. Agreement checks how both readers
decode the reports. Actual output frequency, waveform, level and cabling
still need independent verification.

## Prerequisites

- Run [the native status check](clock-reference.md#leo-bodnar-gps-reference-clock)
  as your usual account. The selected clock must expose a serial number
  and a Linux `/dev/hidrawN` device. Use a valid stations file. If it
  names a GPSDO serial, select the same device in both commands.
- Supply a trusted, executable copy of [fantuz/lbgpsdo](https://github.com/fantuz/lbgpsdo)
  with the `detail --json` interface from [its first pull request](https://github.com/fantuz/lbgpsdo/pull/1).
  Keep this GPL-licensed utility separate from SDR box. Use the helper's
  installation instructions for the Python `hid` package and HIDAPI.
  Its interpreter must be able to import `hid` without a user site,
  virtual environment activation or `PYTHONPATH`. A wrapper with an
  absolute interpreter path can select a dedicated virtual environment.

## Run a comparison

Replace the example serial number and executable path with your own.
Omit `--serial` when there is only one clock.

```sh
sdrbox gpsdo status
sdrbox gpsdo compare --lbgpsdo /opt/lbgpsdo/lbgpsdo.py
sdrbox gpsdo --serial G42610 compare --lbgpsdo /opt/lbgpsdo/lbgpsdo.py
sdrbox gpsdo --json compare --lbgpsdo /opt/lbgpsdo/lbgpsdo.py
```

For an LBE-1420, 1421 or 1423 use the matching companion tool instead.

```sh
sdrbox gpsdo --json compare --lbe142x /opt/lbgpsdo/lbe142x.py
```

Each reader requests the numbered status report once. JSON includes
`native`, `lbe142x` and `differences`. Check GPS, PLL and antenna flags
on every model. The 1420 and 1421 also report loop mode, frequency and
power selection. The 1420 does not provide an enable flag. The 1421
reports output enables and OUT1 pulse mode. In pulse mode the comparison
uses 1 PPS regardless of the stored square-wave frequency. The 1423
comparison deliberately covers only the three verified flag definitions.

The CLI closes the native handle before running the helper once with
`detail --json`, the selected serial and the device path. Only this
explicit command invokes the helper. Its arguments request read-only
operations. Choose the executable carefully because it runs with the
caller's permissions. The helper receives a minimal environment, no
terminal input, four seconds of runtime, up to 16 KiB on standard output
and 4 KiB on standard error. A missing or ambiguous result, a different
USB identity or incomplete data prevents a successful comparison.

## Read the result

On a classic clock or Mini, the columns show satellite lock, PLL lock, signal-loss count, shared
drive in mA, frequency-plan validity and each physical output's enable
flag and configured frequency. Frequencies in `hz1` and `hz2` are exact
integer or fractional strings. The Mini has only `hz1`. JSON includes
`native`, `lbgpsdo` and a list of field names in `differences`.

| Exit | Meaning |
| --- | --- |
| 0 | The readings agree and both locks are present. |
| 1 | A read, identity check or helper operation failed. |
| 3 | The readings agree and at least one lock is absent. |
| 4 | One or more fields differ. |

A lock transition or a new signal loss between reads can cause a difference.
The two planners can also disagree about divider limits. Check the values
before considering any configuration change. The comparison never retries,
writes settings or enables satellite streaming.

Tests use a simulated HID clock and a stand-in process. Physical
qualification remains open for the [classic clock](https://github.com/fantuznet/SDR-revival/issues/191)
and [newer models](https://github.com/fantuznet/SDR-revival/issues/193).
