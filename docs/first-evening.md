# Your first evening with the box

Seven things to do in one evening, in an order that works. Each one stands alone: leave
out what you have no radio or antenna for.

It follows what was done on real radios on 26 December 2026: a PC with Debian 13, an
Airspy R2 and a HackRF One, and a second PC with Windows 11 and an RTL-SDR. The lines that
begin with **That day** say what came out there. Yours will differ with the antenna and
the place.

You need a box that is [installed](install.md) and has passed the
[check of each radio](bringup.md), or a Windows PC with the [setup program](windows.md#install).
The [Guide page](guide.md) of the dashboard leads through most of this on the box itself.

| Step | Takes | Radio and antenna |
| --- | --- | --- |
| [1. Update the box](#1-update-the-box) | 15 minutes | none |
| [2. No more waiting between bands](#2-no-more-waiting-between-bands) | 5 minutes | Airspy with OpenWebRX+ |
| [3. Find out what the antenna hears](#3-find-out-what-the-antenna-hears) | 30 minutes | any |
| [4. Watch DMR and TETRA networks](#4-watch-dmr-and-tetra-networks) | an hour, by itself | any for 400 to 470 MHz |
| [5. Let the satellites come](#5-let-the-satellites-come) | 10 minutes, then by itself | an outdoor antenna for 137 or 435 MHz |
| [6. Put two boxes on one page](#6-put-two-boxes-on-one-page) | 10 minutes | none |
| [7. Aircraft on a Windows PC](#7-aircraft-on-a-windows-pc) | 15 minutes | RTL-SDR, an antenna for 1090 MHz |

Nothing on this page transmits.

## 1. Update the box

Take the newest [release](https://github.com/fantuznet/sdr-revival/releases) and follow
[Update to the next stable release](install.md#update-to-the-next-stable-release). In short:

```bash
cd ~/sdr-box
SDRBOX_RELEASE=vX.Y.Z                       # the number of the newest one
git fetch --depth 1 origin tag "$SDRBOX_RELEASE"
git switch --detach "$SDRBOX_RELEASE"
sudo ./scripts/01-install.sh --with-debs
./scripts/01-install.sh --check --with-debs # every line OK
```

Your stations, settings and messages stay. Then open the dashboard on port 8080: every
radio should be on the **Overview**. If one is missing, look in
[Troubleshooting](troubleshooting.md#a-radio-is-not-found) before you go on.

## 2. No more waiting between bands

Only for an Airspy that OpenWebRX+ uses. A change to a band with another sample rate stops
it for some 6 seconds. One rate for all bands avoids that. In `/etc/sdrbox/stations.yaml`,
on the Airspy's station:

```yaml
stations:
  wide: {device: airspy, run: openwebrx, profiles: [all], one_rate: true}
```

```bash
sudo systemctl restart sdrbox
```

Change the band a few times in OpenWebRX+: the new picture comes at once.

**That day:** 0.3 to 0.4 seconds in each of ten changes. It costs processor time:
14 % of a PC from 2012 on 2 m, instead of 6 %. The
[measurements](openwebrx-devices.md#an-airspy-that-stops-for-6-seconds-between-bands) say
when it is not worth it.

## 3. Find out what the antenna hears

Do this before you blame a decoder. In **Spectrum & RF → Antenna survey**, press **New
survey**, choose *only a noise check* for a free radio and tick the bands you care about
under **Bands for the noise check** ([how it works](antenna-survey.md#bands-for-the-noise-check)).
Then look at each band in **Live spectrum**, on the same page:

- **FM radio and DAB+** should be full of strong signals. If they are not, look at the
  cable and the plug first.
- **Bands that stay empty** while others are full: the antenna is not made for them, or
  nothing is on the air there.
- **A signal that gets weaker when you turn the amplifier on** is a broken amplifier, not a
  bad antenna ([Troubleshooting](troubleshooting.md#a-hackrf-hears-less-with-its-amplifier-on)).
- **A line that never moves or stops**: **Station check-up** on the System page says whether
  it comes in through the antenna or from the radio itself, and whether a 10 MHz clock leaks
  ([checkup.md](checkup.md)). It is new in 0.25.0 and was not tried on a real radio yet.

Then press **Tune now** in **Gain & sensitivity** for the bands you will use
([gain.md](gain.md)).

**That day:** the radios were measured on 17 bands from 27 to 1090 MHz, with a script of
its own in place of the panel. The HackRF turned out to have a broken receive amplifier
([#428](https://github.com/fantuznet/sdr-revival/issues/428)). With the amplifier off it
hears as well as before, so such a fault is easy to miss.

## 4. Watch DMR and TETRA networks

On the **Decoders** page open **Networks across radios**, tick the radios and the bands
`tetra-420` and `dmr-70cm`, and press **Show the plan**. It says what each radio would do.
Then press **Start** and leave it alone for an hour.

The panel fills with networks, their cells and channels. It shows what networks say about
themselves and no voice. What a network is and what you may listen to is in
[network-watch.md](network-watch.md), [tetra.md](tetra.md) and [dmr.md](dmr.md). The band
`tetrapol-390` (Polycom, INPT) is for those who may: read [tetrapol.md](tetrapol.md) first.

**That day:** five TETRA networks within the first minute with two radios, and one DMR
network whose sites came one after the other, six in the end. Whether a found channel
number is right could not be checked against the network's own plan
([#416](https://github.com/fantuznet/sdr-revival/issues/416)).

## 5. Let the satellites come

The box records a pass by itself, decodes it and gives the radio back. It needs your
`location:` and an outdoor antenna with a view of the sky. Both parts are in
[examples/stations.yaml](../sdrbox/examples/stations.yaml): keep a copy of your own file,
then add what is missing.

```bash
sudo cp /etc/sdrbox/stations.yaml /etc/sdrbox/stations.yaml.before
sudo sdrbox extras install more-decoders    # SatDump, for the weather pictures
sudoedit /etc/sdrbox/stations.yaml
sudo systemctl restart sdrbox
sdrbox schedule list                        # the next passes
sdrbox satplan                              # the best amateur satellites, with reasons
```

- **Weather pictures** at 137.9 MHz: the station `meteor` and the schedule `meteor-passes`
  ([satellite-pictures.md](satellite-pictures.md)).
- **Amateur satellites and the ISS** at 435 to 438 MHz: the station `amsat` and the
  schedule `amateur-satellites` with `enabled: true`
  ([amateur-satellites.md](amateur-satellites.md)).

The results stand on the **Decoders** page, under **Satellite pictures**, some minutes
after a pass.

**That day:** Meteor-M2-4, straight overhead, gave 19 pictures without a click.
Meteor-M2-3 flew just as high and gave none: it is much weaker
([why](troubleshooting.md#a-satellite-gives-no-picture)). Three passes of amateur satellites
were recorded, and the box knew the satellites by their
[Doppler shift](amateur-satellites.md#the-doppler-shift). All were too weak to read. In the
night after it the box read the Morse of ARICA-2 and CO-65 by itself, and pieces of CO-66.
A picture or packets from one are still to come
([#422](https://github.com/fantuznet/sdr-revival/issues/422)).

## 6. Put two boxes on one page

On the box that is to be watched:

```bash
sudo sdrbox fleet share --messages    # prints a pairing code
```

On the one you sit at (without `sudo` on Windows):

```bash
sudo sdrbox fleet join                # asks for the code
```

A few seconds later both boxes are on the **Fleet** page. With `--control` as well you may
start and stop the other box's stations from here. The code is like a password: give it to
nobody else. [fleet.md](fleet.md#who-trusts-whom) says who may do what.

**That day:** a Windows PC and a Debian PC were paired at the first try, and a week of
messages, 17,037 of them, came over in 9.5 minutes. A Raspberry Pi was not tried yet
([#349](https://github.com/fantuznet/sdr-revival/issues/349)).

## 7. Aircraft on a Windows PC

1. Install sdrbox with the [setup program](windows.md#install), plug the RTL-SDR in and
   leave **Set up the radio drivers** ticked.
2. In the dashboard press **Find radios**, then **Start** at the aircraft station.
3. Open the **Map**.

Then find the best place for the antenna, with the layer **Missed aircraft (online data)** of
the map. **Compare 10 min** shows which aircraft in the air the antenna does not hear, and on
which side. It asks adsb.fi and gives your place to about 10 km. **Antenna meter** says how
many dB a new place gains or loses, without the internet
([adsb.md](adsb.md#what-the-antenna-misses)).

**That day:** the antenna heard 64 of the 157 aircraft in its sight in an hour. At a second
place on the same site a transmitter on the ground came in 15 dB over the noise instead of
6 to 7, and 60 times a minute instead of at most 25
([#426](https://github.com/fantuznet/sdr-revival/issues/426)). A GPS clock near the antenna
disturbed the band until its cable was off
([Troubleshooting](troubleshooting.md#a-steady-signal-near-1090-mhz)).

## What next

- Something did not work: [Troubleshooting](troubleshooting.md).
- You saw something work that nobody had tried on a real radio: note it in **Guide →
  Field tests**. [field-tests.md](field-tests.md) lists what is still open.
- A goal at a time, with the box telling you what is done: the [Guide page](guide.md).
