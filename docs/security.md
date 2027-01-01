# Security and backups

The box is meant for a home network. These are the defaults and what to
change if it ever faces anything else.

The implementation-level findings, regression evidence and remaining
qualification work from the latest hardening review are tracked in
[Security hardening review](security-review.md). Vulnerability reports follow
the private process in [`SECURITY.md`](../SECURITY.md), not public issues.

## Web ports: local network only

| Port | Service |
| --- | --- |
| 8080 | sdrbox dashboard and API (HTTPS in the packaged service) |
| 8073 | OpenWebRX+ |
| 8078 | Aircraft map, tar1090 ([adsb.md](adsb.md)) |
| 8100 | Ship map, AIS-catcher's web server ([ais-acars.md](ais-acars.md)) |
| 30005 | merged readsb Beast output (the map reads it; feeders may too) |
| 30003, 30004 | merged readsb SBS output and Beast input for other feeders |
| 30200-30399 | each ADS-B receiver's own Beast port, and the Airspy's link to its readsb |
| 55132 | SoapyRemote (separate exact-peer policy; disabled by default) |

Not in this list, and closed by default: the ports of Dire Wolf that an APRS station
opens with [`kiss_port` or `agw_port`](../sdrbox/README.md#aprs-packets-for-other-programs).
Add them to `SDR_FIREWALL_PORTS` when you use them.

ufw alone does not protect OpenWebRX+: Docker publishes container ports
with its own forwarding rules, which skip ufw's chains. The box therefore
ships its own nftables table, `inet sdr_box`, loaded by
`sdr-box-firewall.service` from `scripts/firewall.sh`. It filters in the
prerouting hook before Docker's port forwarding and drops connections to
those web and decoder ports from any address outside `SDR_ALLOWED_NETS`.
SSH and everything else are not touched.

```bash
sudo systemctl status sdr-box-firewall      # 04-workstation.sh enables it
sudo /usr/lib/sdr-box/scripts/firewall.sh show
/usr/lib/sdr-box/scripts/firewall.sh render  # what would be loaded
```

Settings are in `/etc/sdr-box.conf` (`SDR_FIREWALL`, `SDR_ALLOWED_NETS`,
`SDR_FIREWALL_PORTS`); after a change, `sudo systemctl restart
sdr-box-firewall`. The default allows the private ranges (10/8, 172.16/12,
192.168/16), CGNAT and Tailscale (100.64/10), and IPv6 link-local and ULA for
those web and decoder ports. CI proves the behaviour in two network namespaces
(`scripts/ci/firewall-test.sh`). Packages install the unit without enabling
it: `sudo systemctl enable --now sdr-box-firewall`.

## SoapyRemote: exact peers only

SoapyRemote has **no authentication**. It gives its client direct SoapySDR
access, including transmit on a capable HackRF or bladeRF; that path does not
pass through sdrbox's TX enable file or band guard. Treat an allowed client as
an operator with physical radio access. Do not expose port 55132 to a whole
LAN or to the internet.

Port 55132 is therefore not governed by the broad `SDR_ALLOWED_NETS` setting.
It is loopback-only when `SDR_SOAPYREMOTE_NETS` is empty. On each edge node,
set only the main box's fixed management or VPN address, as an exact `/32` or
`/128` (space-separated for more than one peer):

```ini
# On the edge node; this is the main box's WireGuard address.
SDR_SOAPYREMOTE_NETS="10.8.0.1/32"
```

**Upgrading a Raspberry Pi from 0.11 or earlier?** A package-only upgrade
can disable the old unit without replacing it. From the new release checkout,
run the edge installer before enabling radio sharing. It installs both
guarded units and enables sharing only with a valid peer policy.

```bash
sudo ./scripts/01-install.sh --edge --with-debs
./scripts/01-install.sh --check --edge --with-debs
```

On a current edge installation, after setting the peers in
`/etc/sdr-box.conf`, activate the guarded service if it is disabled.

```bash
sudo systemctl enable --now sdr-box-firewall
sudo systemctl enable --now sdr-soapyremote
```

The service refuses to run if the firewall is disabled or the policy is
malformed, and reapplies the current nftables policy before every start. Its
lifecycle is bound to the firewall: stopping or restarting the firewall also
stops or restarts SoapyRemote, and the helper refuses to remove the table
under a running radio server. A manual start with no remote peer configured is
network-restricted to
localhost, but it still lets **every local process** access the radio server
and its TX-capable devices; use that mode only on a trusted single-user
appliance. Fresh installs and images do not enable it. The source-address
filter is a containment boundary, not a replacement for authenticated
encryption: prefer WireGuard or another managed VPN and do not port-forward
55132.

On upgrade, an old `55132` entry in `SDR_FIREWALL_PORTS` is accepted for
configuration compatibility but deliberately grants no access. The edge
installer stops and disables a previously enabled server until
`SDR_SOAPYREMOTE_NETS` contains an exact peer. After changing the peers,
rerun the edge installer to apply the new policy.

## Logins

- Dashboard: the package creates `/etc/sdrbox/token` and a self-signed TLS
  pair before its LAN listener starts. Retrieve the token with `sudo cat
  /etc/sdrbox/token`; verify and pin the certificate as described in
  [Dashboard TLS](dashboard.md#https-and-certificates). TLS prevents a LAN
  observer from replaying the bearer token or 30-day session cookie. The
  self-signed certificate is encryption, not public identity, until it is
  verified. `sdrbox serve` refuses non-loopback token authentication over
  plain HTTP unless `--allow-plaintext-auth` explicitly accepts that risk.
  The TX page (`--allow-tx`, [transmit.md](transmit.md)) stays off without a
  token, and so does dismissing a GPS position that stops transmitting.
  With [accounts](accounts.md) people log in by name, with a role, and only a
  person with the right to transmit can do either. The token then still opens
  everything else, so keep it to those who look after the box. HSTS is deliberately not emitted for a self-signed/private service,
  so a mistaken trust decision does not pin an unusable origin in a browser.
- Another box of yours: a [fleet key](fleet.md#who-trusts-whom), not the
  dashboard token. It opens a report and, if you allow it, start and stop of
  stations, [TDOA recordings](wireguard.md#3-sdrbox-on-the-node) and the
  [message log](fleet.md#one-message-log); nothing
  else. The message log holds everything the box still has of its decodes (`retention_days`, at most),
  so also pager and ACARS texts: whoever can log in on the main box can then read
  them there, and they are in its backups. A key made before that right existed
  does not have it. What comes from another box is treated as data: known fields,
  bounded, shown as text. `/etc/sdrbox/fleet.key` holds this box's,
  `/etc/sdrbox/fleet/` those of the boxes it watches (`root:plugdev`, 0640).
- OpenWebRX+: its own users (`docker exec -it openwebrx openwebrx admin adduser
  <name>`).
- Remote access: a VPN (WireGuard, Tailscale) rather than a port forward.

## Updates

The OpenWebRX+ image is pinned to a release and digest in
`openwebrx/docker-compose.yml` instead of `:latest` (the map in
`adsb/docker-compose.yml` by digest), so an upstream change
never arrives unannounced. Dependabot proposes the update as a pull request
on a Monday, once the new version is a week old; to update by hand, change the tag and run `docker compose pull
&& docker compose up -d`.

For the OS, `unattended-upgrades` installs security updates by itself:

| System | Automatic security updates |
| --- | --- |
| Raspberry Pi images, Raspberry Pi OS | on, in images made after release 0.23.0 ([what they cover](raspberry-pi.md#updates)) |
| Raspberry Pi images, Ubuntu | on |
| Installed from the live stick (`sdrbox-live install`) | on, with sticks made after release 0.23.0 |
| Your own Ubuntu | on, unless you turned it off |
| Your own Debian, and the Debian USB installer image | off: `sudo apt install unattended-upgrades` |

The images take updates only from the distribution's security archive
(`/etc/apt/apt.conf.d/52sdr-box-security-updates`), at about 6 in the morning,
and never restart the box. A service can restart, which interrupts a recording
that uses it. Restart the box yourself when `/var/run/reboot-required` exists.
SDR box, the decoders built from source and the containers are not part of
these updates. New releases of SDR box come with `apt upgrade`, when you run it, from its
[signed apt repository](apt-repository.md#what-the-signature-covers).

## Verify release downloads

New releases produced by the current workflow publish three complementary
records:

- `SHA256SUMS` covers every downloadable asset other than itself;
- `RELEASE-MANIFEST.json` records the exact tag, repository, commit, filenames,
  sizes and SHA-256 digests;
- `sdr-box-X.Y.Z.spdx.json` inventories the tagged source and dependencies in
  SPDX JSON format.

GitHub build-provenance attestations cover the files listed by `SHA256SUMS`
and the checksum file itself. After downloading an asset, verify both its
digest and its origin:

```bash
sha256sum --ignore-missing --check SHA256SUMS
gh attestation verify PATH --repo fantuznet/SDR-revival
```

The checksum command must report the asset you intended to verify; a checksum
file with no matching local file proves nothing. The manifest and SBOM make a
release inspectable, while the attestation proves which repository workflow
produced those bytes. None of them establishes that the software is free of
vulnerabilities. [Security and release integrity](release-integrity.md) says what each check
proves, what is signed on which platform and which checks run; [Releasing](releasing.md) lists every file.

## Backups

`sdrbox backup` writes one archive with everything that is not in a package:
the stations file and the rest of `/etc/sdrbox` (dashboard token and TLS
private key included, so the archive is readable by its owner only),
`/etc/sdr-box.conf`, the TX band
list, OpenWebRX+'s settings and users, your [field test](field-tests.md) results, and
consistent copies of the databases with messages, reception, networks, band occupancy
and radio history. Recordings are left out; they have their own retention.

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
status shows it). These checks detect corruption, not who created an archive:
only restore backups you trust. `restore` refuses damaged, oversized and
internally inconsistent archives before it writes anything, streams their
members with bounded expansion, and writes each file through a temporary name.
Symlinks and other non-regular files in the backed-up folders are skipped and listed.
Run `--verify` on the copy you keep off the box, too.

### Dashboard backups

On a packaged Linux host with dashboard token login, the default
stations and archive paths and `--allow-edit`, an administrator can enable
private backups from the [System page](dashboard.md#system-page).

```bash
sudo systemctl enable --now sdrbox-archive.socket
```

**Back up now** atomically replaces one verified, root-owned snapshot
at `/var/backups/sdrbox/sdrbox-backup-dashboard-latest.tar.gz`. Weekly
rotation leaves that slot alone. **Verify** checks an existing private
archive. **What restore would write** returns a file count. Only archive
metadata, counts and status cross the socket. Keep the token and TLS key
private and use the CLI for full previews, off-host copies and restores.

The socket is off by default. Enabling it trusts processes running as
`sdr` to request these operations. A socket-activated worker checks the
Unix peer identity and accepts a fixed request vocabulary. It cannot
restore or select a different folder. One archive operation can run at
a time. The packaged timer shares its lock. Check
`systemctl cat sdrbox-backup.service` for local overrides.

A worker has ten minutes, 512 MiB of memory and a 1 GiB limit per file.
The dashboard waits at least five minutes between successful snapshots.
The 3 GiB free-space check covers the archive filesystem. A large
database may also need extra temporary space. For larger snapshots
or a failed check, use the CLI above. A failed write preserves the
previous dashboard snapshot. Disable the service with
`sudo systemctl disable --now sdrbox-archive.socket`.

An explicit `--archive-dir` or simulated session uses the existing
account-local backup path. Never make the root archive directory
group-writable to use the dashboard.

Manual backup verification permits up to 16 GiB compressed or in one member,
32 GiB expanded and 50,000 members. Those deliberately generous ceilings
accommodate a long-running station's message database; streaming keeps memory
bounded, while restore remains an explicit trusted-administrator operation.
Unattended boot profiles use the much tighter limits documented in
[Storage and box profiles](storage-and-profiles.md).

`04-workstation.sh` enables the timer. Copy `/var/backups/sdrbox` off the
box now and then: a backup on the same disk does not survive the disk.

## Profiles and data disks

A profile (`sdrbox profile export`) carries no password or password hash;
the dashboard token, other `*token*`/`*.key`/`*.pem`/`*secret*`/`*password*`/`*.psk`
files under `/etc/sdrbox`, the [accounts](accounts.md) and OpenWebRX+'s users file are left out unless you add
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
