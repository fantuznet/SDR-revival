# Receive a fixed IQ channel over SSH

An operator can offer one short, receive-only slice from a Linux edge
node to a decoder on another machine. The station chooses the receiver,
frequency, duration and output rate. The reader gets signed little-endian
16-bit I followed by 16-bit Q (`ci16_le`, four bytes per complex sample).
No radio controls travel back. The node opens no IP port for IQ and
[SoapyRemote](security.md#soapyremote-exact-peers-only) can stay disabled.

This is opt-in. Use a dedicated reader account, an authenticated SSH
connection and an authorized receive frequency. Treat raw IQ as private.
A normal shell or direct USB access grants much more than this reader.

## Try the transport without hardware

On a little-endian Linux host with `sdrdsp` installed, start a synthetic
quarter-rate tone in one terminal.

```bash
sdrdsp edge-iq serve demo --simulate --reader-uid "$(id -u)" \
  --freq 145M --channel 48k --seconds 1
```

Within 30 seconds, in another terminal under the same account, count the
bytes. The command prints 192000. Diagnostics go to standard error.

```bash
set -o pipefail
sdrdsp edge-iq read demo --owner-uid "$(id -u)" | wc -c
```

## Offer an AIS channel from a managed node

1. Install `sdrbox` and `sdrdsp` on the node. Create a dedicated SSH
   account such as `iqreader` with no SDR device privileges, dashboard
   credentials or administrative group membership. Check `id -u iqreader`
   and `id -u sdr`. In this example the reader UID is `1002` and the
   service UID is `998`. Replace both with your actual values.
2. On the node, add a station to `/etc/sdrbox/stations.yaml`. Match a real
   local receiver by driver and serial. Reuse its existing device entry
   if configured. Set the serial below from `sdrbox devices`.

   ```yaml
   devices:
     vhf:
       match: {driver: rtlsdr, serial: "00000002"}
   stations:
     coast:
       device: vhf
       run: sdrdsp
       command: edge-iq
       autostart: false
       bias_tee: false
       freq: 162M
       channel: 288k
       seconds: 60
       reader_uid: 1002
   ```

3. In the dedicated account's SSH authorized keys, restrict the collector
   key to the following forced command. Substitute the actual service
   UID and collector public key. Keep the file under administrator
   control, disable other login methods for that account and verify the
   node's SSH host key on the collector. Never grant the collector a
   login as the service user. Disable startup scripts that print banners
   on standard output.

   ```text
   restrict,command="/usr/bin/sdrdsp edge-iq read coast --owner-uid 998" ssh-ed25519 PUBLIC_KEY_HERE
   ```

4. Check the configuration with `sdrbox check` and reload the controller
   after finishing other recordings. Start **coast** on the dashboard.
   This takes the normal exclusive station lease. Start the collector
   within 30 seconds, using a preconfigured SSH identity. The following
   command feeds [AIS-catcher](ais-acars.md) directly.

   ```bash
   set -o pipefail
   ssh -nT -o BatchMode=yes -o StrictHostKeyChecking=yes iqreader@pi4 true |
     AIS-catcher -r CS16 . -s 288000
   ```

The forced command ignores the requested remote command (`true` here).
An unrestricted SSH key can run other programs on the node and defeats
the receive-only policy. Disable the collector key and remove or update
the station before reassigning a numeric UID.

## Limits and recovery

- Linux checks both local peer UIDs on an abstract Unix socket. Any
  process running as the approved reader may take the stream. The socket
  has no file and disappears when closed. The SSH reader and station must
  share the same host and network namespace.
- One waiting or active capture per service UID, one reader, no retries
  after a completed transfer. Eight failed UID checks end the offer early.
  Press **Start** again to offer a new capture. **Stop** cancels the station.
  The dashboard can start and stop the configured station. Editing it
  requires access to the stations file on the node. Schedules and rules
  cannot start a transfer. If a survey or the TX guard interrupts it,
  use **Start** again once the radio is available.
  The TX guard pauses edge IQ for its entire session because the output
  channel width does not specify the receiver's input bandwidth. Wait for
  the guard to end before offering another capture.
  A manual `serve` invocation outside the controller has no station lease.
  Use the dashboard for physical receivers.
- Choose 48, 96, 192, 240, 288 or 576 kS/s. Valid durations are 1 to 300
  whole seconds with a 256 MiB ceiling per capture. At 288 kS/s the
  payload is 1.152 MB/s. Each side handles at most 64 KiB per chunk.
  The first data must arrive within 15 seconds. A three-second stall
  fails the transfer. A failed pipeline can leave partial samples.
- Use native tuning and default gain without converter offsets, custom
  hardware settings or antenna power. Confirm the
  [bias tee](bias-tee.md) is off before connecting a load. The Airspy
  uses its lowest advertised supported rate (`sdrdsp iq` with
  `--rate native` on Airspy). RTL-SDR uses 2.4 MS/s,
  HackRF and bladeRF use 2 MS/s; the HackRF itself runs at 4, so that nothing beside its
  band [folds in](troubleshooting.md#the-same-station-twice-on-a-hackrf). The node runs the existing
  `sdrdsp iq` channelizer. Check the station log for rejected settings,
  busy hardware or a stalled reader.
- The synthetic test covers the local transport. A physical radio,
  sustained sample delivery and the SSH deployment still require
  checks on your node.
