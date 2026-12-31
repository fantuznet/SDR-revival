# Community firmware for the Airspy R2

Airspy's last release for the R2 is rc10-6 of 2020. We found two people who published firmware
of their own. This page says what each one does and what can be learned from it.

**SDR box installs neither.** `sdrbox firmware` takes the official image only
([firmware.md](firmware.md)). Everything here was read in the source and the notes of the
authors on 2026-12-30. Nobody of this project has built, installed or measured either one, and
the numbers are the authors' own.

| | [cnuwer/airspy-r2-firmware-patches](https://github.com/cnuwer/airspy-r2-firmware-patches) | [Pull request 27](https://github.com/airspy/airspyone_firmware/pull/27) to Airspy's firmware |
| --- | --- | --- |
| Read at | v1.1.0, 13 patches | `c0da065`, not merged |
| Aim | No lost samples, the same data format | New functions, and a changed host library |
| Buffer for pauses of the computer | 128 KiB | 176 KiB |
| Watchdog | yes, tried on a radio | yes |
| Counters of lost data | yes, read by its own tool | in an optional header on each block |
| Position and time of each block | no | sample number, and time from a PPS input |
| Reported use | three radios, two of them aircraft stations, about 300 million blocks each in 17 hours with none lost | more than 24 hours without a gap at 10 and 12 MS/s |

Our own [review of pull request 27](receiver-performance.md#why-the-existing-community-branch-needs-more-work)
says what speaks against using it now.

## What the stock firmware loses

The author of the patches stopped the computer's reading 50 times for a moment, at 10 MS/s I/Q,
and counted the damaged blocks. One block is about 0.2 ms.

| Pause | Stock, 16 bit | Stock, packed |
| --- | --- | --- |
| 0.3 ms | 567 corrupted | 34 lost, 250 corrupted |
| 1 ms | 100 lost, 473 corrupted | 207 lost, 270 corrupted |

"Stock" is the stock way of streaming, with the counters and the watchdog added. Stock itself says
nothing about a loss. With the 128 KiB buffer there was no loss up to 1.5 ms at 16 bit and 2.5 ms
packed. Without such pauses both decoded aircraft equally well. So a computer that reads in time
matters more than the firmware: a [port of its own](hardware.md#two-airspys-on-one-computer) for
each radio, and 2.5 MS/s where that is wide enough.

## What it means for our lab

The [R2 lab](../firmware/airspy-r2/README.md) runs in an emulator only. The patches show three
things that an emulator cannot:

- **Memory banks.** A layout with the converter's DMA descriptors in the memory bank that USB
  reads lost samples on a real radio. The 32 and 48 KiB [lab candidates](../firmware/airspy-r2/README.md)
  now keep their simulated descriptors in a separate bank. The emulator checks placement and
  corruption. Hardware timing remains open in [issue 583](https://github.com/fantuznet/SDR-revival/issues/583).
- **Reset flags.** After a watchdog reset the chip's own flags say nothing. The reason has to
  be kept in RAM.
- **Overload.** The tuner reaches its limit before the converter does, so the converter's
  overload flags stay off.

A watchdog could also free a radio that stands still
[because its 10 MHz went away](clock-reference.md#when-the-10-mhz-goes-away).
The [simulation](../firmware/airspy-r2/NO_FLASH.md#when-both-cores-stop)
tests a single recovery attempt. Physical reset and recovery after clock
loss remain unverified in [issue 584](https://github.com/fantuznet/SDR-revival/issues/584).

## Before anybody installs one

A radio with a broken firmware may not come back on USB. The way back goes through the
case and a jumper, and has not been tried here
([what has to be shown first](receiver-performance.md#rollback-rehearsal-required-before-a-candidate-trial),
issues [536](https://github.com/fantuznet/SDR-revival/issues/536) and
[541](https://github.com/fantuznet/SDR-revival/issues/541)). Keep an only R2 on the stock firmware.
