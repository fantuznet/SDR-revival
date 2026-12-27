# TETRAPOL networks (Polycom, INPT)

The box can tell which TETRAPOL cells are on the air around it, which channels they use
and how full those are. TETRAPOL is the radio system of the Swiss **Polycom** and the
French **INPT**, on 380 to 400 MHz. The reader is the box's own (`sdrdsp/tetrapol/`, numpy
only) and the sibling of the [TETRA](tetra.md) and [DMR](dmr.md) monitors. On the
dashboard it works inside [Networks across radios](network-watch.md).

> [!WARNING]
> These are networks of police, fire brigades and rescue services. The box reads only what
> a cell tells every radio, so that radios can find it. In Switzerland only public traffic
> is free to hear, and using or passing on anything else is an offence (Telecommunications
> Act, article 50). Other countries differ: see
> [what may be received](regions.md#what-may-be-received). Check the law where you are
> before you start, and do not publish lists of cells or channels.

It is off until somebody starts it, and its band is not among the default ones.

## What it reads, and what it never reads

| Read | From |
| --- | --- |
| Network: country code and network number | the message in which a cell names itself, every 2 seconds |
| Cell: base network, switch and base station number, location area, several transmitters on one channel or not, lowest useful level, connected to the network or on its own | the same message |
| Cells next door: the numbers of their control channels | a message to every radio |
| Channels that a cell keeps for data or for more signalling, by number | two messages to every radio |
| Channels handed out: the number of the channel that radios are sent to, its scrambling code, and how often | the messages that set up a call or a data channel |
| Whether those calls are marked as encrypted | the key number in the same messages: 0 means clear. Only "0 or not" is kept |
| Load | control channel: the share of signalling frames with a message in them. Traffic channel: the share of the time in which somebody has it |
| Frequency, level and scrambling code | the signal |

Never read: speech, messages, positions, and the numbers of radios and groups. Speech frames
are counted and dropped. The frames that call single radios are left out by their place in
the round. The address in a message that hands out a channel is stepped over, and so is the
kind of the call. That holds for clear calls too. There is **no decryption** in the
box and no way to give it a key. Tests check this: another address or other paging frames
change nothing in any result, and a speech frame gives back no bits.

The recorder for clear calls ([clear-traffic.md](clear-traffic.md)) does not know TETRAPOL. Its
[exception for skilled, licensed operators](clear-traffic.md#the-exception-for-skilled-licensed-operators)
changes nothing here: on these networks the box checks coverage and channels only.

## Watch it

On the **Decoders** page open **Networks across radios**, tick the radios and, under
**Bands to search**, **TETRAPOL 390-395 MHz**, and press **Start watching**. There is no
panel for TETRAPOL alone. The base stations send there. The radios answer
10 MHz lower, which the box does not watch. Two radios or more are better than one: a cell
says which channels it hands out only while a radio listens to it.

To see first what an antenna gets there, choose **TETRAPOL 390-395 MHz** as the band of the live
spectrum or in the noise check of the antenna survey (**Spectrum & RF** page). Both show levels only.

By hand, without the dashboard:

```sh
sdrbox netwatch plan --radio airspy --band tetrapol-390      # starts nothing
python3 -m sdrdsp netwatch airspy --slice tetrapol:391.2M --slice tetrapol:393.2M
```

The view names a cell by its three numbers, such as "cell 3-2-5". Until a neighbour cell is
heard itself, only the number of its control channel is known: "cell on channel 3465".

### In a recording

```sh
python3 -m sdrdsp tetrapol demo                  # self-test, no radio
python3 -m sdrdsp tetrapol bands                 # where to look
python3 -m sdrdsp record airspy 392.5M --rate 2.5M --seconds 5 --out /srv/sdr/tetrapol
python3 -m sdrdsp tetrapol scan /srv/sdr/tetrapol.sigmf-meta
python3 -m sdrdsp tetrapol decode /srv/sdr/tetrapol.sigmf-meta --freq 392.05M
```

Record at least 2.2 seconds, so that every cell names itself once. `sdrdsp tetrapol synth OUT`
writes a made-up carrier (SigMF), and with `--bits FILE` also its bits for `tetrapol_dump`.
A recording also holds everything the box does not read: keep it no longer than you need it.

| `kind` | What it is |
| --- | --- |
| `control` | A cell names itself here, or the signal was too short or too weak to tell |
| `traffic` | Speech, or a free channel: it repeats one frame all the time |
| `data` | Signalling or data without the name of a cell for more than 2 seconds: a channel that a cell keeps for data, a second control channel, or a data connection |

## Channel numbers

A cell names channels by number, and the published interface says that the frequency
behind a number depends on the network. TETRAPOL networks space their channels
evenly, so the box looks for the first channel and the step (10 or 12.5 kHz) with which most of
the numbers fall on a carrier that it hears. A channel handed out has to have the right
scrambling code too, and a cell next door has to belong to the same network. The rule counts
when at least three numbers fit and no other rule fits more than half as many. The view marks
such a frequency as "guessed from the grid".

In 40 made-up bands with 15 carriers of others, the rule came out wrong in none.
In most of them it was found. Without a rule a channel keeps its number and gets no frequency.

## How it works

```mermaid
flowchart LR
    iq["IQ<br/>15 kS/s and up"] --> ch["one FFT:<br/>shift, filter,<br/>64 kS/s"]
    ch --> dem["GMSK 8 kbit/s:<br/>timing, frequency"]
    dem --> grid["frames of 20 ms<br/>from their first 8 bits"]
    grid --> code["scrambling code:<br/>the one of 128 with<br/>the fewest errors"]
    code --> check["error correction,<br/>checksum"]
    check --> place["place in the<br/>round of 4 s"]
    place --> cell["cell, neighbours,<br/>channels, load"]
    place --> drop["calls to radios:<br/>dropped"]
```

* A channel at rest repeats one frame, so its first 8 bits are not the only pattern that
  comes back every 20 ms. The reader tries up to eight places and keeps the one that reads best.
  A repeated frame must also have next to no errors on average. Without that rule, one in
  three signals of other systems that repeat 160 bits was taken for TETRAPOL.
* A carrier that repeats 160 bits which are no known TETRAPOL frame is left out, with one
  exception: when a cell hands out its channel, it counts as heard and free.
* On made-up signals every frame is right down to 4 dB (energy per bit over noise), and
  95 of 100 at 3 dB.
* Only the UHF form of TETRAPOL is read. The one for 70 to 150 MHz is coded in another way.
* Frames of high rate data are not read either, so a channel that sends them is not found while
  it does.
* Budgets: 120 s of a recording for one carrier, 24 carriers per scan from 4 s, strongest
  first. Where a slice of a watch holds more, the 16 strongest are read in every block of 2.5 s,
  and the others take turns for the last 8 places.

## How far it is proven

**On made-up signals**, in the automatic tests: network, cell, neighbours, channels handed out,
their marks, load, and the way from the signal to the panel. TETRAPOL-kit's `tetrapol_dump`
reads the same made-up control and traffic channels in CI (`scripts/ci/tetrapol-reference.sh`) and
finds the same cell, neighbours and channels. It does not know the messages about a cell's own
data channels: those were compared with the source of sdrtrunk by hand.

**On real signals**, with an Airspy R2 in the night to 27 December 2026. In recordings of
4 seconds the reader read four of five carriers that the scan found, control channels with
network and cell among them. The rest were weak, or have a form that is not known yet. Then
`sdrdsp netwatch` ran live, twice for two minutes on two slices of 2.5 MHz. No samples were
lost, at the load of one core of a PC from 2012. From the output of each run the box worked
out the same rule for the channel numbers, for every network it heard. The best proof is this:
cells announced six channels that they keep for data, and on each of the six frequencies stood
a carrier with the announced scrambling code. No second decoder has read these signals.

In the same night the network watch ran from the dashboard for an hour, on the one Airspy. The
plan settled after three minutes and no samples were lost, at about three quarters of one core.
It heard 37 cells of two networks. On half of the 70 channel numbers that these named as cells
next door, a cell of the same network was heard. In 281 of 320 looks a channel that had just been
handed out was in use, and in 3165 of the 3793 other looks it was not.

That hour also showed three things to improve:

* Two channel numbers far outside the band were named once each, very likely in messages that
  were read wrong. Each got a slice of its own, which cost a third of the listening. Such a
  number now has to come twice.
* The busiest slice held more than the 24 carriers that a block has time for. The weaker ones
  take turns now. Both changes are tested with made-up signals and the numbers of that hour,
  not on the air yet.
* One strong channel was handed out three times with the scrambling code that was then heard on
  it, so it is TETRAPOL. But the reader read it in only 77 of 406 blocks. In recordings of the
  same night it repeated a frame that is none of the seven kinds in the published
  description, and stayed the same while the code of the channel changed. What it is for is not
  known. Since then such a carrier counts as heard when a cell hands out its channel.

Not tried yet: two radios that share the band, days of listening, a known list of cells to
compare with, and radios that talk directly to each other. What to check is in
[#461](https://github.com/fantuznet/SDR-revival/issues/461).

## Compared with other open-source projects

| Project | What it does | Difference |
| --- | --- | --- |
| [TETRAPOL-kit](https://github.com/TenGbps/tetrapol-kit) (C, GPL-2.0, last change 2021) | GNU Radio demodulator and a decoder that prints every message as text or JSON | Prints addresses and content, needs GNU Radio. The box's tests use it as the second reader |
| [sdrtrunk](https://github.com/DSheirer/sdrtrunk) (Java, GPL-3.0) | An experimental TETRAPOL decoder that follows calls and plays clear ones | Built around calls. The user enters the first channel and the step of a network |

Both are under the GPL and this repository is under the MIT licence, so no code was taken from
them. Taken over were facts: which octet means what, where the specification's text was out of
reach.

## Sources

* The [TETRAPOL specifications](https://criticalcommunications.airbus.com/en/tetrapol-publicly-available-specifications)
  that Airbus publishes: PAS 0001-2 (radio air interface) and PAS 0001-3-1 to 0001-3-3 (messages).
* The Swiss Federal Office of Communications on
  [TETRAPOL and Polycom](https://www.bakom.admin.ch/dam/bakom/de/dokumente/faktenblatt_tetrapol.pdf.download.pdf/faktenblatt.pdf)
  (2015, in German): bands, spacing, channels per base station.
* The Swiss Federal Office for Civil Protection on
  [keeping Polycom running until 2035](https://www.babs.admin.ch/dam/de/sd-web/yLGieVNYA106/2026-03-31-Faktenblatt%20Werterhalt%20Polycom%20(WEP2030).pdf)
  (2026, in German).
