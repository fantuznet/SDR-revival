# Security and backups

The box is meant for a home network. These are the defaults and what to
change if it ever faces anything else.

## Web ports: local network only

| Port | Service |
| --- | --- |
| 8080 | sdrbox dashboard and API |
| 8073 | OpenWebRX+ |
| 8078 | Aircraft map, tar1090 ([adsb.md](adsb.md)) |
| 8100 | Ship map, AIS-catcher's web server ([ais-acars.md](ais-acars.md)) |
| 30005 | merged readsb Beast output (the map reads it; feeders may too) |
| 30003, 30004 | merged readsb SBS output and Beast input for other feeders |
| 30200-30399 | each ADS-B receiver's own Beast port, and the Airspy's link to its readsb |
| 55132 | SoapyRemote (only if you run it) |

ufw alone does not protect OpenWebRX+: Docker publishes container ports
with its own forwarding rules, which skip ufw's chains. The box therefore
ships its own nftables table, `inet sdr_box`, loaded by
`sdr-box-firewall.service` from `scripts/firewall.sh`. It filters in the
prerouting hook before Docker's port forwarding and drops connections to
those ports from any address outside `SDR_ALLOWED_NETS`. SSH and everything
else are not touched.

```bash
sudo systemctl status sdr-box-firewall      # 04-workstation.sh enables it
sudo /usr/lib/sdr-box/scripts/firewall.sh show
/usr/lib/sdr-box/scripts/firewall.sh render  # what would be loaded
```

Settings are in `/etc/sdr-box.conf` (`SDR_FIREWALL`, `SDR_ALLOWED_NETS`,
`SDR_FIREWALL_PORTS`); after a change, `sudo systemctl restart
sdr-box-firewall`. The default allows the private ranges (10/8, 172.16/12,
192.168/16), CGNAT and Tailscale (100.64/10), and IPv6 link-local and ULA. CI
proves the behaviour in two network namespaces
(`scripts/ci/firewall-test.sh`). Packages install the unit without enabling
it: `sudo systemctl enable --now sdr-box-firewall`.

## Logins

- Dashboard: `sudo sdrbox token` creates `/etc/sdrbox/token`; from then on
  the dashboard asks for it and scripts send it as a bearer token
  ([dashboard.md](dashboard.md)). Without a token anyone on the LAN can stop
  and start stations, so create one, and always with `--allow-edit`. The TX
  page (`--allow-tx`, [transmit.md](transmit.md)) stays off without a token.
- OpenWebRX+: its own users (`docker exec -it openwebrx openwebrx admin adduser
  <name>`).
- Remote access: a VPN (WireGuard, Tailscale) rather than a port forward.

## Updates

The OpenWebRX+ image is pinned to a release and digest in
`openwebrx/docker-compose.yml` instead of `:latest` (the map in
`adsb/docker-compose.yml` by digest), so an upstream change
never arrives unannounced. Dependabot proposes the update as a pull request
every Monday; to update by hand, change the tag and run `docker compose pull
&& docker compose up -d`. For the OS, enable `unattended-upgrades` for
security updates.

## Backups

`sdrbox backup` writes one archive with everything that is not in a package:
the stations file and the rest of `/etc/sdrbox` (token included, so the
archive is readable by its owner only), `/etc/sdr-box.conf`, the TX band
list, OpenWebRX+'s settings and users, and a consistent copy of the message
database. Recordings are left out; they have their own retention.

```bash
sudo sdrbox backup                                  # into the current folder
sudo systemctl enable --now sdrbox-backup.timer     # Sundays 03:30, /var/backups/sdrbox, newest 8
sudo sdrbox restore FILE --verify                   # is it whole? (checksums, database check)
sudo sdrbox restore FILE --dry-run                  # what would go where
sudo sdrbox restore FILE                            # replaced files are kept as *.before-restore-*
```

Each archive records a SHA-256 for every file and the result of SQLite's
integrity check on the database copy; `sdrbox backup` reads the archive back
before it reports success (and exits 1 if anything is wrong, so the timer's
status shows it). `restore` refuses a damaged or edited archive before it
writes anything, and writes each file through a temporary name. Symlinks
and other non-regular files in the backed-up folders are skipped and listed.
Run `--verify` on the copy you keep off the box, too.

`04-workstation.sh` enables the timer. Copy `/var/backups/sdrbox` off the
box now and then: a backup on the same disk does not survive the disk.

## Profiles and data disks

A profile (`sdrbox profile export`) carries no password or password hash;
the dashboard token, other `*token*`/`*.key`/`*secret*` files under
`/etc/sdrbox` and OpenWebRX+'s users file are left out unless you add
`--with-secrets`. It does carry SSH public keys, which grant logins: only
apply profiles you made. A profile is applied as root and can change
stations (which start programs), so an installed box applies profiles from
removable disks only when `SDRBOX_PROFILE_FROM_DISK=1` is set in
`/etc/default/sdrbox`. Live sessions require explicit opt-in to import a
data disk profile. They can use a unique SDRBOXCFG partition on their own
boot stick. When a RAM copy leaves no identifiable boot device, the system
skips automatic credential and profile imports from SDRBOXCFG. A fresh
Raspberry Pi card uses its boot partition. See
[storage-and-profiles.md](storage-and-profiles.md).
