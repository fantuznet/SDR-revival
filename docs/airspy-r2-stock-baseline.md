# Airspy R2 stock baseline on Debian

Use this kit to check what the host already knows, review saved receiver reports and rehearse the two
standard R2 rates. **Keep physical writes on hold.** The first three steps work without opening a radio.
Leave firmware, services, GPSDO, bias power and cabling alone. In particular, do not reconnect a suspect
10 MHz input or unplug a running reference. Stop after step 3.

## 1. Check the host and existing kernel records

Use Bash on the Debian host. The commands below read package information, service state and kernel records.
An inactive service or missing optional package is useful information. No changes are needed here.

```bash
uname -srmo
dpkg-query -W sdr-box sdrbox sdrdsp
dpkg-query -W airspy libairspy0 python3-soapysdr 'soapysdr*-module-airspy'
systemctl is-active sdrbox
```

Read cached USB identifiers, negotiated speed and driver binding without requesting serial numbers.

```bash
found=0
for d in /sys/bus/usb/devices/*; do
  [ -r "$d/idVendor" ] && [ -r "$d/idProduct" ] || continue
  [ "$(cat "$d/idVendor")/$(cat "$d/idProduct")" = '1d50/60a1' ] || continue
  found=1
  printf '%s  1d50:60a1  %s Mbit/s\n' "${d##*/}" "$(cat "$d/speed")"
  if [ -L "$d:1.0/driver" ]; then
    printf 'Interface driver  %s\n' "$(basename "$(readlink "$d:1.0/driver")")"
  fi
done
[ "$found" = 1 ] || echo 'No Airspy One family device in the kernel cache'
```

Expect a port such as `1-4` and **480 Mbit/s** for USB high speed. Payload throughput is lower.
The ID identifies the [Airspy One family](airspy-families.md). Verify the model and board revision
separately. A kernel driver named `airspy` can occupy the interface. Leave it loaded during this check.

```bash
sudo journalctl -k -b 0 --no-pager -o short-monotonic |
  grep -Ei '1d50|60a1|airspy|usb [0-9]+-[0-9.]+|xhci' |
  grep -vi serial | tail -80
```

Use `-b -1` for the previous boot if available. Match the physical port and time of attachment.
Normal high-speed enumeration should leave the device attached. Record resets, disconnects, descriptor
errors and error -71. A failure during enumeration precedes any streaming test and cannot by itself
identify a clock, cable or power fault. Review logs privately and remove identifiers before sharing.

Skip `airspy_info`, `sdrbox firmware status --offline` and `sdrbox clock --cached` during this phase.
Opening a device can reconfigure USB, offline firmware checks can still probe radios and cached clock
reports can still contact other hardware.

## 2. Review saved reports offline

Look for timestamped JSON from `sdrbox bench`. Include any private directory chosen with `--report-dir`.
No matches can also mean that the files are inaccessible to this account.

```bash
find /var/lib/sdrbox/bench "$HOME/stock" "$HOME/sdr-box/stock" "$HOME"/r2-stock.???????? \
  -maxdepth 1 -type f -name 'bench-*.json' -print 2>/dev/null
```

From the root of this source checkout use Python 3.11 or newer. Replace the example path with one or
more saved reports. The [reviewer](../scripts/compare-receiver-bench.py) uses the checkout's file reader.
It needs neither a running service nor a receiver.

```bash
python3 -I -B scripts/compare-receiver-bench.py --review-r2-stock /path/to/bench-YYYYMMDD-HHMMSS.json
```

Each result is numbered in argument order. The summary omits filenames, host names, radio names and
serials. Keep the originals private. A batch accepts up to 64 regular files, each at most 1 MiB and
64 receiver entries including skipped devices. Files are assessed independently. Repeating a file does
not establish a second trial.

| Exit | Meaning |
| ---: | --- |
| 0 | Every report is within the delivery targets below. Verify the actual equipment separately. |
| 1 | At least one report needs review or contains simulated data. Keep short or failed runs as diagnostic evidence. |
| 2 | Invalid arguments or an unreadable or malformed report. A bad file does not stop review of subsequent files. |

