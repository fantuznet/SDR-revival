# Unattended receiver stations

Start with one station and observe a normal run before enabling automatic
recovery or restricting CPU and memory. Existing installations keep their
current behavior until you add these settings.

| Goal | Setup | What to check in Overview |
| --- | --- | --- |
| Recover a stalled decoder | [Station progress](station-health.md) | Timeout, stall count and the station log |
| Limit a decoder and its children | [Linux station limits](station-limits.md) | Configured limits and any launch error |
| Feed several channels from one radio | [Shared capture](shared-capture.md) | Channel names in Stations and Decoded |
| Offer a fixed receive channel over SSH | [Edge IQ](edge-iq.md) | Manual Start, transfer deadline and Stop |

## First supervised station

For an existing RTL-SDR ADS-B station, add `stall_timeout: 30` to its entry
in `/etc/sdrbox/stations.yaml`. A complete example for the station follows.
Replace `rtl-v3` with your configured device name. Keep just one autostart
station per device.

```yaml
stations:
  aircraft:
    device: rtl-v3
    run: decoder
    decoder: readsb
    freq: 1090M
    bias_tee: false
    autostart: false
    stall_timeout: 30
```

Check the file with `sdrbox check`. Finish any recordings before restarting
the controller with `sudo systemctl restart sdrbox`. On **Overview**, find
**aircraft** in **Stations**, press **Start** and open **Log**. Starting
a different station on that radio replaces its current job.

An empty sky is normal. The ADS-B check watches the periodic JSON writer,
which can keep updating even if an upstream feeder stops. Monitor the
feeder separately. Use the [station progress guide](station-health.md)
for continuous DSP jobs.

## Operator controls

- Set `limits` and `stall_timeout` in the file on the box. Ordinary
  dashboard edits preserve these fields. Rename or delete stations
  carrying either policy in the file. The limits are per station. A new
  station on the same device has its own policy. Restrict dashboard
  editing to operators you trust.
- Enable [systemd delegation](station-limits.md#enable-delegation-on-the-host)
  before adding a limits block. The launcher refuses to run a decoder
  when it cannot apply requested limits. Demo mode exercises the dashboard
  without applying cgroups or monitoring synthetic progress.
- Use **Start** again after an interrupted edge IQ transfer. A schedule,
  recovery attempt or automatic receiver restoration cannot reopen it.
  Stop the transfer before running a gain sweep.
- To undo a change, remove just the new station settings, run
  `sdrbox check` and restart the controller after recordings finish.
