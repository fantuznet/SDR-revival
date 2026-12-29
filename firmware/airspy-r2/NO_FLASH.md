# What would make a volatile Airspy R2 trial credible?

**Keep the only receiver on stock firmware.** The [SRAM test](tests/check_ram.py)
runs selected M4 and M0 routines in an emulator. It starts at `lab_init`
with boot ROM, flash and peripheral registers unmapped. It exercises the
queue without booting a receiver. This lab provides no device loader.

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

The linked startup can also wait indefinitely for
[the USB PLL](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/airspy_core.c#L556-L567)
or [a recognised flash ID](https://github.com/airspy/airspyone_firmware/blob/400818502ffe782d81d561122f3e4b73390564d7/common/w25q80bv.c#L89-L100).
A volatile receiver needs finite waits, a safe source of configuration,
calibration and identity, and an error path independent of those reads.
Review [NXP reset errata RESET.1–3](https://www.nxp.com/docs/en/errata/ES_LPC43X0.pdf#page=32)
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
