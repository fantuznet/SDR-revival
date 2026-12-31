# What would make a volatile Airspy R2 trial credible?

**Keep the only receiver on stock firmware.** The lab runs selected M4 and
M0APP code in an emulator. It provides no device loader. The test vectors
are for a synthetic memory map and cannot start a real R2.

## What the 32 KiB startup test covers

The [queue test](tests/check_ram.py) begins at `lab_init`. The separate
[reset test](tests/check_reset.py) reads the stack pointer and Thumb reset
address from each linked vector table. The [ARM startup code](tests/ram_reset.c)
copies initial data from SRAM, clears uninitialised variables and checks
the trial record. The test starts with dirty memory, checks every guest
store against permitted ranges and keeps address zero, ROM, flash and
peripheral registers unmapped. It uses a synthetic internal 25 MHz profile.
M0SUB stays parked by assumption. There is no clock or bias control.

The [cold entry test](tests/check_entry.py) omits the emulator's usual
preinstalled image, initial data and startup records. Both instruction
banks start empty with execution disabled. The coordinator checks the
profile and run record through both cores' views, then loads the linked
images. Each core enters at its own reset vector with a deliberately
wrong previous stack pointer and poisoned registers. The first instruction
must see the stack pointer and Thumb target from the vector table. Both
sample formats must deliver a fresh marked block.

Each CPU is registered before its first mapping. If setup fails on
either CPU, the coordinator removes every mapping it acquired. Losing
an unmap acknowledgement still requires a successful detach retry.
This tests the lab's entry assumptions. The boot ROM, physical SRAM
remapping and the initial state of the real peripherals remain untested.

Both cores read an [83-byte fixture](tests/check_profile.py) from shared
SRAM at `0x20001d00`. It carries the run ID, internal reference, disabled
external clock and bias settings, and the simulated spare's identity and
12 calibration bytes. The [ARM checks](tests/ram_profile.h) pin the
expected values independently. Neither guest can write the fixture.
Changing one bit in each byte in turn must block startup. This exercises
input validation only. It cannot read a real radio's identity or apply
a correction to its tuner.

M4 clears four slots and offers the queue. After M0APP acknowledges, M4
checks the empty mailbox and requests a second reply for this run. A peer
that stopped after its first reply cannot complete that exchange. Before
enabling simulated DMA, M4 checks the whole mailbox again and requires the
same session, peer state and readiness flags. The request marker distinguishes
runs in this model. It cannot authenticate the other core.

The test interleaves M4 and M0APP from the offer onward. It runs paired
instruction slices of 1/1, 17/17, 64/16 and 16/64 with either CPU first.
Both raw and packed cases check run markers in the first delivered samples,
the sequence number and the complete USB transfer descriptor. Separate
fault tests pause either processor or both, interrupt startup, change each
mailbox word before and after the second exchange, and reset a core with a
live descriptor. The readiness limit is eight polls, each peer wait allows
4,096 polls and the coordinator budgets 262,144 scheduled instructions per
handoff, including suspended slots. These limits bound simulation work.
They give no wall-clock timing guarantee for hardware.

The last reply can become stale while M4 starts the queue. The test stops
M0APP just after M4 enables simulated DMA, starts the queue or publishes
the armed state, and during the final profile scan. M4 checks the peer
after reading the profile and before unmasking interrupts. Each fault must
leave DMA stopped, M4 interrupts masked, both cores in the failed state
and no samples published.

### Which bank supplied the reset vectors?

The separate [shadow test](tests/check_shadow.py) gives each simulated
processor a read-only, non-executable alias of its first 4 KiB of SRAM at
address zero. It reads the initial stack pointer and reset vector through
that alias and executes at the absolute SRAM address. Subsequent M4
interrupts can use either the alias or the absolute vector table. M0APP
keeps using its own alias.

The test swaps the backing pages and tries a byte-identical copy from a
different bank. It checks the expected bank, trial and contents before
dispatch. The emulator supplies the bank identity. A real receiver still
needs an independent way to verify the ROM handoff and address mapping.

### Can an incomplete load look correct?

Yes. A previous run of the same build can leave all the expected bytes in
SRAM. A comparison with the linked image would then pass even if the new
transfer stopped halfway. The [handoff test](tests/check_handoff.py)
requires both a complete sequence for the current run and a comparison
of each mapped image with the linked bytes.

