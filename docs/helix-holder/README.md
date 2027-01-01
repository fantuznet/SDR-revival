# Printed holder for the 1.7 GHz helix

A plastic mast that holds the wire of the [hand-held helix](../weather-satellites.md#a-long-helix-without-a-dish)
of 9 to 11 turns, for Meteor HRPT and MetOp without a dish. It only receives. How the antenna works, which wire,
cable and amplifier it takes and how it is tuned is in [helix-antenna.md](../helix-antenna.md).

![The printed mast with the wire on its metal plate, from the front and from behind, where the stick and the socket are](../img/helix-holder.png)

> [!NOTE]
> **Nobody has printed, built or measured this.** The shapes were checked on the computer: the wire
> fits through every hole, and the parts need no supports. How well the antenna
> hears with this plastic beside the wire is not known, and the simulation of the antenna left the plastic out.
> Have somebody who knows printed parts look it over before you rely on it. Results belong in
> [issue 609](https://github.com/fantuznet/SDR-revival/issues/609).

## The sense of the winding

**Right-handed, as a normal screw: going away from you, seen from the stick, the wire turns clockwise.**
The satellites send right-handed waves and no dish mirrors them here. The holes climb from fin to
fin in that sense, so a coil wound the other way does not follow them. This antenna cannot
feed a dish: that needs [a left-handed helix](../weather-satellites.md#the-feed-of-a-dish-a-short-helix).

## Which files

Choose the folder of your wire, then `lower-mast` and **one** `upper-mast` (9, 10 or 11 turns; 10 is a good
choice). `stick-socket-24mm` and `drill-template` fit all of them.
`all-parts-2.5mm-wire-10-turns.3mf` has the four parts for 2.5 mm wire and 10 turns, with print settings.
GitHub shows an `.stl` in 3D when you click it.

**If you have no wire yet, buy 2 m of bare copper, 2.5 mm thick, and print `wire-2.5mm`.** That is the standard case:
it keeps its shape by itself and still bends by hand. The same print also takes a solid 4 mm² earth wire, if that is easier to get.

| Wire | Folder | Copper used, 10 turns | Stiffness | Good to know |
| --- | --- | --- | --- | --- |
| **bare copper, 2.5 mm** | `wire-2.5mm` | 80 g | 1 | the standard |
| solid earth wire of 4 mm², stripped (2.3 mm) | `wire-2.5mm` | 68 g | 0.7 | sits a little looser in the holes |
| solid house wire of 2.5 mm², stripped (1.8 mm) | `wire-1.8mm` | 41 g | 0.3 | easiest to bend, needs the mast to keep its shape |
| copper of 3 mm, bare or silver-plated | `wire-3.0mm` | 117 g | 2 | hard to wind and springs back more; silver gains next to nothing here |

The figures are calculated. The thickness hardly changes the signal: in the guide's simulation, wires of 1 mm and 5 mm
differ by 0.4 dB. So choose by what you can get and what holds its shape.

Print `hole-gauge` first (a few grams). It has holes with 0.3, 0.6 and 0.9 mm of play, marked by one, two and three
notches. The masts have 0.6. If the wire doesn't slide through the hole with two notches, the masts need more play:
[make them again](#another-size).

## Printing

- PETG or ABS, a light colour. **No black and no carbon-filled filament**: carbon swallows the signal. PLA goes soft in the sun.
- 4 walls, 40 % infill, 0.2 mm layers, no supports. Add a brim to the upper mast, which stands on a small foot.
- Stand the parts as the files have them. The tallest is 164 mm high. About 140 g in all.

## You also need

- 2 m of wire (1.83 m are used for 10 turns, 1.65 m for 9)
- metal plate, 17 x 17 cm or larger, 1 to 2 mm thick. Edges bent forward by a few centimetres gave 1.5 dB more, says the guide.
- SMA socket with a flange and a long pin, and its small screws
- three M3 x 12 screws with nuts
- broomstick of 24 mm, 25 cm long, and two short 3 mm wood screws
- epoxy or superglue, a pipe of 50 mm to wind on

## Building it

1. Glue the two mast halves together. The peg has a flat side and fits one way only.
2. Lay the template on the front of the plate, FRONT towards you, its middle hole on the middle of the plate. Drill three holes of
   3.4 mm, and one of 4.5 mm for the socket. Wear safety glasses, clamp the plate, deburr the edges.
3. Put the nuts into the foot from the front. Screw mast, plate and stick socket together from behind.
   If the holes don't match, turn the plate over.
4. Fit the socket from behind, metal on metal. The pin must not touch the plate.
5. Wind the wire around the 50 mm pipe as a normal screw and pull it to 28 mm from turn to turn. Mind the end: it springs back.
6. From the tip, screw the coil in clockwise through all holes, until a quarter turn sticks out below the lowest one.
7. Bend that quarter turn flat, so that a gap of 1 to 1.5 mm stays between wire and plate from the socket on, and let it rise just
   before the first hole. The screws of the socket must not touch it. Solder its end to the pin. Work quickly, the plastic
   beside it softens.
8. Put the stick in and fasten it with the two wood screws.
9. Tune with the flat quarter turn, as the guide says, and put the filtered amplifier right behind the plate.

## Where the sizes come from

From the [guide](../weather-satellites.md#the-feed-of-a-dish-a-short-helix): inside of the helix 55 mm, right-handed, 9 to 11 turns, first quarter turn flat, plate from 17 x 17 cm, socket
27.5 mm from the middle, wire 2.5 mm. It allows 25 to 30 mm from turn to turn. The 28 mm from turn to turn
and the stick are those of the [three drawings](../helix-antenna.md). The gap of 1 to 1.5 mm comes from the simulation without a
copper strip: it loses less than 0.5 dB there, and more when the wire is higher.

One thing to know when you solder: 27.5 mm is the inner edge of the wire, not its middle, which is at 28.75 mm. The pin
therefore meets the wire at its inner side.

The rest is this design's own: three fins of 3 mm, mast core of 18 mm, screws. The glued peg should stand a sideways push of 20 N
at the tip (worked out by hand, about 15 N/mm² in the plastic; not tested). Don't use the mast as a handle.

## Another size

`source` holds the text that the shapes were made from. The sizes are at the top of [main.asm.txt](source/main.asm.txt):
thickness of the wire, play in the holes, turns, inner diameter, distance from turn to turn, stick. It is written in Partdown, the language
of the *3D Builds* pages on claude.ai, and no other program reads it yet. Without that, ask for a size in
[issue 609](https://github.com/fantuznet/SDR-revival/issues/609).
