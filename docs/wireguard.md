# Remote TDOA nodes over WireGuard

TDOA needs nodes kilometres apart ([why](tdoa.md#one-pc-or-several-sites)),
and a node in a friend's house or a club station is not on your LAN. This
guide joins such nodes to the PC over a WireGuard VPN, keeps their clocks
together, and lets sdrbox run TDOA with them. Built and tested against
simulated recordings; not yet run on real nodes ([#334](https://github.com/fantuznet/SDR-revival/issues/334)).

## Which way a node takes part

| Node | How it records | Network it needs | Set in the nodes file |
| --- | --- | --- | --- |
| A radio on the PC | The PC records it | none | `device = "rtlsdr:serial=..."` |
| A Pi on the same LAN | The PC streams it live through SoapyRemote | ~10 MB/s for the whole run (2.4 MS/s) | `device = "driver=remote,remote=tcp://..."` |
| A node anywhere (LAN or VPN) | The node records itself at an agreed time; the PC downloads the file | the file once: ~5-10 MB per second recorded | `agent = "https://10.8.0.2:8080"` |

The third way is the one for WireGuard. The PC picks a start time a few
seconds ahead, every agent node records its own radio at that moment (and
the PC its own radios), then the PC fetches the agents' files and runs
`sdrdsp tdoa locate --max-offset 0.05`. The clocks only need to agree to
within tens of milliseconds: `locate` lines the recordings up on the
reference transmitter first, and the reference then cancels the remaining
offset to the nanosecond, exactly as with one PC.

```mermaid
sequenceDiagram
    participant PC as PC (sdrbox, hub 10.8.0.1)
    participant A as Pi node A (10.8.0.2)
    participant B as Pi node B (10.8.0.3)
    PC->>A: POST /api/tdoa-node/record (start_at = now + 3 s)
    PC->>B: POST /api/tdoa-node/record (same start_at)
    Note over PC,B: at start_at every node records 1 s on its own disk
    PC->>A: GET .../record/{id} until done, then download
    PC->>B: GET .../record/{id} until done, then download
    PC->>A: DELETE .../record/{id}
    PC->>B: DELETE .../record/{id}
    Note over PC: sdrdsp tdoa locate --max-offset 0.05
```

The same tunnel also carries the [Fleet page](fleet.md#boxes-at-other-sites),
which shows the health and stations of every node on the PC's dashboard. For
that a node hands out a narrow key; TDOA still uses its full login token
([#350](https://github.com/fantuznet/SDR-revival/issues/350)).

## 1. WireGuard: the PC as hub

Install on the PC and on every node (Debian 13, Ubuntu 26.04 and Raspberry
Pi OS all have it):

```sh
sudo apt install wireguard-tools
wg genkey | sudo tee /etc/wireguard/private.key | wg pubkey | sudo tee /etc/wireguard/public.key
sudo chmod 600 /etc/wireguard/private.key
```

On the PC, `/etc/wireguard/wg0.conf` (one `[Peer]` per node):

```ini
[Interface]
Address = 10.8.0.1/24
ListenPort = 51820
PrivateKey = <the PC's private.key>

[Peer]
# pi-north
PublicKey = <pi-north's public.key>
AllowedIPs = 10.8.0.2/32
```

On each node, `/etc/wireguard/wg0.conf`:

```ini
[Interface]
Address = 10.8.0.2/24
PrivateKey = <this node's private.key>
MTU = 1420

[Peer]
PublicKey = <the PC's public.key>
Endpoint = <your public address or DynDNS name>:51820
AllowedIPs = 10.8.0.0/24
PersistentKeepalive = 25
```

Then on every machine:

```sh
sudo systemctl enable --now wg-quick@wg0
sudo wg show                 # a recent "latest handshake" means it works
ping 10.8.0.1                # from a node
```

Notes:

- **Router:** forward UDP 51820 to the PC. Behind carrier-grade NAT (many
  mobile and some fibre lines) nothing can reach the PC: put the hub on a
  small VPS instead and let the PC be a peer like the nodes.
- **AllowedIPs = 10.8.0.0/24** on the nodes sends only VPN traffic through
  the tunnel; the node's own internet stays local. Do not use `0.0.0.0/0`.
- **PersistentKeepalive = 25** keeps the node reachable behind its home
  router's NAT.
- **MTU:** 1420 suits Ethernet and most fibre. Over PPPoE, LTE or a tunnel
  in a tunnel, lower it (1380, then 1280) if large downloads stall while
  ping works.
- **Firewall:** the sdrbox firewall (`scripts/firewall.sh`) lets the networks
  in `SDR_ALLOWED_NETS` reach the dashboard; its default already includes
  `10.0.0.0/8`. SoapyRemote is deliberately narrower: on each node put the
  hub/main box's exact VPN address in `SDR_SOAPYREMOTE_NETS` (for example
  `10.8.0.1/32`), never the whole `/24`. The WireGuard port itself is not
  touched by this table.
- Pick a subnet that neither your LAN nor the node's LAN uses.

## 2. Clocks: chrony everywhere

Each node starts recording when its own clock says so, so the clocks must
agree to within about 10 ms (the default `max_offset` of 50 ms leaves a
margin). chrony does that easily over the internet.

```sh
sudo apt install chrony
```

Let the nodes follow the PC over the tunnel, so they all share one
timescale even when the internet is slow. On the PC, add to
`/etc/chrony/chrony.conf`:

```text
allow 10.8.0.0/24
```

On each node, add:

```text
server 10.8.0.1 iburst prefer
```

Restart chrony (`sudo systemctl restart chrony`) and check after a few
minutes:

```sh
chronyc tracking     # "System time" should be well under 0.005 seconds
chronyc sources -v
```

For microseconds instead of milliseconds, give a node a GPS receiver with
a PPS output (gpsd plus a `refclock PPS` line in chrony). sdrbox does not
need that for TDOA, since the reference transmitter takes out the rest,
but it makes `sdrbox tdoa nodes` show offsets near zero, and the
[10 MHz reference](bringup.md#clock-reference) keeps the radio itself from
drifting during the recording.

## 3. sdrbox on the node

Install sdrbox on the node (the [Raspberry Pi image](raspberry-pi.md) has
it), then tell it which radio records, in `/etc/sdrbox/stations.yaml`:

```yaml
devices:
  rtl-tdoa: {match: {driver: rtlsdr, serial: "00000002"}}

tdoa_node:
  device: rtl-tdoa        # a name from devices:
  name: pi-north          # this node's name in the PC's nodes file
  max_seconds: 10         # longest recording the PC may ask for
  format: ci16            # ci8 halves the download; fine for RTL sticks
```

Create a token so that only the PC can ask for recordings, and restart:

```sh
sudo sdrbox token          # prints the token
sudo sdrbox check
sudo systemctl restart sdrbox
```

The node then answers on its configured HTTPS listener (port 8080 by default) under
`/api/tdoa-node`; see `sdrbox.tdoa_node` for the full API. It only ever
records: nothing is transmitted, the radio is leased like a station
takes it (a busy radio answers "busy" instead of being shared), and the
files are deleted once the PC has fetched them (or after an hour).

The example below addresses this node by its stable WireGuard IP. Add that
address to the managed certificate before copying it to the PC:

```sh
# on pi-north
sudo sdrbox certificate --ip-san 10.8.0.2
sudo systemctl restart sdrbox
openssl x509 -in /etc/sdrbox/tls/server.crt -noout -fingerprint -sha256
```

Issuing the certificate changes its fingerprint. Verify the new fingerprint
over a trusted local/SSH session, then securely copy
`/etc/sdrbox/tls/server.crt` to
`/etc/sdrbox/certs/pi-north.crt` on the PC. Future packaged
`certificate --if-missing` runs preserve this configured SAN. Repeat the
explicit `--ip-san` command and re-copy the certificate if the VPN address
changes. A stable DNS name is also supported with `--dns-san`; use that name
in `agent` and resolve it to the VPN address through private DNS or
`/etc/hosts`.

## 4. The PC

Store each node's token in a file readable by the sdrbox user:

```sh
sudo install -d -m 750 -g plugdev /etc/sdrbox/tokens
echo '<token printed on pi-north>' | sudo tee /etc/sdrbox/tokens/pi-north
sudo chmod 640 /etc/sdrbox/tokens/pi-north && sudo chgrp plugdev /etc/sdrbox/tokens/pi-north
```

In the nodes file (`/etc/sdrbox/tdoa-nodes.toml`):

```toml
[nodes.pi-north]
lat = 47.0300
lon = 8.0100
alt = 460
agent = "https://10.8.0.2:8080"
token_file = "/etc/sdrbox/tokens/pi-north"
ca_cert = "/etc/sdrbox/certs/pi-north.crt" # copied self-signed leaf cert, or its CA
```

HTTPS uses normal hostname/IP and certificate verification: a raw IP in
`agent` must be present in the certificate's IP SAN. `ca_cert` names the copied
self-signed leaf certificate, or the CA certificate that issued it; it is used
for status, control and recording downloads. Plain HTTP remains available only
when the node listener was explicitly configured without TLS (for example
inside an already protected test network).

and, if needed, in the `tdoa:` section of the stations file:

```yaml
tdoa:
  nodes: /etc/sdrbox/tdoa-nodes.toml
  freq: 227.0M
  seconds: 1
  every: 60
  lead: 3            # start this many seconds after asking (round trips, setup)
  max_offset: 0.05   # how far apart the nodes' clocks may be
  format: ci16       # what the agents send back
```

Check the nodes, then locate:

```sh
sdrbox tdoa nodes
# pc          local        ok
# pi-north    agent        ok    round trip 38 ms  clock -1.2 ms
# pi-east     agent        FAIL  round trip 41 ms  clock +74.0 ms  clock +74 ms from this PC
sdrbox tdoa run
```

The **TDOA** panel on the dashboard's **Tracking** page (`/track`) has the same check behind **Check nodes**.
A node with a clock off by more than half of `max_offset`, a busy radio,
or chrony not synchronised shows as FAIL with the reason.

## How much data

Each agent sends back one file per run:

| Rate | ci8 | ci16 | cf32 |
| --- | --- | --- | --- |
| 2.4 MS/s | 4.8 MB/s | 9.6 MB/s | 19.2 MB/s |
| 1 MS/s | 2 MB/s | 4 MB/s | 8 MB/s |

per second recorded. A 1 s ci16 recording at 2.4 MS/s is 9.6 MB: about
8 s over a 10 Mbit/s uplink, so keep `every` comfortably above the slowest
node's download time. RTL-SDR sticks deliver 8-bit samples, so ci8 loses
nothing for them; use ci16 for the Airspy, HackRF and bladeRF.

## Things that break remote TDOA

- **Different references.** Every node must hear the same reference
  transmitter in the same recording. A node 30 km away may sit in another
  part of a DAB+ single-frequency network, where several sites send the
  same signal and the correlation has several peaks. Pick an ensemble with
  one site much closer to all nodes than the others, and check each node's
  `reference_spread` in the `locate` output.
- **Clocks.** "recordings do not overlap" from `locate` means a node
  started too far from the others: check `sdrbox tdoa nodes` and
  `chronyc tracking` on that node, or raise `max_offset` (it costs time
  only: the coarse search runs over the whole recording).
- **The start was late.** Each agent reports how late its recording
  started (`late_s` in its record status, `sdrbox:start_late_s` in the
  SigMF file). A few milliseconds are normal; a slow SD card or a busy
  CPU on a Pi 3 makes it worse.
- **Upload.** A run fails with "recording not ready in time" when a node
  needs longer than `lead` + `seconds` + 60 s; lower the rate, use ci8, or
  shorten `seconds`.