The coordinator splits the two cores' code and initial data into pieces
of up to 256 bytes, at most 92 pieces altogether. It cuts the sequence
before each piece and tries short, stale, reordered, duplicate, missing
and extra reports. It also checks the run, profile and empty handshake
before staging. In the emulator alone, each piece is first replaced with
its bitwise complement and read back. Every byte must then change during
the final copy. The [reload test](tests/check_reload.py) silently truncates
both writes in separate runs on each core, for both code and initial data.
A rejected transfer cannot resume. Both simulated
CPUs stay parked, with no executable mapping and no change to the mailbox
or sample buffers. A new trial requires a simulated return to stock.

The coordinator checks both banks before M4 starts, again before M0APP
starts and once more before both proceed. Tests alter vectors, instructions,
initial data and stack guards on each core, and substitute an old boot
record and profile that agree with each other. A fault after the M4 offer
leaves M4 suspended with DMA idle. Successful controls start with deliberately
wrong bytes, replace all four regions and observe a raw or packed transfer.

The handoff belongs to the observer that recorded the original stock
baseline. Replacing that observer just before the final preload report
or while M0APP stores its acceptance retires the attempt. Even if all
bytes and the run ID still match, neither a late acknowledgement nor a
retry may start capture. A replacement can only complete recovery.

The chunk size, completion reports and execute permissions belong to the
test harness. They do not describe the LPC4370 ROM protocol or establish
which memory regions it reserves. No program is sent to a device.

### Unloading a stopped or inconsistent guest

The coordinator stops dispatching events to both cores before removing
execution permissions, cached translations and all mappings, including
the vector aliases. It runs no cleanup code from the failed guest. If a
permission change fails it tries to unmap the executable pages directly.
Even if all mappings have disappeared, losing the last acknowledgement
leaves the attempt unresolved. Only completing the detach can move recovery
forward. A late IRQ, saved CPU reference or replacement observer cannot
restart the old run.

The [reload test](tests/check_reload.py) fills the four slots, leaves
both IRQs pending and interrupts each unmap in raw and packed mode. It
also interrupts temporary and final execution grants and fails permission
revocation on either core. The backing sample bytes must remain unchanged
through detach. Two further trials retain volatile bytes from the previous
run, including stack interiors, DMA buffers, descriptor and queue state.
After a simulated cold return, new CPU contexts start in the opposite
format with those bytes present. The first completion must belong to the
new run. The test never carries boot evidence or CPU contexts forward.

These checks apply between events in a controlled emulator. They cannot
force a stalled CPU to stop, drain a physical USB controller or establish
that the ROM can reclaim a device whose clock has failed.

### Repeated transfers and fault handling

Before reset or interrupt dispatch, the emulator compares the mapped
vector table, code and initial data against the linked image. It rejects
instruction fetches in the vector table, after the linked code or inside
the initial data. Tests change all 69 M4 and 48 M0APP vector entries in
turn, including a correct Thumb address assigned to the wrong interrupt.

The test stages synthetic DMA and USB events separately and dispatches
them through M4 IRQ2 and M0APP IRQ8. M0APP checks the descriptor and held
slot before retirement. M4 may reuse that slot immediately. Each processor
checks for a new M0APP completion count matching the retired count and the
current run. A repeated observation cannot keep the transfer alive.

In each format the test fills all four slots, checks that the next block
is dropped without overwriting queued samples, then completes twelve
transfers. It refills each slot before polling for progress. One observer
waits through two full laps. A stall on the thirteenth transfer must leave
the descriptor and payload intact, even after a late event. The coordinator
labels synthetic completions by submission within one run and discards old
events on cold return. A real USB completion does not supply that label.

Another test pauses M0APP inside its second USB interrupt, just after it
retires the slot or during the next profile read. M4 has yet to see the
first receipt. That count is new to M4 but already behind the queue,
so it cannot reset the watchdog.
After seven unsuccessful polls the handler can resume and report progress
once. On poll eight M4 stops DMA. M0APP then rechecks the peer and leaves
the previous receipt intact. The retired slot stays retired in both cases.
This test runs with raw and packed samples. It checks specific instruction
boundaries and makes no assumption that the two CPUs stop atomically.

The emulator enters fault handlers with the current stack pointer.
It does not simulate the interrupt controller, exception stacking,
preemption priorities or exception return. Either core can signal a stall
after eight scheduled observations without progress. This budget has no
wall-clock interpretation and cannot prove that physical DMA would stop
when a processor stalls.

### Coordinated pause under load

The [stream test](tests/check_stream.py) uses the reset guests, their
mapped DMA and USB interrupt handlers and four staging slots. It separates
three outcomes.

