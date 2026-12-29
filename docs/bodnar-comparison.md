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
- Use the absolute path to a trusted executable from a verified
  [Linux release](https://github.com/fantuz/lbgpsdo/releases), or the
  console script installed in a dedicated virtual environment, such as
  `/opt/clock-venv/bin/lbgpsdo`. The Linux archives bundle their HID binding.
  For a Python install, use a fresh environment with `hidapi`. Installing
  both `hid` and `hidapi` can make the import ambiguous.
- Keep this GPL-licensed companion separate from SDR box. Starting with
  lbgpsdo 0.4.7 the raw Python scripts need a sibling module named
  `lbgpsdo_hid`. The comparison intentionally ignores `PYTHONPATH` and
  user site packages and sets `PYTHONSAFEPATH=1`. On Python 3.11 and later
  this also excludes the script directory. Use the installed executable
  if you see an import error. Keep those isolation settings in place.

Test the path without opening USB. Replace the example path with the
absolute path to your installed helper.

```sh
(cd / && env -i PATH=/bin:/usr/bin LC_ALL=C.UTF-8 PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 /opt/lbgpsdo/lbgpsdo --version)
```

## Check Debian permissions

SDR box supplies `60-sdr-box.rules`. Use that rule alone on a shared
host. It sets the HID group to `plugdev`, with mode `0660` for the classic
and Mini and `0640` for LBE-142x. The group and mode are final on udev
247 and newer. A companion rule that recognizes `.SDR_BOX_CLOCK` also
skips that HID event. Older pairs of rules can leave the node owned by
`usb`. Installing the companion executable does not require its udev file.

Inspect the actual node and group membership locally, replacing
`hidrawN` and the service account as appropriate.

```sh
stat -c '%n %G %a' /dev/hidrawN
id
id sdr
```

Check any additional ACLs with `getfacl /dev/hidrawN`. A native status
read may work on an LBE-142x when a companion HID library requires a
read/write handle. Record that comparison as unavailable. Keep the
read-only policy. Schedule rule changes for a maintenance window and
avoid triggering USB events while a reference is in use.

## Run a comparison

Replace the example serial number and executable path with your own.
Omit `--serial` when there is only one clock.

```sh
sdrbox gpsdo status
sdrbox gpsdo compare --lbgpsdo /opt/lbgpsdo/lbgpsdo
sdrbox gpsdo --serial G42610 compare --lbgpsdo /opt/lbgpsdo/lbgpsdo
sdrbox gpsdo --json compare --lbgpsdo /opt/lbgpsdo/lbgpsdo
```

For an LBE-1420, 1421 or 1423 use the matching companion tool instead.

```sh
sdrbox gpsdo --json compare --lbe142x /opt/lbgpsdo/lbe142x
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
explicit command invokes the helper. The redacted `report --json` output
omits identity fields and cannot replace `detail --json` here. Its arguments request read-only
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
| 1 | A read, identity check or helper operation failed, or a report was incomplete or inconsistent. |
| 3 | The readings agree and at least one lock is absent. |
| 4 | One or more fields differ. |

A lock transition or a new signal loss between reads can cause a difference.
The comparison checks both GPS and PLL flags. If a helper includes a
combined `status.locked` flag, it must equal the logical AND of those flags.
A receiver fix cannot override a negative GPS flag. In the
[LBE-1418 case](https://github.com/fantuznet/SDR-revival/issues/207),
agreement on GPS unlocked and PLL locked gives exit 3 even with a valid fix.

The two planners can also disagree about divider limits. Check the values
before considering any configuration change. The comparison never retries,
writes settings or enables satellite streaming.

## Offline checks

From a development checkout with the test dependencies installed, run
`cd sdrbox` and `python -m pytest tests/test_bodnar_compare.py tests/test_bodnar_142x.py`
on Linux. These checks use synthetic HID replies and a stand-in process.
They need no connected radio, clock or companion installation. Physical
qualification remains open for the [classic clock](https://github.com/fantuznet/SDR-revival/issues/191)
and [newer models](https://github.com/fantuznet/SDR-revival/issues/193).
