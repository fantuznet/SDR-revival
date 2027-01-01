# A helix antenna in three levels

Drawings for a helix of 9 to 11 turns that hears satellites between 1525 and 1710 MHz without a dish:
the weather satellites at 1.7 GHz, Inmarsat and Iridium. It is held in the hand or stands on a tripod.
Which satellites there are, and what to do with a recording, is in
[weather-satellites.md](weather-satellites.md).

> [!NOTE]
> Nobody has built these three yet. The sizes follow antennas that work
> ([sources](#sources)) and were checked with an antenna simulation
> ([how](#how-the-sizes-were-checked)). Results from a real one belong in
> [issue 595](https://github.com/fantuznet/SDR-revival/issues/595).

| | Level 1 | Level 2 | Level 3 |
| --- | --- | --- | --- |
| Idea | wire on a drain pipe, tin lid | open wire on a plastic board | cross of two boards, cover, amplifier |
| For | a first try, dry weather | the best one to hold in the hand | outdoors, on a tripod |
| Turns | 9 | 10 | 11 |
| Wire | 1.7 m, 1.8 mm thick | 2.0 m, 2.5 mm thick | 2.2 m, 3 mm thick |
| Helix, length | 249 mm | 278 mm | 306 mm |
| Helix, middle of the wire | 52 mm across | 57 mm across | 57 mm across |
| Support | pipe of 270 mm | board of 70 x 290 mm | two boards of 70 x 320 mm |
| Metal plate | lid, 17 to 20 cm | 20 x 20 cm | 20 cm round |
| Cable | 75 ohm, television | 50 ohm, SMA | 50 ohm, N |
| Gain at 1700 MHz, simulated | 13 dBi | 13.5 dBi | 14 dBi |
| Beam | 44° | 40° | 40° |

All three have 28 mm from turn to turn and turn **clockwise, going away from you**, when you look from the
handle. That is a normal screw. Wound the other way the antenna hears almost nothing of these
satellites, unless it feeds a dish ([that one](weather-satellites.md#the-feed-of-a-dish-a-short-helix)
turns the other way).

More turns bring little: from 9 to 11 it is 0.6 dB in the simulation. A rim of 3 cm around the plate brings
up to 0.9 dB. A rim of 7 cm takes away 2 dB, so a deep cake tin is worse than a flat lid. The gains are for a plate of
20 cm; a lid of 17 cm loses 0.75 dB.

## Level 1: drain pipe and biscuit tin

![Level 1 from the side and from behind, with the start of the wire enlarged](img/helix-level-1.svg)

1. Print [the template](img/helix-template-pipe.svg) at 100 %, check its line of 100 mm, and
   wrap it around a piece of grey drain pipe DN50 (HT, polypropylene). The brown line shows where the wire goes.
2. Cut a notch of 8 x 5 mm into the pipe at the start, for the cable.
3. Strip 1.7 m of solid house wire of 2.5 mm². Wind it along the line and hold it with clear tape.
4. Drill a hole of 5 mm into the lid, 26 mm from its middle. Bring the television cable through from
   behind, with its white insulation just reaching the front.
5. Sand the lacquer off the back of the lid around the hole, down to bare metal. Spread the shield flat on it
   and solder it all around. Aluminium does not take solder:
   press such a shield down with a large washer and two screws.
6. Screw the wooden block, the lid and the broomstick together, and push the pipe over the
   block. Screws at the very foot of the pipe do no harm.
7. Solder the wire to the inner conductor, so that its first 30 mm lie 2 mm above the lid, measured to the middle of
   the wire. 3 mm is still fine.

## Level 2: open wire on a kitchen cutting board

![Level 2 from the side and from behind, with the start of the wire enlarged](img/helix-level-2.svg)

1. Saw a strip of 70 x 290 mm from a plastic cutting board (PE or PP). Drill holes of 4 mm through
   [the template](img/helix-template-board.svg). The wire goes through them at an angle: 3 mm is too tight.
2. Screw the broomstick to the back of the plate, with two countersunk screws from the front.
3. Screw an SMA socket with a flange to the back of the plate, 28.5 mm from its middle, with the pin through a hole of
   4 to 5 mm.
4. Fix the board to the plate with a wooden block of 15 x 15 x 25 mm on each side, the long side along the board.
   Two screws for each come from behind, beside the broomstick. Larger blocks get in the way of the wire.
5. Wind the wire around a pipe of 50 mm. It springs open to about 55 mm inside. Pull it apart to 28 mm from turn to
   turn, then turn it into the holes like a corkscrew.
6. Solder the copper strip, 10 x 35 mm, under the first piece of the wire, and the wire to the pin. The strip lies
   5 mm above the plate. A piece of plastic of that thickness, pushed under it while you solder, helps. Take it out again.

## Level 3: for outdoors

![Level 3 from the side and from behind, with the start of the wire enlarged](img/helix-level-3.svg)

1. Make two boards of 70 x 320 mm, with holes of 4.5 mm. The first has the holes of the template, the second the same
   holes 7 mm farther from the plate. Slot both to half their length and push them together into a cross.
2. Both boards have the free corner of the template at the plate. That of the first is at the socket. **Seen from the
   handle, that of the second is a quarter turn clockwise from it.** The other way round the holes don't fit the wire.
3. The rest is as in level 2, with wire of 3 mm and a wooden cube of 12 mm in each corner of the cross. The hole for
   the N socket has to fit the insulator of the one you have.
4. For the tripod, screw an angle bracket with a 1/4 inch nut to the back of the plate, so that the head of the
   tripod stays clear of the socket and the amplifier.
5. The amplifier with its filter sits directly at the socket, in a box with a hole at its lowest point.
6. The cover is a drain pipe DN75 with its plug, which fits only the end with the socket. So saw at the other end,
   and leave 335 mm without the socket. Seal it at the plate with silicone, and leave a small
   hole at the lowest point there too.
7. Tune with the cover on, because the plastic shifts it a little.

## A printed holder

![The printed mast with the wire on its metal plate, from the front and from behind, where the stick and the socket are](img/helix-holder.png)

With a 3D printer the mast can be printed instead of sawn: three thin fins with a hole for each turn, a foot for the plate,
a socket for the broomstick and a template for drilling. The [print files and the steps](helix-holder/README.md) are ready for
9, 10 and 11 turns and for wire of 1.8, 2.5 and 3 mm. Its holes climb to the right, so a coil wound the wrong
way does not go in. About 140 g of light PETG or ABS, no supports.

Nobody has printed it yet, and the simulation of the antenna left its plastic out. The sockets differ by a millimetre:
its hole is 27.5 mm from the middle, as in the guide, and that of level 2 28.5 mm. Results belong in
[issue 609](https://github.com/fantuznet/SDR-revival/issues/609).

## Material

**Supports.** Plastic is better than wood near the wire: polyethylene (white cutting boards), polypropylene
(grey HT pipe) and PTFE lose next to nothing. Dry, varnished wood works, but damp wood swallows signal.
Behind the plate wood does no harm, so the handle can be a broomstick. No metal beside the helix, and no
black plastic: it may hold carbon. If in doubt, put a piece into a microwave oven together with a
glass of water for half a minute. If it stays cold, it is good.

**Wire for the helix**, three kinds to compare:

| | Wire | Why |
| --- | --- | --- |
| Homemade | house wire 2.5 mm², stripped (1.8 mm) | in every drawer, easy to bend, needs a pipe to hold it |
| Better | bare copper of 2.5 mm, or earth wire of 4 mm² stripped (2.3 mm) | stands by itself |
| Professional | copper of 3 mm, silver-plated if you like | stiff; the silver also tarnishes outdoors and gains next to nothing here |

The simulation shows 0.4 dB between a wire of 1 mm and one of 5 mm. Choose by what holds its shape.

**Cable to the radio**, three kinds to compare, with 5 m of each:

| | Cable | Loss at 1700 MHz |
| --- | --- | --- |
| Out of the drawer | RG58, 50 ohm | 4.3 dB |
| Everyday | satellite television cable, 75 ohm, copper, with F plugs | 1.4 dB |
| Professional | Ultraflex 10, 50 ohm, 10 mm | 1.0 dB |

The television cable is the surprise: far better than RG58. Its 75 ohms also fit the helix of level 1.

To compare them, aim at a carrier that is always there (Elektro-L3 at 1693 MHz), leave the antenna on its tripod
and change only the cable. Without an amplifier the differences show in full. With 30 dB of
amplification at the antenna they nearly vanish, and that is why the amplifier belongs there.

## The amplifier

It is the one part that a drawer does not hold. For Meteor and MetOp
it takes a filter and amplifier for 1.69 GHz right behind the plate, with at most 20 cm of cable before it. Which
one, and what feeds it, is [in the guide](weather-satellites.md#the-amplifier-right-behind-the-feed).

These filters are narrow. A *SAWbird+ GOES* passes 1648 to 1728 MHz, so Inmarsat and Iridium do not
come through. For 1512 to 1572 MHz there is a *SAWbird+ IO*. Both draw 180 mA.

Without any amplifier try the short, strong bursts of Iridium at 1626.27 MHz first. That is a guess from the
power they arrive with, not a result.

## Tuning

The height of the first 35 mm decides. Lower makes the resistance smaller, higher makes it larger.

- **With a network analyser** that reaches 1.7 GHz: bend the strip until the return loss is 15 dB or better
  between 1690 and 1710 MHz.
- **Without one,** level 1: leave it at 2 mm. In the simulation it loses less than 0.1 dB there, 0.3 to 0.5 dB at 4 mm
  and about 1 dB at 8 mm.
- **Without one,** levels 2 and 3: 5 mm under the strip. The simulation loses up to 0.3 dB there and stays below that up to
  6 mm. At 2 mm it loses 2 to 4 dB, so rather too high than too low. How exact these heights are is uncertain, because
  a flat strip this close to a plate is hard to simulate.
- **Without the strip,** the wire of level 2 or 3 fits as well, about 1 mm above the plate (0.1 to 0.4 dB). Half a
  millimetre changes more there than with the strip.

## The same design at other frequencies

![Four helices to one scale](img/helix-sizes.svg)

Every length grows with the wavelength. In millimetres, with the frequency in MHz: diameter to the middle of the wire
96,900 / f, from turn to turn 47,600 / f, strip above the plate 8500 / f, low part
57,000 / f, plate 300,000 / f or a little more.

| Frequency | What is there | Size | Worth it? |
| --- | --- | --- | --- |
| 1525 to 1559 MHz | Inmarsat, stands still in the south | **the same antenna**, 12.4 to 13.3 dBi | yes, a good first target |
| 1575 MHz | GPS and Galileo | **the same antenna** | works, but hears only a part of the sky |
| 1616 to 1626.5 MHz | Iridium | **the same antenna** | yes, strong bursts all day |
| 1670 to 1710 MHz | weather satellites | the three levels above | yes |
| 435 to 438 MHz | amateur satellites | 7 turns, 76 cm long, 22 cm across, 5.5 m of wire of 5 to 6 mm, plate of 70 cm from wire mesh; 12 dBi | yes, if the size is no problem. Most of them send linear, which costs 3 dB, but the signal no longer fades as they tumble |
| 1240 to 1300 MHz | 23 cm amateur band | 10 turns, 36 cm long, 7.5 cm across, plate of 23 cm; 13 dBi | for tests: stations on the ground send linear, again 3 dB less |
| 2395 MHz | amateur television from the ISS | 10 turns, 20 cm long, 4 cm across, plate of 14 cm; 13 dBi | probably enough to see the signal, with pictures at best when it passes nearly overhead: they want a dish of 1 m. HackRF or bladeRF only |
| 137 MHz | Meteor LRPT | 4 turns are already 1.4 m long and 70 cm across, with a plate of 2.2 m | no: a [V-dipole](weather-satellites.md#build-one-for-137-mhz) hears the whole sky |
| 868 and 1090 MHz | sensors, aircraft | | no: they come from all sides and send vertically |

## How the sizes were checked

With NEC2 (`nec2c` 1.3.1): the helix over a plate made of a wire grid for gain and beam, and over a perfect plate for the
resistance at the socket. The gain is corrected by the average gain test. The copper strip was five parallel wires
in it. The simulation knows neither pipe nor board, and a real antenna will stay somewhat below it. The losses of the cables are
worked out for 1700 MHz from their data sheets.

`python3 tools/make_helix_drawings.py` draws everything on this page from a few numbers at its top.
The input of the simulation is not in the repository.

## Sources

- [Improving the direct reception helix](https://blog.metislair.com/docs/Radio/Improving%20the%20direct%20reception%20helix.html):
  nine turns for 1.7 GHz without a dish, plate, bent edges, and what it received.
- [The gain of the axial-mode helix antenna](https://www.qsl.net/aa7fv/helix.htm) by D. Emerson: why the usual
  formula promises 4 to 5 dB too much, and why the thickness of the wire matters little.
- Cables: [RG58](https://www.mouser.com/datasheet/3/1498/1/H_S_RG_58_CU_EN.PDF),
  [television cable](https://www.ssb.de/shop/download/RG6/Datasheet%20RG%206%20Indoor%20and%20Outdoor%20coaxial%20cable%20EN.pdf),
  [Ultraflex 10](https://noretroncomponents.com/files/products/MAR/u/ultraflex10/Datalehti_ULTRAFLEX10.pdf).
- [SAWbird+ GOES](https://nooelec.com/store/sawbird-plus-goes.html) and
  [SAWbird+ IO](https://nooelec.com/store/sawbird-plus-io-303.html): what they let through.
- [Television from the ISS](https://wiki.batc.org.uk/HAMTV_from_the_ISS_-_How_to_build_a_ground_station) by the
  BATC: right-handed, and which antennas are enough.