- **One unstable copy.** The coordinator changes the DMA cursor at four
  points in the copy while USB owns the preceding block. In 16 trials
  the affected draft stays unpublished. The next valid block has the
  expected sequence gap and exact sample bytes. No restart is needed.
- **Controlled pause.** M0APP requests a pause with a transfer in flight,
  sometimes during the next copy. M4 finishes pending work and freezes
  capture. M0APP drains all published blocks in order. Restart requires
  matching USB receipts, all 16 host returns and two idle observations.
  M4 advances the stream number while DMA stays disabled. M0APP checks
  the queue again and confirms readiness. M4 then enables capture and
  discards two warm-up halves. Across 16 restarts the test checks 42
  delivered blocks, alternating format and varying the backlog from
  one to four slots. A pause introduces a sampling gap.
- **Uncertain ownership or lost readiness.** In 62 cases both guests
  stop without reclaiming an ambiguous transfer. Cases include a stale
  queued sequence, a short transfer, a reactivated descriptor, a missing
  host callback, clock loss and peer failure during DMA enable. Seven
  polls without progress still allow a valid handoff. The eighth fails
  the observing core. Late events cannot revive the trial.

The coordinator schedules the polls and supplies clock state and one
final return per host slot per stream. Actual host resubmission is a
separate [serialized model](tests/test_host.c). The guest code cannot
observe physical clock loss, prove controller quiescence or run a USB
flush. The linked preview has no automatic restart.

### When both cores stop

The [watchdog drill](tests/check_watchdog.py) suspends both emulated
cores during startup or with a USB completion pending in raw or packed
mode. An independent scheduler waits four synthetic ticks. Only a new
retirement count for the current run counts as progress. Several blocks
may complete between observations. The check accepts forward movement
across counter rollover and rejects backwards or ambiguous jumps of half
the counter range. It also checks readiness, queue depth, DMA status and
the original handshake. No guest instruction or cleanup is required for
expiry. Missing, short or inaccessible guest reads count as missed ticks.
The scheduler stops both guests and requires fresh evidence before
attempting to transfer control to a replacement observer. Losing that
handoff requires manual recovery in the model, even if the previous
observer remains reachable. The scheduler retains a 12-byte record of
phase, run and delivery count outside the guests.

A timeout alone cannot identify clock loss. Given a separate simulated
observation of that cause, the supervisor permits at most one internal
reference attempt after full detach and a fresh independent stock check.
The new run starts from blank instruction banks. A second stall stops
that run. A new supervisor cannot grant it another automatic restart.
A missing or stale
record, unexplained timeout, stale readback or unavailable internal
reference prevents further attempts. A lost reader spends its observation
ID. An interrupted clock check detaches the new guests before returning
the error. The negative clock control starts
with staged code to exercise the M4 readiness timeout.

The test exercises clock choice separately through the extracted M4
helper. The guest profile remains internal-only. No actual watchdog
is configured. The ticks have no duration in seconds. The model
cannot establish that the oscillator would keep running, that a reset
would retain the reason, or that USB could recover on a physical R2.

### Returning to stock in simulation

The [return check](return_check.py) retains a simulated stock baseline
outside both guests before starting. It blocks another trial until it sees
all four subsequent observations in order.

1. With normal USB absent, an independent simulated read matches the board,
   serial, full firmware sector and separate calibration record.
2. A power-off observation separates that read from the next startup.
3. A cold start identifies the original stock image and receiver.
4. Two new 4,096-sample blocks match their run, boot, block and position
   markers. They repeat every eight samples so an old payload with new
   headers cannot pass.

Each simulated read carries its own phase number and reader identity.
An earlier USB read cannot stand in for the separate offline check. An
interrupted collector can resume from the latest checkpoint held by a
separate in-memory observer. The observer retains at most five events,
including the baseline. Resuming retires the previous collector. A missing
checkpoint or a checkpoint from another trial cannot advance recovery.

For a trial with emulated CPUs, the observer requires confirmed detachment
before accepting any return phase. If a current receipt contradicts the
baseline, submitting clean data under the same ID cannot clear the hold.
This includes a duplicate or early receipt and a contradiction later in
a batch of up to four observations, even after a stale first row. A clean
duplicate cannot advance the sequence. The detach witness cannot run
a second completion inside the first one.

An independent check must repeat all four phases under a fresh ID. A
failed or abandoned check consumes that ID. A late answer for an expired
ID cannot consume the active check. Changing the observer preserves
the hold and cancels any incomplete check. This procedure verifies simulated
evidence only. It never attempts to repair a sector or rewrite calibration.

