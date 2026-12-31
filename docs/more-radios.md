# More radio models

Which receivers SDR box drives, which could come next, and what each of them needs. Checked in
December 2026.

## Ready

| Radio | How far |
| --- | --- |
| RTL-SDR (Blog V3, NooElec), Airspy R2, HackRF One, bladeRF x115 | in the reference box, [records](support-levels.md) |
| RTL-SDR Blog V4 | short wave from 500 kHz too; not tried on a real one ([#573](https://github.com/fantuznet/SDR-revival/issues/573)) |
| Airspy Mini | as the R2, at 3 and 6 MS/s |
| [Airspy HF+](airspy-hf.md) | not tried on a real one ([#563](https://github.com/fantuznet/SDR-revival/issues/563)) |
| [SDRplay RSP](sdrplay.md) | you install SDRplay's own program first; not tried on a real one ([#572](https://github.com/fantuznet/SDR-revival/issues/572)) |
| HackRF Pro | from 100 kHz, with `libhackrf` 2026.01.1 or later; not tried on a real one ([#574](https://github.com/fantuznet/SDR-revival/issues/574)) |

## Not yet

In the order in which they would be built. The more people have one, the better its free driver
and the less work it is, the higher it stands.

| Radio | For | Against | What is missing |
| --- | --- | --- | --- |
| [ADALM-Pluto](https://wiki.analog.com/university/tools/pluto) | 325 MHz to 3.8 GHz, 12 bit; a free driver | nothing below 325 MHz: no short wave, 2 m, airband or satellites at 137 MHz. USB 2 carries a small part of its 61 MS/s | driver component, rates, gain, transmit guard ([#575](https://github.com/fantuznet/SDR-revival/issues/575)) |
| [LimeSDR Mini 2.0](https://crowdsupply.com/lime-micro/limesdr-mini-2) | 10 MHz to 3.5 GHz, 12 bit, 30.72 MS/s; its driver is a package in Debian and Ubuntu | 399 dollars; needs USB 3 | gain, antenna choice, transmit guard ([#575](https://github.com/fantuznet/SDR-revival/issues/575)) |
| RX888 | samples all of short wave at once | its [driver code has a poor record](https://www.rtl-sdr.com/highlighting-major-software-issues-with-the-rx888-sdr/), there is no package, and it needs USB 3 and much of a processor | more than a driver: SDR box reads one slice per radio, and this one makes sense only with many at a time |
| Copies of the SDRplay RSP1 (Msi.SDR) | cheap; the free driver `soapysdr-module-mirisdr` is a package | nobody here has compared it with SDRplay's own | rates and gain of that driver |
| FunCube Dongle | made for satellites | 192 kHz wide, a sound card to the computer | a source that reads a sound card |

A radio that can transmit is not offered before the [transmit guard](transmit.md) knows it.

SoapySDR may already open one of these. `sdrdsp devices --extra-driver lime` lists it, and no
more: the rates, gain steps and limits in SDR box are written for each model by hand, because a
wrong rate goes unnoticed and puts every signal at a wrong frequency.

## Radios over the network

| Kind | State |
| --- | --- |
| Another SDR box, or a Raspberry Pi with its image | works: [lend its radios](raspberry-pi.md#using-the-pis-radios-from-the-main-box), or pair it on the [Fleet page](fleet.md) |
| `rtl_tcp`, [SpyServer](https://github.com/pothosware/SoapySpyServer) | not supported. On your own computers SoapyRemote does the same for every radio |
| KiwiSDR | not supported. It sends narrow channels, not the band that the decoders need |

## Which one to buy

| You want | Take |
| --- | --- |
| Short wave | Airspy HF+ Discovery |
| Short wave and everything up to 2 GHz with one radio | SDRplay RSP1B or RSPdx-R2, if a closed driver is fine with you. Otherwise an RTL-SDR Blog V4 |
| One more station for little money | RTL-SDR Blog V4 |
| A wide view between 24 MHz and 1.7 GHz | Airspy R2 |
| Transmit | the HackRF or bladeRF that SDR box knows already |
