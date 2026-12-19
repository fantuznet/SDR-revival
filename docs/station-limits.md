# Resource limits for unattended stations

One decoder or recording can compete with every other receiver. On Debian
13 or Ubuntu 26.04, the packaged controller can put each selected station
and its pipeline in a separate Linux cgroup. Limits are **off by default**.
First [measure normal usage](monitoring.md), including peak CPU during
startup. Tight quotas can cause missed samples and failed captures.

## Enable delegation on the host

Use a unified cgroup v2 host with systemd 254 or later. The example assumes
the packaged `sdrbox.service` in `system.slice`. Finish recordings before
restarting the service. Run `sudo systemctl edit sdrbox.service` and add
the following drop-in.

```ini
[Service]
Delegate=cpu memory pids io
DelegateSubgroup=controller
ReadWritePaths=/sys/fs/cgroup/system.slice/sdrbox.service
TasksMax=1024
```

Leave `ProtectControlGroups=yes` in the packaged unit. The writable
exception covers only this service's hierarchy. The controller runs as
`sdr` in the `controller` subgroup. It sets limits in sibling groups for
the decoders. `TasksMax` caps total processes and threads across the service,
including the controller and stations without their own limits. Size that
example for the host. Delegation relies on trusted decoder software running
under the same user. It cannot isolate malicious programs from one another.

```sh
sudo systemctl restart sdrbox
systemctl show sdrbox -p ControlGroup -p Delegate -p TasksMax
cat /sys/fs/cgroup/system.slice/sdrbox.service/cgroup.controllers
```

## Configure a station

Add `limits` to a `decoder`, `recorder` or `sdrdsp` station in
`/etc/sdrbox/stations.yaml`. The example uses a configured `rtl-v3` radio.

```yaml
stations:
  weather:
    device: rtl-v3
    run: decoder
    decoder: rtl_433
    freq: 433.92M
    limits:
      memory_mb: 512
      cpu_percent: 150
      tasks_max: 128
```

Use at least one key, with integer values. Restart the service after
saving. Existing stations without `limits` keep their usual launch path.

| Key | Range | Effect on this station and its children |
| --- | --- | --- |
| `memory_mb` | 16–262144 | Memory ceiling in MiB. The kernel can kill the whole pipeline under pressure. Swap policy remains unchanged. |
| `cpu_percent` | 1–6400 | CPU time per 100 ms period. 100 means one logical CPU, 150 allows one and a half. |
| `tasks_max` | 1–4096 | Processes and threads, including the launcher. Defaults to 512 for any station with a limits block. |
| `io_weight` | 1–10000 | Relative block I/O weight. Requires `io.weight` and a scheduler that honors it. It does not cap bytes per second. |

The other ceilings apply only when requested. The settings cover the
supervised child process tree, excluding discovery, radio preparation,
separate OpenWebRX+ containers and manually launched programs. Simulation
validates settings and skips host cgroup changes.

## Verify and recover

```sh
systemd-cgls --unit=sdrbox.service
cat /sys/fs/cgroup/system.slice/sdrbox.service/station-*/cpu.max
cat /sys/fs/cgroup/system.slice/sdrbox.service/station-*/memory.events
```

Use the station PID in the dashboard to find its group. For a station
named `weather`, run `journalctl -u sdrbox.service SDRBOX_STATION=weather`
to see group preparation, exit codes and cleanup. These best-effort
messages include the first 64 characters of the station name (URL
encoded). Choose a non-sensitive name. The controller keeps decoder
output and command arguments out of these messages.

A fresh leaf is
reserved before every limited launch. At most 32 such leaves can exist
per service. The receiver only starts after the launcher joins the
configured group. If the service has no delegation, the kernel lacks a
requested controller or all slots are busy, the station fails with a log
message. An explicitly requested budget never falls back to unlimited
reception. The launcher reserves exit code 125 for setup failures.

On exit the supervisor kills surviving processes in the group and retires
the leaf before a restart. A busy leaf stays unavailable. While the kernel
reports a remaining helper in that group, the job stays in `stopping` and
holds its radio. Stop still returns on its usual deadline. Systemd's
service-wide cleanup covers a controller crash. The supervisor reports
limit setup failures, unsuccessful cleanup, out-of-memory kills and denied
task creation in station status. It does not repeatedly restart or request
a USB power cycle for these failures. Check the station log, raise the
specific limit or restore the missing controller, then start the station
again. To go back to the default, remove the `limits` blocks and only
the delegation settings added above, then restart the service.