The [Linux process test](tests/test_return_process.py) interrupts a child
collector at four points in each of the five phases. It stops before the
report, halfway through it, after the parent accepts it or after the
collector receives confirmation. Only one child runs at a time, with one
bounded report and a five-second deadline. The parent keeps the checkpoint.

### If the observer itself stops

For emulated guests, the supervisor retains an independent in-memory
inventory before loading. This binds the original stock baseline and
highest issued ID to the detach check for that pair of CPUs. A takeover
revokes the previous observer, cancels its outstanding collection and
discards all partial evidence. It checks detachment before issuing a
fresh collection ID and again before accepting all four observations.
Successful recovery retires that inventory. It cannot take over another
run. The [unload test](tests/check_reload.py) interrupts every unmap in
both formats, with either a preserved checkpoint or a lost observer.
The last unmap can succeed while its acknowledgement is missing.
That case remains unresolved until detach is confirmed.

A separate Linux drill terminates the process holding the checkpoint
after each of the five phases. The test parent models a separate inventory
that retained only the original stock observation, the unresolved run ID
and the highest observation ID issued. If any of these is missing, recovery
stays unresolved. A replacement cannot invent a new baseline.

The inventory reserves a fresh ID before starting a replacement. The
replacement must supply all four observations again under that ID. The
test loses the first replacement after zero through four observations,
including a crash after a complete report reached the parent. A later
replacement starts from the independent read every time. Only a clean exit
with all four matching observations can clear the simulated hold.
The inventory test also substitutes an old reader receipt or an old
sample block into a fresh batch from a process that exited successfully.
Both substitutions consume the reservation and leave recovery pending.

Each attempt uses one process, a five-second deadline and one fixed-size
batch of at most 213,322 bytes. A timeout, extra byte, short read or invalid
report spends that ID. A delayed result cannot satisfy the next attempt.
The ID cannot wrap. These checks assume one trusted inventory survives.
They do not test storage durability, a host reboot or physical power loss.

These observations are synthetic fixtures. Their markers check consistency
and cannot authenticate an external report. The test cannot restore a radio,
demonstrate power loss or recover a lost inventory. Missing evidence
leaves the trial unresolved. See the [negative cases](tests/test_return_check.py).

### If the inventory process also stops

The [Linux inventory test](tests/test_inventory.py) interrupts one writer
halfway through a temporary file, after file sync, after rename, after
directory sync and after acknowledgement. The test parent retains the
pending run, highest reserved ID and an eight-byte acknowledgement
independently. It allows one child at a time, a five-second wait and
two bounded files containing synthetic observations.

A complete local file can be too old, or newer than the last acknowledged
reservation. Either case blocks recovery. A staging file, missing receipt,
unreadable baseline or delayed report also leaves the hold in place.
After two acknowledged restarts a replacement still needs a fresh ID
and all four return observations. These process exits cannot establish
power-loss durability. If every copy rolls back together, the test has no
independent evidence to establish freshness.

## Why loading bytes into RAM is insufficient

