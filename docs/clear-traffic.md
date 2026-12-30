# Recording clear calls and text messages

Some digital radio networks are not encrypted: amateur repeaters, many company networks,
and emergency networks that fall back to clear operation when something breaks. The box
can record the calls of DMR channels and TETRA carriers, measure how cleanly they came in,
and turn them into sound. It also keeps the text messages that these radios send. This page says what it keeps, what it never keeps, and who may
switch it on.

Two uses are meant: checking the quality of a link, and listening on a network whose
operator agreed, or where an authority asked for it.

> [!WARNING]
> That a call is not encrypted does not make it lawful to listen to. In Switzerland only
> public traffic is free to hear (CB, amateur radio and, as an exception, aeronautical
> radio); listening to company or police radio is an offence, and so is telling others
> about it. Other countries differ: see
> [what may be received](regions.md#what-may-be-received). No switch on this page changes
> the law. It records who decided, and why.

## The exception for skilled, licensed operators

Everybody who runs a box can see which networks are on the air. Saving what is said on them
is closed outside the amateur bands. For skilled operators there is an exception: whoever is
authorized for a network can open its channels and save what it sends in clear, to check a
link, a station that is being set up or the coverage of the network.

| | Everybody | With the exception |
| --- | --- | --- |
| Identify a system: its kind, network, cells or sites, channels, load, and whether calls are marked as encrypted | yes, with the [network watch](network-watch.md), [`trunk-id`](inventions.md#trunk-id) and [`sync-id`](inventions.md#sync-id) | the same |
| Save clear DMR and TETRA calls and text messages | on the amateur bands of the country where the station listens | also on the channels you name, or on every channel if you name none |
| Encrypted calls and messages | counted, never kept, never decrypted | the same |
| TETRAPOL (Polycom, INPT) | [cells, channels and load](tetrapol.md) | the same. The recorder does not know TETRAPOL, so nothing that is said there is saved, in clear or not |
| Radio and talkgroup numbers and positions in DMR and TETRA | not read | the same |

**Who opens it.** For a day at most, *test mode*: from a [private dashboard](#from-the-dashboard)
or a command on the box. For good, *the permanent switch*: only the administrator of the box
(on Windows the owner of the data folder), and only with a command or a file on it. Both ask for the name of the person who answers for it
and for the reason, show them while they are on, and write them into every recording.
[How to do it](#three-ways-to-a-yes).

**What the box cannot check.** It takes your word for the name, the reason, your skill and your
licence. This is an exception in the program, **not in the law**:

- An amateur radio licence covers the amateur bands. Neither it nor a switch on this page makes
  it lawful to listen to company, police or rescue radio.
- You need an authorization of your own for the network: the consent of its operator, or an
  order by the authority. Some countries ask for more: see
  [what may be received](regions.md#what-may-be-received). Have it in writing before you open a channel, and name it in the reason.
- Name the channels it covers instead of opening all of them, and switch it off when you are done.
- What you hear stays with those it is meant for. Passing it on can be an offence of its own.

**What you get.** The speech code of each call as it was received, how clean it was, and the
text of each message, as files in `calls/` of the data folder (`/srv/sdr/calls` on Linux).
They stay for 30 days, for the `keep_days` in the file of the permanent switch, or
for 3 days where only test mode allowed them. [Files](#from-the-dashboard), [when they are deleted](#when-they-are-deleted).

```bash
sdrdsp invent live dmr airspy --freq 451.2M                  # identify: what is on the air (Ctrl+C ends it)
sudo -u sdr sdrdsp calls test start                          # who, why, which channels
sudo -u sdr sdrdsp calls live airspy --freq 451.2125M        # save what is sent in clear
sudo -u sdr sdrdsp calls list                                # what was kept, and why it was allowed
sudo -u sdr sdrdsp calls test stop
```

An [IQ recording](../gnuradio/README.md) is another matter: it holds the whole slice of the band as the antenna
heard it, encrypted parts too, and no switch on this page governs it. The permission is asked for
when `sdrdsp calls read` looks for calls in it. Keep it no longer than you need it.

## What is kept, and what never

| | |
| --- | --- |
| Kept | The speech of a clear DMR or TETRA call as it was received, its frequency, time slot, colour code, time and length, and the share of wrong bits |
| Kept | The text of a clear message, with its frequency, time slot, colour code and time. Which kinds of message: [below](#which-text-messages) |
| Never kept | Anything of an encrypted call. One sign of encryption anywhere in a call throws the whole call away, also what was already read |
| Not kept | Speech that nothing confirmed as clear, for example when the end of a DMR call was lost, or when the message that set up a TETRA call was not heard |
| Not opened | All other data: positions, registrations, telemetry, files, and texts in a form the box does not know. They are counted |
| Not read | Radio numbers, talkgroup numbers and talker names. The program steps over them, so a text has no sender and no receiver |

There is no decryption in the box and no way to give it a key. The
[network monitors](network-watch.md) stay as they are: they never open what a network
carries. Recording is a job of its own.

### How a clear call is told from an encrypted one

Encrypted speech looks like any other speech bits, so the box reads what the network says
about it. Without an answer the call is not kept.

| | Says "clear" | Throws the call or text away |
| --- | --- | --- |
| DMR | The link control at the start, in the middle and at the end of a call | An encryption flag or an encryption header anywhere in it |
| TETRA, on the air | The message that sent the radios to this time slot came in the clear, or the cell offers no encryption at all | An encrypted message to this call |
| TETRA, from radio to radio | The set-up of the call, or the message that lets somebody talk. It is asked again for everybody who talks | The same messages with the flag set, or the blocks with which encrypting radios keep in step, up to four in a second |
| DMR text | The packet that holds it: the checksum of its address part only fits when it is clear. Short data has no such part, there the text itself must be writing in the alphabet that its header names | A second header, with which radios announce encryption, or the flag for a protected message |
| TETRA text | It came in the clear on the air, and its number says that it is plain text | An encrypted message, or a number that stands for text encrypted from radio to radio |

In TETRA the first of these messages comes on the control channel of the cell, which is often
another carrier. Name that one too when you record a carrier that only carries calls. Its calls
are otherwise counted as "not confirmed". Radios that talk without a base station (TETRA direct
mode) are not recorded.

### Which text messages

| | Read | Left closed |
| --- | --- | --- |
| DMR | The text services of Motorola and of Vertex Standard radios, the one of the standard (ETSI TS 102 361-3), short data with the alphabet in its header, and the short messages of a trunked network's control channel. With all three block rates, confirmed or not | Texts of other makers in packets of their own, and any alphabet but 7-bit, ISO 8859, UTF-8 and UTF-16 |
| TETRA | Plain text and text that is shown at once, with and without the header for confirmations (ETSI EN 300 392-2, 29.5.3), in the alphabets of ISO 8859, the DOS code pages and UTF-16. Whole or in pieces | The packed 7-bit alphabet, and long texts that are sent as several messages |

A text must also look like one: at least one letter or digit, no control codes, letters of
at most one script from outside Europe, and no more than 1,024 characters. One that arrives
with an error in it is not kept, because its checksum fails. The same text within 30 seconds
is kept once, for radios repeat a message that nobody confirms.

## Three ways to a yes

1. **Amateur bands**: always open, those of the country where the station listens.
2. **Test mode**: for at most 24 hours, to check that decoding is right while a station is
   being set up. It ends by itself, and what it kept outside the amateur bands is deleted after
   3 days ([when it is deleted](#when-they-are-deleted)).
3. **The permanent switch**: a file that only the administrator of the box can write (on
   Windows the owner of the data folder, [see below](#on-windows)). It is off unless somebody
   makes it.

The permission is checked when recording starts and again for every call. When test mode
ends, or the switch is taken away, nothing more is kept.

On the box, both ask for what they need when you type them without options:

```bash
sudo -u sdr sdrdsp calls test start      # who answers for it, why, which channels
sudo sdrdsp calls switch on              # the same, then "yes"
```

Or give everything at once, as a script has to. Test mode is also in the dashboard panel:

```bash
sudo -u sdr sdrdsp calls test start --hours 2 --who HB9XYZ --reason "our new repeater" --freq 451.2125M
sudo -u sdr sdrdsp calls test stop
sudo sdrdsp calls switch on --who "HB9XYZ, radio officer" --reason "network of our own club" --freq 451.2125M
sudo sdrdsp calls switch off
```

`switch on` shows what the law says, then what it is about to open, and writes the file only
after a "yes" (`--yes` answers in a script). It ends with the full path of the file. When a
dashboard runs on the same computer it also says whether that one reads this file. Without
`--freq` every channel is open. On Linux the file is `/etc/sdrdsp/clear-traffic.toml`. It can
also be written by hand:

```toml
enabled = true
who = "HB9XYZ, radio officer"
reason = "network of our own club, agreed on 2026-12-01"
channels = ["451.2125M", "451.4M"]   # leave it out to open every channel
keep_days = 30                       # 1 to 365
```

A name and a reason are required and are written into every recording. A file with a
mistake in it opens nothing, and `sdrdsp calls allowed` says what is wrong.

### On Windows

There is no `sudo`. Open **SDR box command prompt** in the Start menu, or start `sdr-shell.cmd`
in the folder of the portable copy, and type:

```bat
sdrdsp calls switch on
```

| Copy | The switch is in |
| --- | --- |
| Setup program | `%LOCALAPPDATA%\sdrbox\etc\sdrdsp\clear-traffic.toml` |
| Portable zip | `data\etc\sdrdsp\clear-traffic.toml` beside `sdrdsp.cmd` |

- Each copy has settings of its own. A switch set in one does nothing in the dashboard of
  another, so type the command in the copy whose dashboard you use. It says so when they differ.
- The file lies in your own data folder, so everybody who can write there can set the switch,
  not only an administrator of the computer. Another place can be named in the environment
  variable `SDRDSP_CLEAR_TRAFFIC`.
- To hear calls, build the voice decoders with `sdrdsp calls codecs dmr` and
  `sdrdsp calls codecs tetra` in the same window ([sound](#sound)).

## Recording

```bash
sdrdsp calls allowed                             # what is open here, and why
sdrdsp calls live rtlsdr --freq 438.5125M        # record until stopped (Ctrl+C)
sdrdsp calls live airspy --freq 438.5125M --freq 439.1M
sdrdsp calls live airspy --freq tetra:438.9M --freq tetra:439.4M   # TETRA carriers
sdrdsp calls read rec.sigmf-meta --freq 438.5125M   # from an IQ recording
sdrdsp calls list                                # what is kept, the newest first
sdrdsp calls sound 2026-12-26/190233-438.51250-1    # make the WAV file of one call
sdrdsp calls delete 2026-12-26/190233-438.51250-1
sdrdsp calls demo                                # self-test on made-up channels
```

One receiver stays on a single slice of the band. There are 16 channel units
per job. DMR uses one and TETRA uses two. Each frequency can appear only once,
including equivalent spellings such as `438.5M` and `438500000`.

### Plan a short run

Use only a channel where you have permission to record. Check the plan without
opening a receiver. Remove `--check` to start the run.

```bash
sdrdsp calls live airspy --freq 438.5125M --seconds 60 --no-sound --check
sdrdsp calls live rtlsdr --freq 438.5125M --rate 1.024M --gain 24 --seconds 60 --no-sound
```

The preflight checks permission, channel spacing and known tuning, gain and
rate limits. A value of `rate_provisional: true` means the plan assumes the
slowest Airspy R2 rate. Automatic selection uses the connected device's lowest
advertised native rate when it opens, then recalculates the centre and span.
An R2 normally offers 2.5 and 10 MS/s, a Mini 3 and 6 MS/s. A manual `--rate`
must be available on that device. If the driver cannot report supported rates,
the job stops with a diagnostic. Airspy gain is a step from 0 to 21.

A duration is a positive number of seconds of requested samples, rounded up to
one sample. The last read can be shorter than 400 ms. A busy receiver or a slow
computer can still lose data. Leave out `--seconds` for continuous operation.
A time limit never changes the listening permission or retention period.
`--no-sound` defers WAV creation. A compatible decoder can make it later from
the saved speech code.

On Stop, Ctrl+C or a service stop, the recorder stops accepting new reads. It
allows up to 1.5 seconds to start processing already queued blocks, finishes
the valid filter overlap and rechecks permission before each save. Only speech
confirmed clear can be kept. Gaps end a segment and the next segment uses its
own sample clock. A forced kill, power loss or an interrupted hardware read
can still lose the end of a call.

### Review a long recording

```bash
sdrdsp calls read rec.sigmf-meta --freq 438.5125M --start 600 --seconds 30 --no-sound
```

This reads seconds 600 to 630, or to the end of the file, from a single
fixed-frequency SigMF capture. The default is the first 600 seconds. Use
`next_start_s` as the next `--start` when `cutoff` is true. Each invocation is
independent. To review a call across a boundary, choose a window containing
the whole call. Replaying overlapping intervals can store a call twice.

The result gives `start_s`, exclusive `end_s`, `total_s` and `processed_samples`.
A dated capture also gives the original `capture_start` in Unix seconds,
both for the file and for each saved call. The recorder uses the replay
timeline ending at the start of processing for storage and expiry. An old
or future file date cannot change how long a call is kept.

Use a plain SigMF file pair without links, with up to 256 KiB of metadata and
one capture starting at sample zero. Supported formats are `cf32_le`, `ci16_le`,
`ci8` and `cu8`. Rates must be multiples of 20 samples/s, from 48 kS/s to
20 MS/s for files and up to 10 MS/s for live recording. A read covers at most
400 ms. At 10 MS/s this is 4 million complex samples, about 31 MiB when converted
to complex64. The FFT, decoders and live queue need additional memory.

### From the dashboard

![The Clear calls panel: test mode is on, one radio records two channels, seven kept calls with their quality, and three text messages below them (all made up)](img/clear-traffic.png)

On **Decoders → Clear calls**, choose the radio, select the default system and
enter the frequencies. Paste a list separated by commas, semicolons or newlines.
Use `dmr:` or `tetra:` to override the default for any channel. **Add to Clear calls**
in the DMR or TETRA panel stages a frequency. The receiver keeps its current job.

Select a run length, optionally choose **Make audio later**, then press **Check**
to review the channels, centre frequency and sample rate. **Record** checks again
and can take the receiver from its current station. **Stop all** stops all active
Clear calls jobs. The demo shows simulated values.

The report gives processed input time, processing speed, CPU time and current
and peak queue depth. Processing speed divides input time by decoder and storage
time, excluding waits for samples and asynchronous WAV completion. Below 1×,
the job falls behind. Reduce the number of channels, try a lower supported rate
or defer audio. A radio overflow counts a driver event. Dropped seconds measure
samples the recorder skipped in software. Neither tells the length of an unknown
hardware gap. Possibly incomplete calls include missed or discarded speech, a
split call and speech closed at a gap. A count of zero cannot prove completeness.

While test mode or the permanent switch is on, a coloured line at the top
says so, with who answers for it, why and until when. The list shows how clean each call was,
and **Play** makes the sound when it is first asked for. **Text messages** are listed below
the calls, and a line per channel says how many data messages were not opened.

Test mode, playing calls from outside the amateur bands, and reading texts from there need a
private dashboard. That is one with a [login](dashboard.md#login-token), or one that only its
own computer can reach: started with `--host 127.0.0.1`, as on Windows, and without
`--trusted-host`, the option for a proxy that passes other computers on to it. Everybody who
uses that computer counts as you. The permanent switch is shown and cannot be changed there,
and the panel shows the whole command for it.

A station in the stations file does the same as **Record**, also after a restart of the box:

```yaml
calls-repeater: {device: nesdr, run: sdrdsp, command: calls, channels: [438.5125M, "tetra:438.9M"]}
```

For an operator-started test, set `autostart: false` so the next boot does not
repeat it. Timed jobs finish without an automatic restart.

```yaml
test-calls:
  device: nesdr
  run: sdrdsp
  command: calls
  autostart: false
  channels: [438.5125M]
  seconds: 60
  no_sound: true
  rate: 1024000
  gain: 24
```

Use the named options above. A calls station rejects extra command-line `args`.

| API | Action |
| --- | --- |
| `GET /api/calls` | what is open, the radios, what records now, and the newest calls and texts (`"kind": "text"`). `private` says whether this dashboard may do what needs a private one. A text from outside the amateur bands is `null` on any other |
| `POST /api/calls/check` with the same fields as start | preview with no radio access. Both accept optional `seconds`, `no_sound`, `rate` and `gain` |
| `POST /api/calls/start` with `{"device": "nesdr", "channels": "438.5125M, tetra:438.9M"}` | record |
| `POST /api/calls/test` with `{"who": "...", "reason": "...", "hours": 2, "channels": "451.2125M"}` | start test mode |
| `POST /api/calls/test/stop` | end it |
| `POST /api/calls/sound/DAY/NAME`, then `GET` of the same | make the sound of one call, and get it |
| `POST /api/calls/delete` with `{"ids": ["DAY/NAME"]}` | delete calls |

The health panel says which switch is on. A recorded call is also a line in the message log:
its frequency and length, nothing of what was said. For a text message it is only the
frequency and the time: the text stays in its file, and is gone when that is deleted.

A call becomes two files in `calls/` of the data folder, and a third one with a voice
decoder. A text message is the `.json` file alone:

| File | Content |
| --- | --- |
| `.json` | when, where, how long, how clean, and why it was allowed. For a text message: when, where, the text, how it was packed, and why it was allowed |
| `.dmr` | the speech code as received, 28 bytes for each 60 ms |
| `.tetra` | the same for TETRA, 37 bytes for each 60 ms |
| `.wav` | the sound, 8 kHz |

### When they are deleted

Calls and texts are deleted when their time is over. It does not matter whether something
still records:

| Who deletes them | When |
| --- | --- |
| the recorder | when it starts, then every 10 minutes |
| the dashboard, without an open page | a minute after its start, then every hour |
| the list, in the panel or with `sdrdsp calls list` | each time it is read |

A call past its time is not listed or played any more, even if it is still on the disk. On a
box without the dashboard, where nothing records, it stays there until somebody asks for the
list. The recorder also deletes the oldest ones when the folder holds more than 2 GB or 20,000
of them. To delete one earlier, use the panel or `sdrdsp calls delete`. `sdrbox recordings`
does not list or delete them. A copy that you made elsewhere is yours to delete.

### How clean a call was

`error_rate` is the share of wrong bits in the part of the speech that can be checked: 23
bits of each 20 ms in DMR, 330 of each 60 ms in TETRA. It needs no voice decoder.

| `error_rate` | What it means |
| --- | --- |
| 0 to 0.01 | clean |
| 0.05 | the limit at which makers state the sensitivity of a DMR radio (5 % wrong bits) |
| about 0.14 (DMR) or 0.12 (TETRA) | bits at random: there was only noise |

In TETRA a checksum covers the bits that matter most. It fits in 96 % of the slots with 5 %
wrong bits and in 59 % with 10 % (measured on made-up signals). A call where it fits in less than a quarter of them is not kept.

`missed_s` is how much of the call was not heard at all. With a voice decoder, `bad_frames`
counts the frames that it had to repeat or mute.

## Sound

DMR speaks a code (AMBE+2) that its maker holds patents on. TETRA has a code of its own: ETSI
publishes a decoder with the standard and keeps the copyright, so nobody may pass it on. The
box ships neither. If you may use them, build them on the box:

```bash
sudo scripts/13-voice-codecs.sh dmr      # shows a note about patents and asks
sudo scripts/13-voice-codecs.sh tetra    # shows a note about the copyright and asks
sudo scripts/13-voice-codecs.sh remove   # both
```

On a box installed from packages or from an image the script is
`/usr/lib/sdr-box/scripts/13-voice-codecs.sh`. On Windows, `sdrdsp` does the same in the
**SDR box command prompt**:

```bat
sdrdsp calls codecs dmr
sdrdsp calls codecs tetra
sdrdsp calls codecs check
sdrdsp calls codecs remove
```

It shows the same notes, asks the same question and builds the same sources. Windows has no
compiler, so it downloads one for the build ([Zig](https://ziglang.org), 102 MB, with a fixed
checksum) and deletes it again. `check` turns a made-up call into sound and compares every
sample with what the decoder of a Linux box makes of it.

For DMR it builds [mbelib](https://github.com/szechyjs/mbelib) from one fixed commit, for TETRA
the speech decoder of EN 300 395-2 from ETSI's file, whose checksum it compares. On a box
without internet, name that file with `--zip`. Both go where only `sdrdsp` finds them. They
read what came over the air, so they run in a process of their own, with limits on time and
memory (a job object on Windows). The same recorded call has the same samples on Linux and on
Windows. A DMR decoder that was built with version 0.28.0 or older differs by one step in one of some
thousand samples: `remove` and build it again if that matters. Without them calls are recorded and measured all the same, and `sdrdsp calls sound`
makes the sound later.

## How far it is proven

| | DMR | TETRA |
| --- | --- | --- |
| Made-up signals | Every speech bit of the clear calls comes out as it was sent, with several channels in one slice and with mobile radios that send without a repeater. Nothing of an encrypted call is kept, also when its beginning was not heard. The sound has the pitch that was sent | The same, with calls that another carrier sets up, radios whose clock is 5 kHz off, lost samples and somebody who joins late. Nothing is kept of a call that is encrypted on the air or from end to end, also when the network's messages call it clear, or of one that nobody calls clear |
| A real signal | The off-air sample in DSDcc's source package (20 seconds of FM audio, turned back into IQ): 19.6 s of speech without a missed burst, 0.1 % wrong bits, 2 of 978 frames without sound | None yet |
| Text messages, made up | Every kind of the table above comes back letter for letter, also with one wrong bit in 80 (one in 440 where the blocks carry more data and less protection). Nothing is kept of encrypted ones, announced or not, of positions, or of a message with a missing block | The same, in Latin, Cyrillic and Japanese, whole and in pieces. Nothing is kept of encrypted ones |
| Text messages, other programs | dsd-fme accepts the checksums of four kinds of packet and hands out the same bytes. It shows the same text for Motorola's, for the standard's with the short header and for the network's short message, but only the end of short data. At the full rate, which corrects no errors, the blocks that it finds good are the same | osmo-tetra puts the pieces together and names them short data. What it hands out are the same bits. It does not read the text itself |
| Other programs, speech | [dsd-fme](https://github.com/lwvmobile/dsd-fme) finds the same 978 frames in that sample, and reads 934 of them bit for bit the same | [osmo-tetra](https://osmocom.org/projects/tetra/wiki) finds the same speech slots in a made-up carrier. A made-up voice through ETSI's own speech and channel coder comes out of the recorder bit for bit, and sounds as if ETSI's decoder had been given the code directly |
| With the box's own radios | Not done yet: [#441](https://github.com/fantuznet/SDR-revival/issues/441) | Not done yet: [#443](https://github.com/fantuznet/SDR-revival/issues/443) |

No text message from the air has been read yet: both issues ask for one. CI repeats
everything on made-up signals, the comparisons and the DMR sample, on Debian and Ubuntu
(`scripts/ci/voice-codecs.sh`, `scripts/ci/tetra-reference.sh`). On Windows it builds both
decoders and compares their samples (`packaging/windows/smoke.ps1`).

## Reference decoder checks

These are agreement tests on specific inputs. They measure different parts of
the receiver. They do not rank sensitivity, speed or audio quality on live RF.

| Reference | Input and comparison | Reproducible CI job |
| --- | --- | --- |
| [DSDcc](https://github.com/f4exb/dsdcc) | DMR colour codes and slot types on generated IQ and the off-air sample distributed with DSDcc. Audio is off. | [DMR monitor](../scripts/ci/dmr-reference.sh) |
| [dsd-fme](https://github.com/lwvmobile/dsd-fme) | Generated Tier III control messages, grants, channel plan and neighbours. A second job compares clear speech frames against generated data and the DSDcc sample, plus generated texts. | [Control](../scripts/ci/dmr-control-reference.sh) and [voice and texts](../scripts/ci/voice-codecs.sh) |
| [osmo-tetra](https://osmocom.org/projects/tetra/wiki) | Generated network identity, frequencies, service flags, neighbours and allocations, then clear speech slot and text bits. The separate sound check uses ETSI's coder and decoder. | [TETRA](../scripts/ci/tetra-reference.sh) |
| [TETRAPOL-kit](https://github.com/TenGbps/tetrapol-kit) | `tetrapol_dump` reads the cell, neighbours and channel assignments of a generated control channel. TETRAPOL remains a [network monitor](tetrapol.md) only. | [TETRAPOL](../scripts/ci/tetrapol-reference.sh) |

The jobs run on Debian 13 and Ubuntu 26.04. They exercise the comparators in CI.
There is no need to install them on the receiver. No comparison authorizes
recording on a channel or qualifies a particular antenna, radio or clock.

## Compared with other programs

| Program | What it does | Difference |
| --- | --- | --- |
| [dsd-fme](https://github.com/lwvmobile/dsd-fme) | Many digital modes from FM audio or one radio, WAV file per call, sound through mbelib | One channel at a time, shows radio and talkgroup numbers, can take keys |
| [SDRTrunk](https://github.com/DSheirer/sdrtrunk) | Many channels on several radios, DMR and TETRA among them, plays and records calls | A desktop program. Its AMBE decoder (JMBE) is also built by the user, for the same reason as here |
| [DSDcc](https://github.com/f4exb/dsdcc) | One channel from FM audio, used by SDRangel | Sound through mbelib or an AMBE chip |
| [OpenWebRX+](openwebrx-devices.md) | One channel, live in the browser | Needs an AMBE chip or a codec server for DMR speech |
| [osmo-tetra](https://osmocom.org/projects/tetra/wiki), telive | One TETRA carrier per receiver. Speech through ETSI's decoder, built by the user as here | Shows subscriber numbers and messages, recent versions can take keys. The fork osmo-tetra-sq5bpf also reads texts. We read its source for comparison and did not run it |
