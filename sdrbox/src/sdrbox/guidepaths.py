"""The goals of the Guide page and the steps to each (guide.py, docs/guide.md).

A step points to a panel of the dashboard and uses the names on its buttons.
tests/test_guide.py checks that panel, buttons and document exist. A step
without `check` leaves no trace on the box: people tick it by hand.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import guidechecks as see
from .guidechecks import Box, Found

Check = Callable[[Box], Found]
Lack = Callable[[Box], str]


@dataclass(frozen=True)
class Step:
    id: str
    title: str
    do: str  # what to press, with the names on the buttons
    know: str  # how to see that it worked
    page: str  # a page of static/nav.js
    panel: str = ""  # the panel's id there, without "#"
    ext: str = ""  # the extension that brings the panel
    needs: str = ""  # hardware or software, in words
    check: Check | None = None  # None: ticked by hand
    lack: Lack | None = None  # why it cannot be done on this box now, or ""
    makes: bool = False  # the step sets its panel up: open while there is none
    doc: str = ""  # a page in docs/, with an anchor
    ask: str = ""  # what else the page's address takes, such as "mode=hunt"


@dataclass(frozen=True)
class Goal:
    id: str
    title: str
    about: str
    needs: str
    steps: tuple[Step, ...]
    doc: str = ""
    note: str = ""


PLACE = Step(
    "place",
    "Tell the box where it stands",
    "On the RF map press “Pick a spot…”, click your place and press “Save as position”.",
    "The maps open at your place. Satellite passes and the country's rules count from it.",
    "spectrum",
    "p-rf-map",
    "rfmap",
    check=see.place,
    doc="rf-map.md",
)
SELF_TEST = Step(
    "networks-demo",
    "See what a network looks like, without a radio",
    "In DMR networks press “Run self-test”. It decodes six made-up channels.",
    "The table fills and the line above it says “self-test passed”.",
    "decode",
    "p-dmr-networks",
    "dmr",
    needs="sdrdsp on the box",
    doc="dmr.md#dashboard",
)

SKY = Step(
    "sky",
    "See where it will fly",
    "On the Point page open “Satellite” and choose one. Before it rises, the page counts down.",
    "It says when and where the satellite rises and how high it climbs. With a "
    "directional antenna in your hand it also says which way to turn during the pass.",
    "point",
    ask="mode=sat",
    ext="pointing",
    doc="pointing.md#satellite",
)

GOALS: tuple[Goal, ...] = (
    Goal(
        "first",
        "First steps",
        "From a radio on USB to the first aircraft or sensor on your screen.",
        "Any supported radio with an antenna",
        (
            Step(
                "radios",
                "Find your radios",
                "Plug them in. Each one gets a card under Receivers. Is one missing? Press "
                "“Rescan USB”.",
                "The card shows the radio's name and no fault.",
                "home",
                "top-receivers",
                needs="RTL-SDR, Airspy, HackRF or bladeRF",
                check=see.radios,
                doc="install.md",
            ),
            PLACE,
            Step(
                "country",
                "Check your country",
                "The box takes the country of your position when it starts the next time. With an "
                "amateur licence run “sdrbox setup --callsign” and your call, on Linux with sudo.",
                "Rules where you stand names your country, its bands and its limits.",
                "ham",
                "p-rules-where-you-stand",
                "rules",
                check=see.country,
                doc="regions.md",
            ),
            Step(
                "listen",
                "Look at the air yourself",
                "In Live spectrum choose a free radio and a band, then press “Start”. Click a "
                "signal to read its frequency and level.",
                "The waterfall runs. FM stations between 88 and 108 MHz are wide and strong: a "
                "good first look.",
                "spectrum",
                "p-live-spectrum",
                "spectrum",
                needs="A radio that no station uses",
                doc="dashboard.md#live-spectrum",
            ),
            Step(
                "decode",
                "Let a station decode",
                "Press “Start” on a station. One for aircraft or for sensors hears something "
                "within minutes in most places. No station yet? “Add station” makes one.",
                "New lines appear under Decoded.",
                "home",
                "top-stations",
                check=see.decode,
                doc="dashboard.md",
            ),
            Step(
                "map",
                "See it on the map",
                "Open the map and click a symbol: what it is, which radio heard it, and when.",
                "Aircraft, ships and APRS stations stand where they say they are. Most sensors "
                "send no position.",
                "map",
                ext="trafficmap",
                doc="traffic-map.md",
            ),
        ),
        doc="bringup.md",
    ),
    Goal(
        "clock",
        "Calibrate the radios with a GPS clock",
        "All radios on one exact 10 MHz clock, and a measurement that proves it.",
        "A GPS clock with a 10 MHz output, for example from Leo Bodnar, and a radio with a "
        "clock input",
        (
            Step(
                "lock",
                "Let the GPS clock lock",
                "Give its antenna a free view of the sky and connect its USB to the box.",
                "The clock's own light, and Clock and receiver in the panel, say locked. Give it "
                "a quarter of an hour to settle before you measure.",
                "spectrum",
                "p-clock-reference",
                "clock",
                needs="A GPS clock and its antenna",
                check=see.lock,
                doc="clock-reference.md#leo-bodnar-gps-reference-clock",
            ),
            Step(
                "cable",
                "Bring 10 MHz to a radio",
                "First check which level the input takes: too much can damage the radio. End the "
                "cable with 50 ohms. Stop the radio's station, then press “Probe” beside it.",
                "Observation says that the radio sees or uses the external clock. An Airspy R2 "
                "chooses its clock when it gets power: plug it in again.",
                "spectrum",
                "p-clock-reference",
                "clock",
                needs="HackRF One, Airspy R2 or bladeRF, and a cable with the right plug",
                check=see.cable,
                lack=see.no_input,
                doc="clock-reference.md#leo-bodnar-gps-reference-clock",
            ),
            Step(
                "expect",
                "Tell the box to expect it",
                "Under Expected clock choose “external” and press “Save expectation”. Without "
                "station editing, write “clock: external” at the radio in the stations file.",
                "Comparison says that the radio matches. The box warns you when the clock fails.",
                "spectrum",
                "p-clock-reference",
                "clock",
                check=see.expected,
                lack=see.no_input,
                doc="clock-reference.md",
            ),
            Step(
                "measure",
                "Measure it against DAB+",
                "Under Measured against DAB+ choose “Search all” and press “Measure” beside a "
                "free radio. DAB+ transmitters run on GPS time.",
                "The result says “follows the reference”, with an error within 0.05 ppm. That "
                "checks clock, cable and radio at once. Measure again to rule out chance.",
                "spectrum",
                "p-clock-reference",
                "clock",
                needs="DAB+ on the air. Where there is none, use a known carrier in Calibration",
                check=see.proof,
                lack=see.no_dab,
                doc="clock-reference.md#is-the-10-mhz-right-measure-it-against-dab",
            ),
            Step(
                "crystals",
                "Correct the radios without a clock input",
                "In Calibration choose the radio and “DAB+ · Band III”, press “Measure”, then "
                "“Save correction”.",
                "The table shows the radio's error. After saving, a second measurement is close "
                "to zero.",
                "spectrum",
                "p-calibration",
                "calibration",
                needs="An RTL-SDR, for example, that has been running for ten minutes",
                check=see.crystals,
                lack=see.no_crystal,
                doc="calibration.md#measure-and-save-in-the-dashboard",
            ),
            Step(
                "leak",
                "See that the clock does not disturb the antenna",
                "In Station check-up choose a radio that does not run from the clock, and the "
                "frequency that you listen on. Press “Check”. After a change, such as another "
                "supply for the clock or shorter cables, check again.",
                "It finds no sign of a 10 MHz reference at its multiples. If it finds one, it says "
                "what helps.",
                "system",
                "p-station-check-up",
                "checkup",
                needs="An antenna on that radio",
                check=see.disturbed,
                doc="checkup.md#does-a-reference-clock-leak",
            ),
            Step(
                "follow",
                "Follow it over days",
                "Measure the same radio again on other days, warm and cold.",
                "Calibration lists the spread and the drift per day. A radio on the GPS clock "
                "stays where it is, a crystal wanders with the temperature.",
                "spectrum",
                "p-calibration",
                "calibration",
                check=see.followed,
                doc="calibration.md#drift-log",
            ),
        ),
        doc="clock-reference.md",
    ),
    Goal(
        "antenna",
        "Find the best place for the antenna",
        "Measure what the antenna hears in every direction, move it, and compare.",
        "A radio with a 1090 MHz antenna. Aircraft are the test signals",
        (
            PLACE,
            Step(
                "aircraft",
                "Receive aircraft",
                "Press “Start” on the station for aircraft (ADS-B, 1090 MHz) and let it run.",
                "Aircraft appear under Decoded and on the map.",
                "home",
                "top-stations",
                needs="A radio that reaches 1090 MHz",
                check=see.aircraft,
                lack=see.no_aircraft,
                doc="adsb.md",
            ),
            Step(
                "gain",
                "Set the gain",
                "In Gain & sensitivity choose the radio and the band and press “Tune now”.",
                "The panel shows the chosen setting. A comparison of two places is only fair "
                "with the same gain.",
                "spectrum",
                "p-gain-sensitivity",
                "gain",
                check=see.gain,
                doc="gain.md",
            ),
            Step(
                "survey",
                "Measure the coverage",
                "In Antenna survey say which antenna is on which radio, choose 15 minutes and "
                "press “Start survey”.",
                "A map shows how far the antenna hears in each direction, and where something "
                "stands in the way. For a quick comparison, choose the same frequencies under "
                "“Bands for the noise check” for both antennas. Peak counts vary by time of day.",
                "spectrum",
                "p-antenna-survey",
                "survey",
                check=see.survey,
                lack=see.no_aircraft,
                doc="antenna-survey.md#running-a-survey",
            ),
            Step(
                "missed",
                "See which aircraft it misses",
                "On the map tick “Missed aircraft (online data)” and press “Compare 10 min”. The box "
                "asks adsb.fi which aircraft are around, and tells it no more than your place to 0.1° "
                "and a distance.",
                "Circles with a cross are aircraft that fly but are not heard. The colours show the "
                "share heard in each direction, and a sentence says what that means for the antenna.",
                "map",
                ext="adsbonline",
                needs="The aircraft station running, and internet",
                check=see.missed,
                lack=see.no_aircraft,
                doc="adsb.md#what-the-antenna-misses",
            ),
            Step(
                "shape",
                "See the shape in 3D",
                "Leave the station running for some days, then open the 3D reception map.",
                "It names the blocked directions and says how high the shadow stands. That tells "
                "you how far to raise the antenna.",
                "spectrum",
                "p-3d-reception-map",
                "reception",
                check=see.reception,
                doc="reception-3d.md#antenna-positioning",
            ),
            Step(
                "move",
                "Move it and compare",
                "First ask “Try another height or place” what a change would bring. Then move the "
                "antenna, open “I moved or changed the antenna” and press “Start a new setup now”.",
                "After some traffic the map says which directions gained. “Antenna meter” in the map's "
                "layer “Missed aircraft (online data)” counts the dB while you move it.",
                "spectrum",
                "p-3d-reception-map",
                "reception",
                check=see.moved,
                doc="reception-3d.md#try-another-height-or-place",
            ),
        ),
        doc="antenna-survey.md",
    ),
    Goal(
        "hunt",
        "Find a transmitter with a Yagi",
        "Turn a directional antenna by hand, take bearings from two places, see where they cross.",
        "A directional antenna, a phone, and a laptop or Pi that you can carry with a free radio",
        (
            Step(
                "signal",
                "Pick the signal",
                "In Live spectrum tune to the band, press “Start” and click the signal. Note its "
                "frequency.",
                "The signal stands clearly above the noise, and stays there.",
                "spectrum",
                "p-live-spectrum",
                "spectrum",
                needs="A radio that no station uses",
                doc="dashboard.md#live-spectrum",
            ),
            Step(
                "pattern",
                "Know your antenna",
                "On the Point page open “Pattern” and set the frequency of a steady signal: a beacon "
                "or a broadcast station. Press “Start”, then turn the antenna once around.",
                "The drawing has one clear front. It says how wide the beam is: a bearing taken "
                "with a wide beam is less sure.",
                "point",
                ask="mode=sweep",
                ext="pointing",
                needs="A directional antenna, and a phone or laptop where you stand",
                check=see.pattern,
                doc="pointing.md#pattern",
            ),
            Step(
                "check",
                "Test how well you point",
                "On the Point page open “Check”. Under “Aim at” choose something whose "
                "direction is known: a repeater or a beacon that you receive, or a place that you "
                "see. Find it with the antenna and press “Compare”. Do this in three directions.",
                "The page says how many degrees you are off on average, and offers to correct the "
                "compass by that much.",
                "point",
                ask="mode=check",
                ext="pointing",
                needs="A directional antenna. The phone's compass helps",
                check=see.pointing_checked,
                doc="pointing.md#check",
            ),
            Step(
                "bearing",
                "Take the first bearing",
                "On the Point page open “Hunt”, set the frequency and press “Start”. Turn the "
                "antenna to the strongest direction, say where you are, and save the bearing.",
                "The bearing stands in the list under Fox hunt.",
                "point",
                ask="mode=hunt",
                ext="pointing",
                needs="A directional antenna. The phone's compass helps",
                check=see.bearing,
                doc="pointing.md#hunt",
            ),
            Step(
                "crossing",
                "Take a second one from another place",
                "Walk or drive until the direction has changed a lot, best by a right angle. Set the "
                "new place under Where you are and save another bearing.",
                "The page says how far away the lines cross, and how large the area is that holds "
                "the transmitter. “On the map” draws it.",
                "point",
                ask="mode=hunt",
                ext="pointing",
                check=see.crossing,
                doc="pointing.md#hunt",
            ),
            Step(
                "walk",
                "Go there",
                "Under “Aim at” choose the crossing: the page says which way to turn. Close to the "
                "transmitter the meter stops rising. Press “−” for less gain, or turn so that your "
                "body shields the antenna.",
                "You see the antenna you were looking for.",
                "point",
                ask="mode=hunt",
                ext="pointing",
                doc="pointing.md#aim-at-something",
            ),
        ),
        doc="pointing.md",
    ),
    Goal(
        "satellite",
        "Catch a weather satellite",
        "The box records a weather satellite by itself and shows its picture.",
        "An outdoor antenna for 137 MHz, a radio that receives it, and SatDump for the pictures",
        (
            PLACE,
            Step(
                "vhf-antenna",
                "Put up an antenna for 137 MHz",
                "Outdoors, with a free view of the sky. Then look at 137.9 MHz in Live spectrum.",
                "The band is quiet: no wide humps, no row of evenly spaced lines. Those come from "
                "electronics nearby.",
                "spectrum",
                "p-live-spectrum",
                "spectrum",
                needs="A V-dipole, turnstile or QFH antenna",
                lack=see.no_vhf,
                doc="satellite-pictures.md#what-you-need",
            ),
            Step(
                "passes",
                "Let the box wait for the satellite",
                "Copy the schedule “meteor-passes” and the station “meteor” from the example "
                "stations file into yours.",
                "Schedule on the Overview lists the next passes of METEOR-M2-3 and M2-4 with "
                "their height above the horizon.",
                "home",
                "p-schedule",
                "schedule",
                check=see.passes_planned,
                makes=True,
                doc="satellite-pictures.md#what-you-need",
            ),
            SKY,
            Step(
                "record",
                "Record a pass",
                "Nothing to do: the box starts and stops the radio. The higher the satellite climbs, "
                "the better the picture.",
                "After the pass it stands in Satellite pictures.",
                "decode",
                "p-satellite-pictures",
                "satpictures",
                check=see.recorded,
                doc="satellite-pictures.md#what-happens-after-a-pass",
            ),
            Step(
                "picture",
                "Look at the picture",
                "Open the pass. No picture and no frames means that the signal was too weak: try a "
                "better place for the antenna, or wait for a higher pass.",
                "You see clouds and coastlines.",
                "decode",
                "p-satellite-pictures",
                "satpictures",
                needs="SatDump, on Linux",
                check=see.picture,
                lack=see.no_satdump,
                doc="satellite-pictures.md",
            ),
        ),
        doc="satellite-pictures.md",
    ),
    Goal(
        "amateur",
        "Hear amateur satellites and the ISS",
        "The box picks the best passes of a day and reads their pictures, packets and Morse.",
        "An outdoor antenna for 435 to 438 MHz, and a radio that is free during the passes",
        (
            PLACE,
            Step(
                "uhf-antenna",
                "Put up an antenna for 70 cm",
                "Outdoors, with a view of the sky. Then look at 436.5 MHz in Live spectrum.",
                "The band is quiet. A satellite is a weak line that slides down in frequency while "
                "it passes.",
                "spectrum",
                "p-live-spectrum",
                "spectrum",
                needs="A fixed antenna such as a turnstile, or a Yagi in your hand",
                lack=see.no_amsat,
                doc="amateur-satellites.md#what-you-need",
            ),
            Step(
                "best-passes",
                "See which passes are worth it",
                "Look at the next 24 hours in Satellites worth recording: how high each satellite "
                "climbs, its stars and the reasons.",
                "The best passes are blue in the drawing and stand in the list below it.",
                "decode",
                "p-satellites-worth-recording",
                "satplan",
                doc="amateur-satellites.md#which-passes-are-worth-it",
            ),
            SKY,
            Step(
                "amateur-schedule",
                "Let the box record them",
                "Copy the schedule “amateur-satellites” and the station “amsat” from the example "
                "stations file into yours, and set “enabled:” to true.",
                "The list says “will be recorded” at the best passes. “Record” adds another one, "
                "“Leave out” drops one.",
                "decode",
                "p-satellites-worth-recording",
                "satplan",
                check=see.amateur_planned,
                doc="amateur-satellites.md#switch-it-on",
            ),
            Step(
                "amateur-read",
                "Read what they sent",
                "Nothing to do: the box records the pass, follows its frequency and decodes it. Then "
                "open the pass.",
                "It shows a picture, packets or Morse text. Some passes give nothing: the next one "
                "may.",
                "decode",
                "p-satellite-pictures",
                "satpictures",
                check=see.amateur_read,
                doc="amateur-satellites.md#what-happens-after-a-pass",
            ),
        ),
        doc="amateur-satellites.md",
    ),
    Goal(
        "networks",
        "Watch DMR and TETRA networks",
        "Which digital radio networks are on the air, on which channels, and what they announce.",
        "A radio with an antenna for 400 to 470 MHz. A second radio shares the work",
        (
            SELF_TEST,
            Step(
                "networks-listen",
                "Listen with one radio",
                "In TETRA networks or DMR networks choose a radio and press “Monitor”. Many DMR "
                "repeaters send only while somebody talks, so give it an hour.",
                "Networks heard names the network, its cells and its channels.",
                "decode",
                "p-tetra-networks",
                "tetra",
                needs="A radio that reaches 410 to 430 MHz (TETRA) or 438 to 440 MHz (DMR)",
                check=see.networks,
                lack=see.no_uhf,
                doc="tetra.md#dashboard",
            ),
            Step(
                "networks-share",
                "Share the work between radios",
                "In Networks across radios tick two or more radios and the bands, look at “Show "
                "the plan”, then press “Start watching”. Polycom and INPT are the band TETRAPOL, "
                "which only this panel reads, also with one radio.",
                "Each radio shows what it does: it stays on a control channel, visits the others, "
                "or searches.",
                "decode",
                "p-networks-across-radios",
                "netwatch",
                needs="Two radios",
                check=see.shared,
                lack=see.no_second_uhf,
                doc="network-watch.md",
            ),
            Step(
                "networks-read",
                "Read the result",
                "Set the period to the last 7 days and open a network.",
                "You see its sites or cells, their channels, and which radio hears each of them "
                "best.",
                "decode",
                "p-networks-across-radios",
                "netwatch",
                doc="network-watch.md",
            ),
            Step(
                "networks-days",
                "See what changed over days",
                "Let the radios listen for some days, then look at “Over days” in Networks across "
                "radios.",
                "It shows when each site is busy, which ones are new and which went silent.",
                "decode",
                "p-networks-across-radios",
                "netwatch",
                check=see.history,
                doc="network-watch.md#history-over-days",
            ),
            Step(
                "networks-calls",
                "Hear a call of an amateur repeater",
                "In Clear calls choose a radio, enter the frequency on which an amateur DMR repeater "
                "near you sends, and press “Record”. For the sound the box needs a voice decoder: "
                "the panel says how to add one. Then press “Play”.",
                "The call stands in the list with its share of wrong bits: under 1 % is clean, over "
                "5 % is hard to understand.",
                "decode",
                "p-clear-calls",
                "calls",
                needs="An amateur DMR repeater in reach, and a radio for its band",
                check=see.amateur_call,
                lack=see.no_uhf,
                doc="clear-traffic.md#from-the-dashboard",
            ),
        ),
        doc="network-watch.md",
        note="The network panels read only what a network says about itself: no voice, no "
        "messages, no decryption. Clear calls is a job of its own. Without a switch it keeps "
        "calls on the amateur bands only, and never an encrypted one. Check the law where you are "
        "before you keep or share any of it.",
    ),
    Goal(
        "unattended",
        "Let the box run by itself",
        "It keeps to a timetable, repairs itself, and tells you when something is wrong.",
        "A box that stays on",
        (
            Step(
                "timetable",
                "Give it a timetable",
                "Add “schedules:” to the stations file: a station at fixed times, or for "
                "satellite passes.",
                "Schedule on the Overview lists the runs of the next 24 hours. “Run now” tries "
                "one.",
                "home",
                "p-schedule",
                "schedule",
                check=see.scheduled,
                makes=True,
                doc="maintenance.md#schedules-on-a-box-left-alone",
            ),
            Step(
                "plan",
                "See who gets which radio",
                "Who gets which radio shows a line per radio: who has it now, and what is planned. "
                "Do you need one for yourself? Press “Book” beside it, and its station comes back "
                "afterwards.",
                "Every planned run stands on its radio's line. A warning says beforehand which run "
                "would be left out, and why.",
                "home",
                "p-who-gets-which-radio",
                "radioplan",
                doc="radio-plan.md#what-the-panel-shows",
            ),
            Step(
                "recover",
                "Let it repair itself",
                "In Automation leave “Recover failed stations” on. “rules:” in the stations file "
                "can start a station or send an alert when something is heard.",
                "Unplug a radio and plug it in again: its station comes back by itself.",
                "home",
                "p-automation",
                "autopilot",
                check=see.recovers,
                doc="maintenance.md#recovery-stations-come-back-by-themselves",
            ),
            Step(
                "alerts",
                "Let it call you",
                "Add “alerts:” to the stations file: your phone (ntfy), e-mail or a chat. Then "
                "press “Send test alert”.",
                "The test message arrives.",
                "system",
                "p-sys-alerts",
                "system",
                check=see.alerts,
                doc="maintenance.md#alerts",
            ),
            Step(
                "backup",
                "Keep a backup",
                "In Backups press “Back up now”, then copy the file to another computer.",
                "The archive stands in the list, and “Verify” finds no fault in it.",
                "system",
                "p-sys-backups",
                "system",
                check=see.backup,
                doc="maintenance.md",
            ),
        ),
        doc="maintenance.md",
    ),
    Goal(
        "practice",
        "Try the tools without a radio",
        "Made-up signals show what the tools do before any hardware arrives.",
        "Nothing but this page, with sdrdsp on the box",
        (
            Step(
                "experiment",
                "Run an experiment",
                "In Invent choose one of the easiest experiments, read how it works and press "
                "“Run demo”.",
                "It decodes a made-up scene and checks its own answer: ok.",
                "lab",
                "p-invent",
                "invent",
                needs="sdrdsp on the box",
                doc="inventions.md",
            ),
            SELF_TEST,
            Step(
                "noise-town",
                "Read a map of noise",
                "On the RF map tick “made-up demo town” and try the layers and frequencies.",
                "You see where a receiver would be quiet, and which buildings and lines make "
                "noise.",
                "spectrum",
                "p-rf-map",
                "rfmap",
                doc="rf-map.md",
            ),
        ),
        doc="inventions.md",
    ),
)
STEPS: dict[str, Step] = {s.id: s for p in GOALS for s in p.steps}