- **Boot mode.** The [R2 board diagram](https://airspy.com/downloads/AirSpy_NOS_R2_PinAssignment.jpg)
  shows a physical selection between serial flash and USB boot. The chip's
  ROM can accept a program over USB. The [upstream DFU script](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/airspy_rom_to_ram/dfuprog_airspy/dfuprog_airspy.bat#L2-L5)
  loads a programmer into RAM that then **writes persistent flash**.
- **Reset.** The linked preview inherits [M4 startup](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/libopencm3/lib/lpc43xx/m4/vector_chipset.c#L76-L92).
  Before `main`, it remaps address zero to flash at `0x80000000`, copies
  code into RAM at `0x10000000` and remaps again. A RAM launch could
  execute stock bytes or fault before USB appears.
- **Configuration.** [Clock setup](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L415-L470)
  reads configuration at image-specific flash offsets and a separate
  correction at `0x80020000`. With stock flash and a different RAM build,
  even a successful read could return the wrong table. An RX request
  check runs too late to protect startup.

## Linked preview startup

The [linked preview test](tests/check_startup.py) executes the experimental
16 KiB build against synthetic flash and registers. It checks both remap
requests and the SRAM copy while keeping the address-zero alias fixed.
Once M4 reaches its event wait, the emulator starts M0APP from the copied
image and a snapshot of shared memory. It records the bias latch clear
before output enable, the two possible Si5351 programming sequences, the
serial flash commands and the USB controller run bit. The test covers
neither physical pin levels nor host enumeration.

Two starts exercise the crystal and external reference. For each of
22 startup waits, the test then supplies the response on the last
permitted poll and withholds it in a separate run. The [guards](rx_boot.h)
use iteration limits. Board-specific deadlines still require measurement.

| Startup operation | Limit | Cases with a delayed response |
| --- | ---: | ---: |
| Low-speed PLL1 lock and USB PLL unlock and lock | 65,536 polls each | 3 |
| DMA enable, ADC reset and two status clears | 4,096 polls each | 4 |
| M0SUB halt, M0APP halt and M0APP release | 4,096 polls each | 3 |
| USB peripheral and controller reset, plus prime and flush for all endpoints, control OUT and control IN | 4,096 polls each | 8 |
| [Flash identification](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/w25q80bv.c#L89-L100) | 3 attempts | 1 |
| Serial flash transmit, busy and receive flags | 4,096 polls per flag per byte | 3 |

Four bad probe replies and thirteen changes to the pinned NOS configuration
add 17 failure cases. The CRC covers the object before pointer fixups.
It cannot establish board identity.

At eight I²C0 transaction boundaries the emulator delays the interrupt
flag to the last of 10,000 polls, withholds it, or supplies the wrong
LPC master state. The last two cases request a controller disable and
stop before using stale data. The tuner uses a separate bus.

The four existing Si5351 status reads reject SYS_INIT. At the second
read, CLKIN loss selects the internal 25 MHz TCXO. A missing XTAL input
then stops startup. The two later reads check for loss of the selected
source. After settling, the crystal path checks PLL B and the external
path checks both A and B. Twelve failure cases and four controls exercise
these decisions. See register 0 in [AN619](https://www.skyworksinc.com/-/media/SkyWorks/SL/documents/public/application-notes/AN619.pdf)
and section 6.6 of the [Si5351 data sheet](https://www.skyworksinc.com/-/media/Skyworks/SL/documents/public/data-sheets/Si5351-B.pdf).
The register 9 probe and initial writes precede the first status read.
There is no extra bus traffic or continuous monitoring. The simulation
cannot verify the external signal frequency or the state before that read.

Across all 103 cases, 36 reach controller start and 67 park the affected
core with interrupts masked and a reason in its own `r2_boot_fault`.
The tests check that a failed DMA enable is cleared, a failed M0APP release
is withdrawn and flash chip select is released even if the last byte
stalls. Neither a reset request nor an absent reply proves the other core
is physically stopped. After startup the shared routines retain their
existing live waits. A streaming timeout needs coordinated shutdown of
both cores and the host. These tests do not establish that behavior.

A volatile receiver needs finite waits, a safe source of configuration,
calibration and identity, and an error path independent of those reads.
Review [NXP reset errata RESET.1–3](https://cache.nxp.com/docs/en/errata/ES_LPC43X0.pdf#page=32)
for the chip revision and operating mode. A software reset alone cannot
guarantee return to stock.

## Evidence required before considering a trial

1. **Prove which bytes run.** Reproduce both cores from pinned inputs.
   Trace reset, vectors, address aliases, M0 handoff and fault paths.
   Verify the running images and configuration against those builds.
   A source revision or USB version string cannot identify unknown bytes
   already installed on a particular radio.
2. **Prove persistence is excluded.** Audit the entire path from ROM handoff,
   including [serial-number fallback](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/rom_iap.c#L69-L104),
   pin changes, SPI transactions, debug paths and host requests. The
   [forbidden-symbol checks](build.py) catch known functions only. Require
   evidence against flash or calibration writes, bias activation and
   changes to the external reference even on interrupted startup.
3. **Establish independent recovery on a matching spare.** Require
   [vendor confirmation](https://airspy.com/contact/) for the board revision
   and a demonstrated way back with normal USB absent. The ROM USB ID is
   shared and the application NOS family includes R0 and R2. Neither alone
   identifies a receiver. The [legacy recovery notes](https://github.com/airspy/airspyone_firmware/wiki/Linux-how-to-flash-airspy-firmware)
   describe manual intervention. The preview disables flash commands.
   A host cannot switch the board selector or guarantee automatic rollback.
4. **Verify return to stock.** Require a normal cold boot with the original
   serial, independently verified 65,536-byte firmware sector, unchanged
   12-byte calibration record and working reception. A USB reconnect
   alone proves none of these. Preserve the backup and stop on any
   uncertainty. The [recovery simulations](tests/test_rescue.py) cannot
   authorise a retry or restore a device.