A single eligible report needs one Airspy tuned to **100 MHz**, a usable serial selector, a host and
timestamp, successful checks, gain stages and non-silent level evidence. The reviewer excludes parallel runs, skipped devices,
carrier tests and simulations. A passing report cannot authenticate the model, firmware, gain or clock.
Use the [paired comparison](receiver-performance.md#how-to-measure-a-gain) only for comparable saved trials.

## 3. Rehearse both rates with simulated samples

Use the Debian packages outside the checkout and any virtual environment. Keep the literal `simulate`
argument. The model generates a short window and calculates totals, so it can finish quickly.

```bash
for rate in 2.5M 10M; do
  /usr/bin/sdrdsp bench simulate 100M --rate "$rate" --seconds 60
done
```

Expect `driver` to be `simulate`, `ppm` to be null and zero errors, timeouts and overflows.
The simulation returns exactly the nominal counts below. Its output is a measurement object.
The reviewer in step 2 reads the full report saved by `sdrbox bench`.

| Requested I/Q | Nominal complex pairs in 60 s | Delivery window (±0.5%) | Raw / packed USB payload |
| --- | ---: | ---: | ---: |
| 2.5 MS/s | 150,000,000 | 2.4875–2.5125 MS/s | 10 / 7.5 MB/s |
| 10 MS/s | 600,000,000 | 9.95–10.05 MS/s | 40 / 30 MB/s |

For saved measurements, use the actual elapsed time. A real capture can finish on a block boundary.
The configured rate must be within 1 sample/s of the request. Require at least 60 seconds, consistent
sample counts and zero reported errors, overflows, timeouts and loss. Current `sdrdsp` omits `lost_s`
when it detects no loss. Payload rates are theoretical decimal values excluding USB overhead.
The bench does not verify packing. Record it as unknown unless independently confirmed.

An [earlier 10-second run](https://github.com/fantuznet/SDR-revival/issues/10#issuecomment-7889798560)
at 2.5 MS/s with an external reference and the [additional rate trials](airspy-families.md#rates-that-the-r2-does-not-list)
at 6 and 4.096 MS/s are separate observations. Neither substitutes for these two 60-second runs.

## Future stock reception on hold

**Stop here.** Live reception writes volatile settings. It requires separate approval for discovery of
local devices, tuning, gain, sample rate and application of device settings including bias power.
No firmware upload, flash, RAM loading, calibration or GPSDO change belongs in this procedure.

<details>
<summary>Plan for a later approved receiver session</summary>

1. Verify a free, uniquely identified R2, known stock firmware, direct RF path without a converter,
   safe bias off and a confirmed internal-clock startup. Stop on any uncertainty or conflicting owner.
2. Check the device in `/etc/sdrbox/stations.yaml`. The example `airspy` entry matches by driver and
   assumes an external clock. That declaration cannot switch the clock. Verify the actual serial privately
   and check device options even if a station has its own bias setting.
3. Check for gain overrides such as `SDRDSP_GAIN_ELEMENTS`. The default Airspy linearity step is 15
   (LNA 9, MIX 6, VGA 11). Reported stages are requests. Record any independent readback separately.
4. Use the packaged tools outside the checkout as a normal user. Run one rate at a time in the same
   shell. The examples are commented to prevent accidental execution.

```bash
# umask 077
# run_dir=$(mktemp -d "$HOME/r2-stock.XXXXXXXX") &&
#   /usr/bin/sdrbox bench airspy --freq 100M --rate 2.5M --seconds 60 --report-dir "${run_dir:?}"
```

Check for `Overall: **PASS**`, a saved timestamped JSON file, clean kernel logs and a passing offline
review before proceeding. A zero bench exit code alone can miss warnings or a failed save. Stop on any
unexpected clock, power or USB event.

```bash
# /usr/bin/sdrbox bench airspy --freq 100M --rate 10M --seconds 60 --report-dir "${run_dir:?}"
```

Apply the same checks to the second report. The tuning centre is 100 MHz. A calibrated carrier is
needed for a frequency error measurement. Keep each report, including failures. Repeat successful
runs under comparable load and record the median and worst case for each rate separately.

| Field to retain privately | Value |
| --- | --- |
| Run time, stock version, model and revision | |
| Debian, kernel, driver, USB controller and port | |
| Startup clock, gain stages, AGC, bias, RF path and temperature | |
| Requested and actual rate, samples, elapsed time and CPU load | |
| Errors, timeouts, overflows, lost seconds, kernel events and gaps | |
| Pass, fail or inconclusive, and reason | |

</details>

Good averages and zero driver drops cannot establish ADC continuity. Host arrival times alone cannot
locate missing ADC samples. The [full qualification plan](../firmware/airspy-r2/QUALIFICATION.md)
also requires a matching spare and independent recovery before any candidate trial.
