# Airspy R2 lab 0.1.0-alpha.1

**Source preview for review and simulation only. Keep stock firmware installed.**
There is no loader or installation procedure. The version belongs to this
experiment alone. SDR box releases and the stock updater remain independent.

The [Airspy One source](https://github.com/airspy/airspyone_firmware/tree/400818502ffe782d81d561122f3e4b73390564d7)
uses a single descriptor for USB bulk IN. A queued block can wait indefinitely
for a slot. An error at completion can also stall the CPU. The preview changes
both paths on endpoint `0x81`. Busy submissions count the observation and
skip it. A short or errored inactive transfer stops further submission until
reset. A prefix may already have reached the host. Replaying that block
could duplicate samples.

The link check downloads a digest-pinned source archive, applies the overlay
in an empty scratch directory and inspects the resulting ARM images. The
experiment removes the flash erase and programming routines, restricts
vendor commands and refuses bias power enablement. The shared NOS hardware
type cannot distinguish R2 from R0. Mini and HF+ are outside the experiment.

## Test on Linux

Install a host C compiler, make, python3-yaml, gcc-arm-none-eabi,
binutils-arm-none-eabi and libnewlib-arm-none-eabi. From this directory run

```sh
work=$(mktemp -d)
cc -std=c11 -O2 -Wall -Wextra -Werror -Wpedantic tests/test_rx.c -o "$work/check"
"$work/check"
python3 build.py "$work/arm"
```

Treat all linked files as temporary compiler outputs. The controller, DMA,
antenna, USB enumeration, actual clock lock, RF quality and independent
recovery remain unqualified. See [issue 536](https://github.com/fantuznet/SDR-revival/issues/536)
for the physical acceptance criteria.

## Licence

This source preview is distributed under [GPL-3.0-or-later](COPYING).
The receive path adapts Airspy's GPL-2.0-or-later USB queue by Jared Boone,
Ben Gamari and Benjamin Vernoux. The separate upstream download retains
its original notices, including those of libopencm3.
