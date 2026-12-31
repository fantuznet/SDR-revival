# Airspy R2 lab 0.1.0-alpha.2

**Source preview for simulation and review only. Keep stock firmware installed.**
This experiment is versioned separately from SDR box. The archive contains
source, tests and the licence. It has no installer, loader or device image.
The stock updater continues to accept only approved vendor releases.

## What changed since alpha.1

Two simulated failures motivated the new receive path. An early wake could
send cleared memory as the first block. A slow host could read half a block,
pause while the ADC reused the buffer, then read samples from a later block.
The [upstream base](https://github.com/airspy/airspyone_firmware/tree/400818502ffe782d81d561122f3e4b73390564d7)
uses one bulk IN descriptor. The preview keeps that descriptor on endpoint
`0x81` and divides the existing 32 KiB buffer between two owners.

| Region | Owner | Use |
| --- | --- | --- |
| `0x20004000–0x20007fff` | M4 ADC DMA | Two alternating 8 KiB capture halves |
| `0x20008000–0x2000bfff` | M4 producer, then M0 USB | Two 8 KiB staging slots, one transfer in flight |

1. M0 signals readiness for the current stream after tuner setup. M4 discards
   the first two observed completions after that signal. One interrupt may
   already be pending and the following block may span the tuner change.
2. M4 checks the active DMA destination and next descriptor before copying
   the idle half. It publishes 4,096 real samples as 8,192 raw or 6,144
   packed bytes. It discards the copy on an observed DMA boundary, position
   mismatch, error or stream change. If both slots are full, new data is
   dropped. The interrupt handler never waits for USB.
3. M0 skips a busy endpoint. It retires a submitted slot only after an
   inactive, successful completion with no residual bytes. An error, short
   transfer or unconfirmed flush stops further submissions until a fresh
   boot. A host may already have received a prefix, so there is no replay.
   A restart discards stale, unsubmitted slots. Rate or format changes
   require an idle, stopped stream. USB configuration does not start RX.
   A bus reset takes priority over setup and completion events in the
   same interrupt snapshot.

The debugger can inspect `cm4_data_share` for observed, warm-up, full and
unstable counts, stream generations and DMA faults. `r2_diag` records USB
submissions, completions, busy polls, stale slots and the first USB fault.
Counts wrap modulo 2³². Interrupts can coalesce, so the sequence numbers
cannot measure exact sample loss. Neither structure is exposed over USB.

## Clock and device boundaries

- The linked R2 preview clears the bias latch before enabling its output.
  Failed Si5351 probe patterns stop startup instead of selecting a Mini.
  It copies the 620-byte NOS configuration, clears the rest of the 3 KiB
  area and checks CRC-32 before interpreting the expansion records.
  [Linked startup tests](NO_FLASH.md#linked-preview-startup) also check
  clock programming, bounded PLL waits and the flash serial-number fallback.
- The M4 retains four existing Si5351 status observations in
  `si5351c_read`. The CLKIN loss bit in the second read selects either
  the crystal with any valid stored correction or the external reference
  without that correction, as in stock firmware.
  Startup stops on an initialisation flag, loss of the selected clock
  input or a final unlock indication from a required PLL. It never switches
  sources to hide a fault. These readings cannot prove that the input
  is 10 MHz, that the PLL stays locked or that the GPSDO
  is disciplined. The clock tables and sampling rates remain unchanged.
- The preview removes flash erase and programming routines and limits
  USB requests. It drops the vendor reset, raw register writes, GPIO,
  flash access and Microsoft OS descriptor command. Bias requests can
  only switch power off. The RX start check recognises the shared NOS
  family. It cannot distinguish R2 from R0 or prevent earlier hardware
  initialisation. Mini, HF+ and Windows driver binding are outside scope.

## Simulated update and recovery

`maintenance.py` models a stock → lab → newer lab → stock round trip using
nonbootable 64 KiB fixtures. It requires explicit selection, a known board
revision, a pinned digest, two consistent stock reads and a separate clock
correction. It checks the internal reference and absent CLKIN before erase.
An ambiguous write blocks retries. After explicit offline recovery, the
model still requires a separate USB observation of the expected board,
serial, protocol, stock version, sector bytes, calibration and clock state.
A successful readback alone leaves recovery pending. If the last offline
acknowledgement is lost after verification, the model accepts a subsequent
read-only confirmation without repeating the erase.

The tests cover 3,126 power and USB cuts across three transitions and 521
power cuts during the recovery drill. They exercise half-page and whole-page
boundaries, inconsistent backup reads, swapped pages and stale boot reports.
In 3,629 of those cases the test reconstructs the operator session after
process loss. A separate record retains the backup, highest attempted
version and whether independent recovery or USB confirmation is pending.
The test rejects inconsistent records and a stock backup presented alone
with a running lab image. The record is held in memory. A trusted
inventory, durable backup, persistent pending flag and independent recovery
channel are simulated assumptions. [Issue 541](https://github.com/fantuznet/SDR-revival/issues/541)
tracks the evidence required for actual updates.

A second drill begins with a torn update and an interrupted stock restore.
It interrupts recovery again at each of 521 checkpoints without normal
USB. Tests also change individual backup pages, identities, calibration
and readback results. Physical recovery remains a prerequisite for a
trial on a spare. There is no automatic erase or automatic rollback.

A separate Linux test terminates a child process at 12 points while
writing **synthetic** backup and recovery records in temporary directories.
The previous entry can remain intact yet stale after an interrupted
replacement. A parent process holds the independently expected state.
This tests file visibility after process death. It assumes a trustworthy
external record and cannot establish power-loss durability.

## Reproduce on Linux

Install a host C compiler, make, python3-yaml, gcc-arm-none-eabi,
binutils-arm-none-eabi and libnewlib-arm-none-eabi. Run as a regular user.
The native and maintenance tests work offline. The cross-link needs the upstream download.

```sh
work=$(mktemp -d)
python3 -B tests/check_build.py
python3 -B tests/test_maintenance.py
python3 -B tests/test_rescue.py
python3 -B tests/test_return_check.py
python3 -B tests/test_return_process.py
python3 -B tests/test_inventory.py
python3 -B tests/test_journal.py
python3 -B tests/test_observations.py
for target in rx pipeline service restart buffers host
do
  cc -std=c11 -O2 -Wall -Wextra -Werror -Wpedantic "tests/test_$target.c" -o "$work/$target"
  "$work/$target"
done
for depth in 4 6
do
  cc -std=c11 -O2 -Wall -Wextra -Werror -Wpedantic -DR2_SRAM_LAB="$depth" \
    tests/test_sram32.c -o "$work/stress"
  "$work/stress"
done
python3 -B build.py --repeat "$work/arm"
python3 -B tests/check_source.py "$work/arm/source"
```

To exercise linked code for both active cores on Linux x86-64, install the
hash-pinned Unicorn wheel in the scratch directory and use the same
cross-link output. The emulator needs no connected devices.

```sh
python3 -m pip install --no-deps --only-binary=:all: --require-hashes \
  --target "$work/emulator" -r tests/arm-requirements.txt
PYTHONPATH="$work/emulator" python3 -B tests/check_startup.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_ram.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_reset.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_stream.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_shadow.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_handoff.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_entry.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_banks.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_watchdog.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_reload.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/count_pll.py --stock-only "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_m0.py "$work/arm/source"
PYTHONPATH="$work/emulator" python3 -B tests/check_m4.py "$work/arm/source"
```

The M0 test obtains the completion callback from the linked endpoint
and replays 1,792 token cases, including duplicate notifications and
ticket rollover. The M4 test uses synthetic DMA registers.
It checks every output byte, both buffer halves, startup, a full queue,
an interrupt, a DMA error and a stop partway through copying. The instruction
ceiling rejects a path longer than the 10 MS/s clock budget even at one
instruction per cycle. Passing it cannot establish deadline compliance.
The handler test excludes bus arbitration and the receiver boot path.

The M4 now copies eight raw words at a time or packs eight 12-bit samples
into three words. The [handler test](tests/check_m4.py) exercises every
16-bit input value in each packed lane, including the upper flag bits.
It checks access order, exact bytes and preservation of registers r4–r11.
With Arm GCC 14.2.1 and Unicorn 2.1.4, the linked 16 KiB preview gave these
instruction counts for each successful 4,096-sample interrupt on either half.

| Format | Before (6f1ca091) | Batched copy | Reduction |
| --- | ---: | ---: | ---: |
| Raw, 8,192 bytes | 6,263 | 1,148 | 81.7% |
| Packed, 6,144 bytes | 13,954 | 8,313 | 40.4% |

Multiple-register instructions still transfer each word. ADC and USB
byte counts are unchanged. The reduction cannot be converted directly to
cycles, throughput or RF quality. The scheduling studies below keep their
original assumed delays.

These reductions compare **two lab revisions**. For the separate stock
comparison, the published rc10-6 image and the preview have the same
620-byte R2 configuration. The startup test checks its SHA-256 against
bytes `[0x50dc, 0x5348)` of the official `airspy_rom_to_ram.bin`.
The stock raw interrupt hands off a buffer without copying samples.
Stock packing runs in the foreground. With the same compiler and emulator,
the packed interrupt plus productive foreground pass took 9,764–9,765
instructions in a rebuild of the tagged source. The preview took 8,313
inside its interrupt. The change reduces total packed work in this test
but puts more work in the interrupt handler.

The GitHub Actions **Airspy R2 source preview** workflow packages the reviewed
paths first and tests that archive. Its `airspy-r2-lab-source` artifact
contains a tarball and `SHA256SUMS`. After unzipping, run
`sha256sum --check SHA256SUMS` before extracting the tarball. Compare the
workflow commit with the revision under review. The checksum alone does
not authenticate the archive.

| Check | Evidence |
| --- | --- |
| Input | SHA-256 of upstream source archive and edited files, bounded extraction, no links, empty scratch directory |
| Native receive code | 1,792 token and residual-length combinations, 65,536 alternating packed/raw transfers, delayed DMA, counter wrap and interrupted stop |
| Sample integrity | Split USB reads across 1,024 more ADC completions in each format, pending interrupt at startup, mid-copy changes, reset while busy and exhaustive 12-bit packing lanes |
| Mixed traffic | 1,000,000 deterministic events with a separate host queue, raw and packed sample comparison, delayed completions and stream restarts |
| ARM cross-link | Two clean builds from one download with matching loadable segments, vector addresses, reset handlers, image size budgets, required and forbidden symbols, labelled M0 embedded in M4. The separate M0s links but stays halted by upstream design |
| Linked preview startup | 36 runs to USB controller start and 67 guarded stops on synthetic peripherals, including clock bus faults and delayed replies |
| M4 clock replay | 4,096 combinations of status, reference changes and calibration validity using the staged selection code with simulated reads |
| M0 control replay | All 65,536 bias index values and all receiver-mode values across five hardware IDs, plus 128 USB interrupt snapshots using the staged handlers |

## Limits and next tests

Treat all linked files as temporary compiler outputs. Link checks cannot
prove there are no persistent writes. The calibration still depends on
mapped flash. A build named `rom_to_ram` provides no guarantee of safe RAM
boot or independent recovery.

The mixed-traffic test intentionally overloads the queue. Its 374,940
generated blocks include 110,186 completed transfers, 249,863 drops while
both slots were occupied and 14,891 unsubmitted blocks discarded on stream
changes. Every active transfer matched the expected bytes. The schedule
tests ownership and accounting. Its loss rate has no hardware meaning.

### SRAM-only execution in the emulator

The [stock startup](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L419-L465)
reads configuration and calibration from flash. A
[serial number fallback](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/rom_iap.c)
can also access the flash chip. A RAM linker script alone cannot isolate
this code. The existing ROM-to-RAM build still has those dependencies.

`tests/check_ram.py` separately links the capture and queue code as two
freestanding Thumb programs. The emulator seeds private and shared
memory with nonzero patterns, checks stack guards and loads initialised
data directly into SRAM. Neither core maps flash, boot ROM, address zero
or peripheral registers. The M0 uses the upstream endpoint, queue and
transfer descriptor types with stubbed controller operations. The function probe
calls `lab_init` directly. The separate [32 KiB reset
test](tests/check_reset.py) starts at emulated M4 and M0APP vectors and
copies initial data between SRAM regions. A separate [shadow test](tests/check_shadow.py)
maps the first page of each simulated SRAM bank at zero for reset vector
reads. The [handoff test](tests/check_handoff.py) interrupts the simulated
preload while identical bytes from an older run remain in both banks.
Both CPUs must stay parked until the current transfer is complete.
The [cold entry test](tests/check_entry.py) begins with empty,
non-executable image banks. It stages both images and startup records
before entering through the shadow vectors with deliberately stale
registers. Partial construction also requires a complete detach.
The [reload test](tests/check_reload.py) interrupts removal of each
mapping, rejects stale callbacks and checks a fresh start in the other
sample format with retained data from a full queue. A changed stock
sector or calibration requires a new independent recovery check.
The [clock-loss drill](tests/check_watchdog.py) suspends both guests and
models an independent observer. A fresh start from empty banks on an
internal reference requires separate evidence of the cause, a confirmed
detach and a fresh stock check. See the [limits of this model](NO_FLASH.md#when-both-cores-stop).
All tests exclude physical USB enumeration and device loading.
The [trial criteria](NO_FLASH.md)
describe how to interpret a successful run.

The M4 clears the queue and announces its test run, stage count,
address and mailbox size. The M0 must confirm the same layout before
capture starts. In the reset test, the cores also check a pinned synthetic
receiver profile in shared SRAM and exchange a second request and reply.
The emulator interleaves the CPUs at different instruction ratios,
dispatches simulated DMA and USB events through the linked vectors and
checks repeated USB completions while DMA reuses retired slots. It also
pauses a processor during the final startup checks and inside a USB
interrupt to test the boundary between delayed progress and a stalled peer.
[Fault and recovery tests](NO_FLASH.md)
cover stalled cores, unexpected interrupts, pending descriptors and
interrupted observation of a simulated return to stock. If the observer
process dies, its replacement must collect all four return observations
again. If the [inventory process](tests/test_inventory.py) also stops,
reopening requires a matching baseline and independent confirmation of
the latest observation ID. Tests also reject
old offers, mixed four/six-slot builds, changed fields, repeated
initialisation and restart without an idle queue. The model assumes a
trusted coordinator and quiescent cores at cold start. It cannot verify
physical board identity.

| Staging | Range in the model | Mailbox | Purpose |
| --- | --- | ---: | --- |
| 16 KiB | `0x20008000–0x2000bfff` | 72 bytes | Two slots, original preview |
| 32 KiB | `0x10082000–0x10089fff` | 96 bytes | Four slots, preferred candidate |
| 48 KiB | `0x10082000–0x1008dfff` | 128 bytes | Six slots, comparative test |

[NXP's bus matrix and memory map](https://cache.nxp.com/docs/en/data-sheet/LPC4370.pdf#page=60)
show the 72 KiB local bank on the USB0 DMA path. Both candidates leave
8 KiB below staging for M4 data and separate staging from the 128 KiB
instruction bank. The distance to the initial M4 stack pointer is
32,736 or 16,352 bytes, respectively. The test checks static occupancy
against the ordinary preview. The 24-byte lab handshake follows the
mailbox. Stack usage, bus contention and actual USB service still need
measurement. Neither candidate adds a copy or changes the USB rate.

The 32 and 48 KiB [bank tests](tests/check_banks.py) place two simulated
16-byte ADC DMA descriptors on the M4-only, non-executable ADCHS page at
`0x20002000`. They check the linked address and the ring used during
capture. Both descriptors must stay outside the local bank used for USB
staging. Both layouts reject a damaged ring before arming. The 32 KiB
reset model checks again after the peer handshake, after DMA enable,
at interrupt entry and before publication. Tests inject faults at the
first, middle and last copy writes in raw and packed modes. The affected
block stays unpublished and the outstanding USB payload remains intact.
These are checks at specific events. A real DMA controller might already
have used a damaged descriptor between checks.
The original 16 KiB linked preview is unchanged. Only a physical
measurement can establish the effect on bus contention or FIFO loss.

The emulated M4 also exercises the
[original correction](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L342-L347)
and clock choice with synthetic SRAM inputs. At the R2 tuner reference of
25 MHz, −1,000 ppb should subtract 25 Hz. Adding half the divisor before
signed division and truncating toward zero subtracts only 24 Hz. A
lab-only comparison rounds to the nearest Hz, ties away from zero.
Across 416 combinations it keeps the arithmetic error within half a Hz
(20 ppb) when calibration applies. Missing calibration and an external
reference leave the nominal value intact. A late CLKIN loss cannot switch
the selected plan. This calculation neither measures oscillator error
nor changes the receiver's tuning, stored calibration or GPSDO.

Twelve fresh runs cover all three depths, both formats and two inputs. The
test follows the descriptor page pointers, checks bytes and ticket wrap,
holds the first transfer, interrupts a copy and quarantines a short
transfer. It treats a batch of completions as simultaneous. The cores
take turns. This checks ownership and data integrity without modelling
parallel execution or physical timing.

A synthetic 12-bit carrier at `0.25 + 1/65536` cycles per real sample
exposes a 90° phase error if four missing blocks are silently joined.
Using independent sample positions keeps the calculated phase error
below 0.002 radians in the fixture. That bound applies only to this
test signal. See the [trace format and qualification protocol](QUALIFICATION.md)
for clock evidence, missing markers and the proposed comparison with stock.

### Scheduling limits

The native service test checks 6,552 schedules with 256 blocks each.
It offers up to thirteen evenly spaced 512-byte packet opportunities
per 125 µs USB high-speed microframe. Only the first 7, 8, 9, 10 or 13
opportunities are available to the receiver. This idealised schedule
has no transaction errors. The 13 start offsets are discrete samples.

- With immediate copying and no rearm delay, 10 MS/s I/Q needs at least
  10 of those opportunities in raw mode, or 8 packed, for the tested runs.
- A single 1 ms service pause at 16 ms, with full service otherwise and
  zero copy or rearm time, drops four blocks at 10 MS/s and none at
  2.5 MS/s in both formats. A 4 ms pause causes loss at both rates.
- Another 312 schedules within the total reserve the stage at the ADC
  boundary and delay its availability by 50, 100, 150 or 200 µs. At
  10 MS/s with 10 raw or 8 packed opportunities, the first three delays
  pass without loss. A 200 µs delay costs 70–71 blocks depending on phase.
  All four pass with 13 opportunities. These are assumed delays, not
  timings measured on the chip.

The copy costs CPU time and raw transfers are half the previous size,
doubling the raw completion rate at equal throughput. At 20 million real
samples per second each ADC half takes 204.8 µs to fill. At 24 million it
takes 170.7 µs. Interrupt latency and copying share that budget. The
single-threaded simulator does not establish timing, bus arbitration,
memory visibility or interrupt flag behaviour on the controller.

### Larger buffers and sample age

`tests/test_buffers.c` evaluates 936 projections after 104 calibration
cases. The table shows **lost blocks out of 256** during a single
USB pause in the same idealised schedule at 10 MS/s I/Q, raw. The last
column is the worst per-run 99th percentile across 13 phases, from the
oldest sample in each delivered block to the final packet. Lost blocks
are excluded. Dropping older blocks can make this number look better.

| Staging | Slots | 1 ms pause | 4 ms pause | p99 age, 1 ms pause |
| --- | ---: | ---: | ---: | ---: |
| 16 KiB | 2 | 4 | 19 | 446.8 µs |
| 32 KiB | 4 | 2 | 17 | 1,266.0 µs |
| 48 KiB | 6 | 0 | 15 | 1,266.0 µs |
| 64 KiB | 8 | 0 | 13 | 1,266.0 µs |

The table is a timing model. Separate ARM tests exercise two, four and
six slots. The six-slot variant keeps independent tagged cursors because
a 32-bit ticket wraps before a multiple of six. Eight slots would exceed
the 128-byte mailbox. A separate native test runs 300,000 deterministic
events per larger size with stalls, format changes and delayed interrupts.
Independent sample markers reveal gaps missed by interrupt counts. All sizes retain
two 8 KiB ADC halves. Bigger USB queues cannot extend the ADC copy deadline.

With repeated pauses, varying packet availability, copy time and interrupt
latency, the model loses 68–79 raw blocks out of 2,048 at two slots and
34–37 at four. Eight absorb those bursts, yet lose 120 blocks with an
extra 160 µs of interrupt delay every seventeenth block. Even eight lose
154 blocks under sustained service of nine packets per microframe.
At 2.5 MS/s a single 1 ms pause costs no blocks at any tested depth.
For continuity, compare the lower rate first when bandwidth permits.

### Interrupt delays during sustained acquisition

Eight additional [native service trials](tests/test_service.c) model the
two-slot preview for 8.192 seconds each. They use an uncontended bus with
immediate USB rearming to isolate the cost of the M4 interrupt and copy.
The fixed schedule assumes 10–36 µs of interrupt delay and 70–109 µs
for a raw copy or 120–159 µs for packing. The paired runs add a 160 µs
interrupt delay on selected blocks. A late copy also delays the next
interrupt. The model excludes merged interrupts.

| I/Q rate | Blocks per run | Extra delays | Raw misses | Packed misses |
| --- | ---: | ---: | ---: | ---: |
| 10 MS/s | 40,000 | 283 | 283 | 638 |
| 2.5 MS/s | 10,000 | 65 | 0 | 0 |

The matching controls without extra delays delivered every block. No
USB queue filled in any of these runs. All losses came from missing the
ADC copy deadline. Additional USB staging cannot recover those samples.
Each delivered block is checked against a unique sample marker. The
assumed costs do not predict the timing of an LPC4370.

### Bus contention and slow host callbacks

The [native queue replay](tests/test_sram32.c) runs 32,768 high-speed
microframes (4.096 simulated seconds) per case. Every 64 ms a seeded
schedule withholds all packets for 0.5–2 ms, then allows 5–9 per
microframe until 4 ms. The remaining frames allow 13. Completion
notifications incur up to three extra packet slots of delay.

Both columns include that traffic. The second also pauses host callbacks
for 128 ms four times. Counts are dropped blocks out of 20,000 at
10 MS/s I/Q. At 2.5 MS/s, all eight cases delivered all 5,000 blocks.

| Staging and format | Ordinary callbacks | Paused callbacks |
| --- | ---: | ---: |
| 32 KiB raw | 514 | 950 |
| 32 KiB packed | 340 | 1,299 |
| 48 KiB raw | 386 | 834 |
| 48 KiB packed | 215 | 1,209 |

Packing reduces bus traffic. During callback stalls the [modelled host](tests/test_host.c)
has 16 posted reads holding 24 packed blocks each, compared with 32 raw.
The packed queue therefore runs out of space sooner. Extra staging helps
brief interruptions but cannot absorb a long host stall. The test checks
each packet through its descriptor, accounts for gaps and excludes the
last partial read from completed callbacks. Copies and priming take zero
simulated time. Actual host scheduling, USB retries and DMA contention
remain unmeasured.

### Adaptive host read experiment

The same replay varies **host** read size between stopped acquisitions
at 10 MS/s I/Q with packing. It keeps 16 reads within a 4 MiB payload
budget. If all reads fill during a 4.096 s window, the next run grows
one step. Two consecutive windows below half occupancy shrink it one
step. Bus losses alone cannot grow the allocation. The queue must first
drain and every simulated cancellation must be acknowledged, including
the last partial read. A duplicate acknowledgement cannot release it.

Ten windows per staging size exercise growth, a single quiet interval,
overload at the cap and gradual shrinkage. With four 128 ms callback
pauses per window the results were as follows.

| Blocks per read | Host payload | Drops at 32 KiB | Drops at 48 KiB | Mean oldest sample age at callback, 32 KiB |
| ---: | ---: | ---: | ---: | ---: |
| 24 | 2,304 KiB | 1,299 | 1,209 | 12.60 ms |
| 32 | 3,072 KiB | 827 | 713 | 15.03 ms |
| 42 | 4,032 KiB | 340 | 215 | 16.52 ms |

At 42 blocks the pauses add no loss beyond bus contention in this
schedule. Extending each pause to 192 ms raises the counts to 1,395 and
1,337. Larger reads also increase sample age. For 32 KiB with ordinary
callbacks the mean rises from 5.22 to 8.96 ms. Age includes acquisition
and callback delay and excludes cancelled reads. The host library is
unchanged. Real driver limits and asynchronous cancellation need separate
testing.

### Stop and restart

The host-only restart proposal waits for natural completion, models a
flush and requires two quiet observations within eight polls. The poll
count has no time equivalent. Only a fresh, single-use request can restart
a verified queue. Tests cover 81 delay pairs, seven interrupted transfers,
256 EP0 pool combinations, late events, overlapping stops and corruption
after verification. The producer acknowledgement and controller behaviour
are simulated. No automatic restart is enabled in the linked preview.

A second model follows the
[host library stop order](https://github.com/airspy/airspyone_host/blob/229d5a5045b890621cd9cc200a19b1541c6021ae/libairspy/src/airspy.c#L1115-L1155)
and waits for all 16 callbacks before reusing host slots. It tries every
device block offset in a 32-block raw or 24-block packed host buffer.
Of 168 scenarios, 56 with a natural completion permit a new request.
The 112 short or missing completions keep the device transfer quarantined.
Each submission has its own 64-bit ID. Late replies cannot release a
reused host slot. Missing replies exhaust a separate eight-observation
budget for the entire callback set. ID exhaustion prevents further reuse.
A client requiring the unsupported GPIO bias command must stop. The
test simulates that refusal and callback ordering. It does not run
libusb or change the host library.

The [32 KiB stream exercise](NO_FLASH.md#coordinated-pause-under-load)
combines the two emulated ARM cores with synthetic host confirmations.
It checks a controlled drain and re-arm while a transfer is active,
including a change between packed and raw at the stream boundary.
Hard faults still require an independent simulated return to stock.

A permanently active transfer can prevent progress. Some stock reset,
flush and control paths still wait. Even an ordinary stop with a transfer
in flight may require a fresh boot. Automatic restart needs a verified
controller flush. Control endpoint queue ownership after repeated resets
still needs verification on the controller. The preview cannot fix a receiver that fails to enumerate
with an external clock.

[Issue 536](https://github.com/fantuznet/SDR-revival/issues/536) tracks the
independent rollback drill and matched stock comparisons required before an
installable candidate. No reception, speed or recovery improvement has been
demonstrated on hardware.

## Licence

This preview is distributed under [GPL-3.0-or-later](COPYING). The receive
path adapts Airspy's GPL-2.0-or-later USB queue by Jared Boone, Ben Gamari
and Benjamin Vernoux. The separate upstream download retains its original
notices, including those of libopencm3.
