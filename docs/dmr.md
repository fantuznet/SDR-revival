# DMR signal check

Check one recorded 12.5 kHz channel for repeated Digital Mobile Radio
(DMR) base station synchronization. This preview runs locally, without a
radio or network connection. It reports aggregate sync counts and, when
verified, the colour code. It skips speech, messages, subscriber IDs and
call details. Use recordings you have permission to inspect and keep
private recordings off issue trackers.

## Try it

On **Decoders → DMR signal check**, select **Run self-test**. The
synthetic fixture should show 14 syncs across relative slots A and B
(12 and 2) and colour code 7.

For your own SigMF recording, select **Refresh files** and choose a
recording from the box's data folder. Leave the frequency blank for the
recording centre or enter a channel such as `438.5M`, then select
**Check channel**. **Cancel** stops the current check. The panel lists up
to 300 of the newest metadata files it can find during a bounded walk.
The helper runs one check at a time with a 45-second limit. Disconnecting
the request cancels that check.

The equivalent commands print JSON.

```sh
sdrdsp dmr demo
sdrdsp dmr scan example.sigmf-meta
sdrdsp dmr scan example.sigmf-meta --freq 438.5M
```

The dashboard uses `GET /api/dmr/files`, `POST /api/dmr/demo` and
`POST /api/dmr/scan`. A scan takes a relative path and an optional frequency.

```json
{"path":"recordings/example.sigmf-meta","freq":"438.5M"}
```

## Interpret a result

| Field | Meaning |
| --- | --- |
| `dmr` | At least three base station sync markers line up on a common 30 ms slot grid. False means unconfirmed. |
| `sync_count` | Total verified markers in the examined sample. Some bursts carry no sync. Idle transmissions can carry sync too. |
| `slot_syncs` | Counts in two alternating slots. A starts at the first verified marker. Absolute slot numbers and traffic occupancy remain unknown. |
| `data_syncs`, `voice_syncs` | Counts by sync pattern only. Reversed I/Q polarity swaps these patterns. |
| `colour_code` | A value from 0 through 15 requires at least two exact Golay (20,8) slot types agreeing on the colour code. Missing or conflicting evidence gives null. |
| `source`, `frequency_hz`, `seconds` | Synthetic or recorded input, requested tuning and actual sample duration analysed. |

The existing `trunk-id` experiment uses waveform features. Continuous
4FSK at 4,800 symbols/s can resemble P25. This check additionally looks
for the two ETSI TS 102 361-1 downlink sync patterns after frequency
translation, FM detection and root raised cosine filtering. It checks
eight timing phases per symbol and fits residual tuning error up to
±1.8 kHz. Mobile, direct-mode and reverse-channel sync are outside its
scope.

## Recording requirements and evidence

- Use one stationary capture at sample zero, with a positive centre
  frequency and a sample rate of 24 kS/s to 20 MS/s. The full channel
  must fit in the recording. Use conventional I/Q order.
- Supply regular `.sigmf-meta` and `.sigmf-data` files without links.
  Metadata is limited to 256 KiB. Supported formats are `cf32_le`,
  `ci16_le`, `ci8` and `cu8`.
- The check reads the first two seconds or 16 million complex samples,
  whichever is shorter, in blocks of up to 262,144 samples. Minimum input
  is 70 ms. Prefer one to two seconds because sync can be sparse.
- [Evidence level](support-levels.md) is simulated. Tests include
  synthetic positive and negative controls, retuning and clock drift.
  An authorised real downlink recording with an independently confirmed
  colour code remains the next validation step.
