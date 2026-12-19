# Project roadmap

This roadmap orders the work; it is not a release-date promise. The linked
GitHub issues contain the acceptance criteria and their current state is the
source of truth. A feature being implemented, simulated or packaged does not
mean that it has passed physical-radio qualification; those evidence levels
are defined in [Support and qualification levels](support-levels.md).

## Now: qualify the hardened defaults

[PR #127](https://github.com/fantuznet/SDR-revival/pull/127) integrated the
security and reliability changes for 0.12.0. See the
[review and follow-up register](security-review.md) for the checks performed
and [SECURITY.md](../SECURITY.md) for private vulnerability reporting.

- Complete the phone secure-context path
  ([#112](https://github.com/fantuznet/SDR-revival/issues/112)). Packaged HTTPS
  supplies the transport; certificate trust and phone geolocation still need
  an end-to-end operator procedure and browser evidence.
- Bound the remaining local administrative subprocess output
  ([#135](https://github.com/fantuznet/SDR-revival/issues/135)). Web-triggered
  and long-running paths were handled first; 0.14.0 added memory,
  concurrency and wait limits for the controller's local helpers. The issue
  tracks what is left.
- Resolve or make deterministic the Windows headless-flowgraph timeout
  ([#121](https://github.com/fantuznet/SDR-revival/issues/121)) before treating
  the Windows bundle test as a deterministic release gate. Since 0.14.0 the
  smoke test checks playback progress and reports where a run stalls.

## Next: reduce operational disruption

- Enumerate only the intended SoapySDR drivers instead of probing every module
  every five minutes
  ([#117](https://github.com/fantuznet/SDR-revival/issues/117)). Since 0.14.0
  routine discovery probes only the local receiver drivers, drivers named in
  the stations file and configured remote nodes; the issue stays open until
  the audio/SSDP noise and needless device opens are confirmed gone on a real
  box.
- Replace whole-container OpenWebRX+ restarts with the narrowest supported
  device reload
  ([#116](https://github.com/fantuznet/SDR-revival/issues/116)). The acceptance
  test is that changing one station does not disconnect unrelated listeners.
  OpenWebRX+ reads `settings.json` only at start and has no reload API; web-UI
  device edits apply live only through its admin-session forms
  ([details](openwebrx-devices.md#why-a-restart-not-a-live-reload)), so this
  needs an upstream API or a login-driven form client.
- Isolate the Airspy/OpenWebRX+ read timeout with timestamped profile-switch,
  connector, CPU and native-stream evidence
  ([#115](https://github.com/fantuznet/SDR-revival/issues/115)). Do not tune a
  timeout until the layer causing the gap is known.
- Make `sdrdsp multi`, the GPS panel and the radio definition agree on bias-tee
  intent ([#125](https://github.com/fantuznet/SDR-revival/issues/125)), with an
  explicit warning for conflicting settings. Since 0.14.0 GPS inherits an
  explicit radio setting and multi-receiver jobs match power settings by
  receiver identity.

## Then: qualify the reference hardware

The [Hardware bring-up milestone](https://github.com/fantuznet/SDR-revival/milestone/1)
starts with the host and USB topology ([#8](https://github.com/fantuznet/SDR-revival/issues/8)),
then records RTL-SDR ([#9](https://github.com/fantuznet/SDR-revival/issues/9)),
Airspy ([#10](https://github.com/fantuznet/SDR-revival/issues/10)), bladeRF
([#11](https://github.com/fantuznet/SDR-revival/issues/11)) and HackRF
([#12](https://github.com/fantuznet/SDR-revival/issues/12)) separately before
the five-radio 24-hour run ([#13](https://github.com/fantuznet/SDR-revival/issues/13)).
Bias-tee voltage, hand-over and driver behavior have their own physical record
([#124](https://github.com/fantuznet/SDR-revival/issues/124)). Reports use the
template in [Support and qualification levels](support-levels.md) and keep
simulated, packaged and physical evidence distinct.

## Later: receiver and tracking features

- Add comparable signal levels for APRS and pager decodes
  ([#113](https://github.com/fantuznet/SDR-revival/issues/113)). 0.15.0 keeps
  Dire Wolf's audio level with each APRS frame and the level of pages from
  sdrdsp's own pager decoders; live multimon-ng pages still have none.
- Extend tracking with measured-level heatmaps, return alerts and selected
  tracks on the traffic map
  ([#114](https://github.com/fantuznet/SDR-revival/issues/114)).
- Evaluate the longer-horizon receiver, mapping and distributed-collection
  candidates in [Ideas from the community](ideas.md). Each accepted item gets
  its own issue, bounded inputs and a simulation or recording fixture before it
  enters this roadmap.

## How priorities change

Safety, data-loss, privilege-boundary and release-integrity defects pre-empt
feature work. A physical-radio finding can also reorder the roadmap when it
invalidates simulated assumptions. Routine dependency updates continue in
parallel when their own CI is green; they are not bundled into feature work
merely to make the list shorter.
