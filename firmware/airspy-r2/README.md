# Airspy R2 lab 0.1.0-alpha.2

**Source preview for simulation and review only. Keep stock firmware installed.**
This experiment is versioned separately from SDR box. The archive contains
source, tests and the licence. It has no installer, loader or device image.
The stock updater continues to accept only approved vendor releases.

## Changes in this preview

The [pinned Airspy One code](https://github.com/airspy/airspyone_firmware/tree/400818502ffe782d81d561122f3e4b73390564d7)
has a single USB bulk IN descriptor. A producer can wait indefinitely for
its slot. A transfer error during completion can also stall the CPU.

- The M0 checks endpoint `0x81` once per observed block. It skips busy
  submissions and returns from a completion interrupt if the descriptor
  is still active. A memory barrier orders queue updates before priming USB.
- A short or errored inactive transfer latches a fault. The host may
  already have received a prefix. Replaying that block could duplicate
  samples. Observed overlap with an active transfer or a software flush
  without confirmed completion also stops further submissions.
- `r2_diag` retains the first fault, fault token where available, and
  submission, successful completion and busy counters for a debugger.
  Clearing the fault requires a fresh M0 boot. A stream restart or USB bus
  reset leaves it latched. There is no user-facing fault report yet.
- The M4 retains four existing Si5351 status observations in
  `si5351c_read`. The second read records only the CLKIN loss bit.
  As in stock firmware, that bit selects either the crystal with any valid
  stored correction or the external reference without that correction.
  Later status changes leave the choice in place. These readings cannot
  prove that the input is 10 MHz, that the PLL locked or that the GPSDO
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
Any ambiguous write leaves a pending flag. Only an independently approved
recovery can clear it.

The tests cover 3,126 power and USB cuts across three transitions and 521
power cuts during the recovery drill. They exercise half-page and whole-page
boundaries. No USB transport or device programming code runs. A trusted
inventory, durable backup, persistent pending flag and independent recovery
channel are simulated assumptions. [Issue 541](https://github.com/fantuznet/SDR-revival/issues/541)
tracks the evidence required for actual updates.

## Reproduce on Linux

Install a host C compiler, make, python3-yaml, gcc-arm-none-eabi,
binutils-arm-none-eabi and libnewlib-arm-none-eabi. Run as a regular user.
The native and maintenance tests work offline. The cross-link needs the upstream download.

```sh
work=$(mktemp -d)
python3 -B tests/check_build.py
python3 -B tests/test_maintenance.py
cc -std=c11 -O2 -Wall -Wextra -Werror -Wpedantic tests/test_rx.c -o "$work/check"
"$work/check"
python3 -B build.py "$work/arm"
python3 -B tests/check_source.py "$work/arm/source"
```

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
| ARM cross-link | Vector addresses, reset handlers, image size budgets, required and forbidden symbols, labelled M0 embedded in M4. The separate M0s links but stays halted by upstream design |
| M4 clock replay | 4,096 combinations of status, reference changes and calibration validity using the staged selection code with simulated reads |
| M0 control replay | All 65,536 bias index values and all receiver-mode values across five hardware IDs using the staged handlers |

## Limits and next tests

Treat all linked files as temporary compiler outputs. Link checks cannot
prove there are no persistent writes. The calibration still depends on
mapped flash. A build named `rom_to_ram` provides no guarantee of safe RAM
boot or independent recovery.

The ADC can overwrite samples in the 32 KiB ring before USB finishes reading
them. The busy counter counts observed offsets modulo 2³². A complete ring
turn can go undetected. Overlap detection cannot retract bytes already sent.
An indefinitely active transfer can prevent progress. Stock reset, flush
and control paths still have waits. The simulation does not reproduce DMA
arbitration, USB enumeration or real oscillator behaviour.

Next, add generation numbers to a simulated ADC and replay tagged sample
blocks across USB delays, host cancellation, rate changes and resets.
Compare the captured bytes with stock for missing, repeated and mixed
blocks. Verify controller flush acknowledgement before attempting any
restart. Test clock startup with recorded status traces and verify that
the crystal correction stays confined to the internal reference.

[Issue 536](https://github.com/fantuznet/SDR-revival/issues/536) tracks the
independent rollback drill and matched stock comparisons required before an
installable candidate. No reception, speed or recovery improvement has been
demonstrated on hardware.

## Licence

This preview is distributed under [GPL-3.0-or-later](COPYING). The receive
path adapts Airspy's GPL-2.0-or-later USB queue by Jared Boone, Ben Gamari
and Benjamin Vernoux. The separate upstream download retains its original
notices, including those of libopencm3.
