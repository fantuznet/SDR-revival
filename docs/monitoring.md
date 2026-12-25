# Monitoring: dropped samples, USB errors, metrics, power cycling

`sdrbox serve` watches more than whether a job runs. This page lists what it
measures, where it shows up and how to act on it.

## What is watched

| Signal | Source | Health check | Metric |
| --- | --- | --- | --- |
| Dropped samples | job output lines such as `O`, `overflow`, `lost N samples`, `async read failed` | WARN for each station with new drops | `sdrbox_stream_overflows_total{station}` |
| USB errors | the kernel log (`journalctl -k -f`): resets, disconnects, xHCI errors, over-current. libbladeRF resets a bladeRF each time a program opens it, so those resets do not count | WARN with the last kernel line | `sdrbox_usb_errors_total` |
| Free disk | the data folder (`SDR_DATA`, `/srv/sdr` by default) | WARN below what `sdrbox clean` keeps free (`MIN_FREE_GB`, 20 GB, at most 15 % of a small disk) or below `--min-free-gb` when given, FAIL below a quarter of it | `sdrbox_disk_free_bytes` |
| Job CPU and memory | `/proc`, the job's whole process group | | `sdrbox_job_cpu_seconds_total`, `sdrbox_job_memory_bytes` |
| Temperature | hottest sensor in `/sys/class/thermal` and `hwmon` | | `sdrbox_temperature_celsius` |
| NVIDIA GPU | `nvidia-smi` every 15 s, when NVIDIA's driver is installed ([nvidia.md](nvidia.md)) | WARN from 83 °C, FAIL from 92 °C; WARN when 95% of its memory is used | `sdrbox_gpu_info{model,driver}`, `sdrbox_gpu_temperature_celsius`, `sdrbox_gpu_utilization_ratio`, `sdrbox_gpu_memory_used_bytes`, `sdrbox_gpu_memory_total_bytes`, `sdrbox_gpu_clock_hertz`, `sdrbox_gpu_pstate`, power and fan where the card reports them |
| Antenna | the [3D reception map](reception-3d.md#over-time): level at the same distance and area heard, per day | WARN when the last two days are 3 dB weaker or the area shrank below 60 % | |
| Radios and stations | the manager | present / job state (as before) | `sdrbox_device_present`, `sdrbox_station_up`, `sdrbox_station_restarts_total`, `sdrbox_messages_total` |

The health checks run with the others (every 5 minutes, and `POST
/api/health`), land in the dashboard's health panel and in
`/var/log/sdr-box/health.log`. The service user reads the kernel log through
the `systemd-journal` group (set in `sdrbox.service`). Turn the kernel watch
off with `--kernel-log-cmd ''`, everything with `--no-metrics`. To be told
about problems instead of looking, and for the disk cleanup that runs by
itself, see [maintenance.md](maintenance.md).
`sdrbox gpu status` prints the GPU numbers by hand, and `sdrbox tune` checks
the system limits the box relies on ([system-tuning.md](system-tuning.md)).

## Prometheus and Grafana

`GET /metrics` serves the Prometheus text format. It needs the same login as
the API: give Prometheus the dashboard token as a bearer token.

```yaml
# prometheus.yml
scrape_configs:
  - job_name: sdrbox
    scrape_interval: 30s
    scheme: https                       # the packaged service; plain http for a hand-started one
    tls_config:
      ca_file: /etc/prometheus/sdrbox.crt              # copy of /etc/sdrbox/tls/server.crt
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/sdrbox.token   # copy of /etc/sdrbox/token
    static_configs:
      - targets: ["sdrbox.local:8080"]
```

Useful alerts:

```yaml
- alert: SdrDroppedSamples
  expr: increase(sdrbox_stream_overflows_total[10m]) > 0
- alert: SdrUsbErrors
  expr: increase(sdrbox_usb_errors_total[10m]) > 0
- alert: SdrRadioMissing
  expr: sdrbox_device_present == 0
- alert: SdrDiskLow
  expr: sdrbox_disk_free_bytes < 20e9
- alert: SdrBoxDown                     # a paired box (docs/fleet.md)
  expr: sdrbox_fleet_box_up == 0
  for: 2m
```

## Power cycling a hung radio

RTL sticks in particular can stop answering after hours and come back only
after being unplugged. With a USB hub whose ports can be switched (see
[uhubctl's list](https://github.com/mvp/uhubctl#compatible-usb-hubs)), sdrbox
does the unplugging.

1. `sudo uhubctl` lists hubs, ports and what is plugged where.
2. Add the location to the device in the stations file:

   ```yaml
   devices:
     rtl-v3: {match: {driver: rtlsdr, serial: "00000001"}, power: {hub: "1-1", port: 2}}
   ```

3. Try it: `sdrbox power-cycle rtl-v3 --dry-run`, then without `--dry-run`.
4. Let sdrbox do it: add `--auto-power-cycle` to `SDRBOX_ARGS` in
   `/etc/default/sdrbox`. When a station on that radio gives up (failed), or
   the radio drops off the bus while a station uses it, sdrbox cycles the
   port once, waits for the radio and starts the station again. It waits
   `--power-cooldown` (10 minutes) between cycles and stops after
   `--power-max-per-day` (6), so a dead radio is reported, not cycled
   forever.

The udev rule from this repository lets group plugdev switch port power, so
sdrbox does not need root. Each cycle is shown in the dashboard feed and
under `power` in `/api/status`; `POST /api/devices/<name>/power-cycle` does
one by hand.
