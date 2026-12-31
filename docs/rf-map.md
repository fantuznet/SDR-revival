# RF-pollution map: where is it quiet?

`sdrdsp rfmap` estimates how noisy each spot around the site is from open
data, then suggests quiet receive sites and TDOA node layouts. It is a way
to decide where to look: a measurement at the spot (`sdrdsp noisemap`,
[calibration.md](calibration.md)) settles it.

```sh
python3 -m sdrdsp rfmap demo                         # made-up town, self-checked
python3 -m sdrdsp rfmap fetch --radius 15k           # OpenStreetMap via Overpass, kept per area
python3 -m sdrdsp rfmap register ch-broadcast        # an official transmitter register, kept
python3 -m sdrdsp rfmap data                         # what is kept; rfmap forget AREA
python3 -m sdrdsp rfmap map --freq 7.1M --svg hf.svg
python3 -m sdrdsp rfmap sites --freq 145M --count 5
python3 -m sdrdsp rfmap tdoa --freq 1090M --nodes 3 --toml nodes.toml
```

The dashboard's [RF map panel](dashboard.md#rf-map-panel) draws the same
layers in the browser, per band, with the quiet sites on top. Open it directly
at `https://<box>:8080/spectrum#p-rf-map`.

## Zoom, move and pick a spot

| To | Mouse or touch | Keyboard (click the map first) |
| --- | --- | --- |
| Zoom | **+** and **−** on the map, Ctrl + wheel (⌘ on a Mac), double-click, two fingers | `+`, `−` |
| Move | Drag | Arrow keys |
| See the whole map again | **⤢** | `Home` or `0` |

Zooming looks closer at the same calculation: the cells get bigger, not
finer. **Map this view** then calculates the RF map again for the area on
screen, between 2 and 40 km around its middle. The dashed square is the area
the current numbers cover.

![RF map of the made-up demo town, zoomed in: zoom buttons on the map, settings in sections beside it](img/rfmap-zoom.png)

**Pick a spot…** turns the panel into a plain map. Click a place or type it
under **Go to** and press Enter. It takes

- decimal degrees (`46.51, 7.0`), degrees and minutes or seconds
  (`46°30'36"N 7°0'0"E`),
- a Maidenhead locator (`JN36ml`),
- a link copied from OpenStreetMap or Google Maps, or a `geo:` address.

The box reads the text itself. Nothing is looked up online, so place names
do not work. The picker also shows distance and direction from the box. **Map
this spot** surveys the place and leaves the box where it is. **Save as
position** moves the box. Esc closes the picker.

## Revisit a map

Return to **Spectrum & RF → RF map** with the same band, position, radius,
grid and terrain options. **Cached result from** shows when the box
calculated the map. A new page still asks the box for the latest result.
The browser redraws the layers and checks the current stations separately.
It does not need to save a copy of the map or your coordinates.

The controller keeps up to 16 maps in RAM, with a shared limit of 32 MiB
of encoded results. It evicts the least recently used maps first. Each
result expires one hour after calculation or when the controller restarts.
The cache is independent of street tiles, downloaded terrain and kept areas.

On each request the box checks the local inputs. New survey readings,
imports, repeater directory changes and relevant terrain updates trigger a
fresh calculation. The check uses file identity, size and timestamps, so
an external edit that preserves all of these can go unnoticed until expiry.
The box skips reuse if it cannot verify the files or the scan would exceed
1,024 directory entries. A fresh calculation uses local data and does not
start a download. In the browser network inspector, the response header
`X-RFMap-Cache` on `GET /api/rfmap` shows `hit` or `miss`.

## Download terrain in the dashboard

1. Open **Spectrum & RF → RF map**. Leave **made-up demo town** off.
   Use the station location, or choose **Pick a spot…**, enter the
   place and press **Map this spot**. This leaves the saved station
   location unchanged. You can also use the browser's position on trusted
   HTTPS or localhost.
2. Open **Terrain tiles** (`/spectrum#rm-terrain-tools`). Check the displayed
   coordinates and choose **Current map**, **50 km antenna survey** or **200 km
   3D reception map** (coarser tiles, which only that map reads).
   **Check tiles** reads local coverage. It costs no network download.
3. Press **Download missing tiles**. The box checks each file before keeping
   it, then displays **Terrain elevation**. For cached data press **Show
   elevation**. No transmitter list, survey readings or radio are required.
   The display uses a sampling grid. A high point between cells can be
   higher than the maximum on the legend.
4. For RF estimates, add [open data](dashboard.md#open-data-for-the-area)
   or measured points and select an RF layer. **Terrain shadows** models
   obstructions using the local heights. Gaps are transparent on the
   elevation layer. RF shadow calculations assume sea level in gaps, so
   check partial coverage before interpreting them. An [antenna
   survey](antenna-survey.md) skips an incomplete skyline.

![Dashboard elevation map around Teide on Tenerife using one downloaded tile](img/rfmap-terrain.png)

Terrain view produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and
© Airbus Defence and Space GmbH 2014-2018 provided under COPERNICUS by the
European Union and ESA; all rights reserved.

Only the download button asks the [public Copernicus
store](https://registry.opendata.aws/copernicus-dem/) for elevation.
AWS receives one-degree tile names and the box's network address. Street
maps and Overpass use separate data sources. The box needs internet access
and a writable [terrain directory](propagation.md#terrain) for the initial
download. Cached heights work offline. **Cancel download** keeps completed
tiles. **Clear downloaded tiles here** removes dashboard downloads for this
area after confirmation. Nearby areas may share them. Manually installed
tiles are preserved.

Each request allows up to 12 tiles, 96 MiB per tile and 384 MiB in total. The
200 km area allows 72 tiles of its smaller kind. The dashboard cache is limited to
1 GiB, plus 512 MiB for the 200 km tiles, and reserves 128 MiB of free space.
Choose a smaller radius if the area needs too many tiles. After a timeout
or interrupted download, check local coverage and request the remainder.

For dense areas, the box checks the terrain work for the map and band
comparison together before tracing paths. If it exceeds the sample or mask
budget, both views use the unshaded estimate and show a warning. Cached
elevation, survey readings and listings remain available. Reduce the radius
or grid detail and press **Show** to try shadows again.

If an empty area displays an unsolicited demo or a missing-layer error,
check that **sdrbox and sdrdsp come from the same release**. Restart the
dashboard after updating both and reload the page. A browser refresh alone
cannot update the DSP helper.

## Data

| Source | What it adds | Terms |
| --- | --- | --- |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) via [Overpass](https://overpass-api.de/) (`rfmap fetch`) | Masts and towers with their communication tags (FM, DAB, TV, mobile) and mapped frequencies, airports, navaids, radars, power lines with voltage, substations, electrified railways, trams and trolleybus wires above ground, wind turbines, solar plants, industrial, commercial and residential land use | ODbL, credit "© OpenStreetMap contributors"; keep queries to your area; `$SDRDSP_OVERPASS` selects another instance |
| [OFCOM registers](https://opendata.swiss/en/organization/bundesamt-fur-kommunikation-bakom) (`rfmap register ID`) | Switzerland: radio and TV transmitters with channels and power, mobile base stations with power class ([details](#official-registers)) | Open use, credit "OFCOM, opendata.swiss" |
| [RTR open data](https://www.rtr.at/rtr/service/opendata/Open_Data.en.html) (`rfmap register at-broadcast`) | Austria: radio and TV transmitters with channels and power ([details](#official-registers)) | Free to reuse, credit "RTR, `www.rtr.at`" |
| Ofcom [TxParams](https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/radio-tech-parameters) and [TV transmitters](https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/transmitter-frequency) (`rfmap import ofcom`) | United Kingdom: FM, DAB+ and TV transmitters with frequency or channel and power, station names and RDS codes ([details](#official-registers)) | Free to reproduce, credit "© Ofcom" with the title of the document |
| [ANFR installations over 5 W](https://www.data.gouv.fr/datasets/551d4ff3c751df55da0cd89f) (`rfmap register fr-transmitters`) | France: FM, DAB+, TV and mobile sites, no power and no channels ([details](#official-registers)) | Licence Ouverte 2.0, credit "ANFR, `data.gouv.fr`" |
| [AGCOM frequency register](https://catastofrequenze.agcom.it/) (`rfmap import agcom`) | Italy: FM, DAB+ and TV transmitters with frequency or channel, power and station names ([details](#italy)) | Public register without a stated licence, which Italian law counts as open (Codice dell'amministrazione digitale, art. 52). Milan's extract is CC BY 4.0 |
| [FCC FM Query](https://www.fcc.gov/media/radio/fm-query) and [TV Query](https://www.fcc.gov/media/television/tv-query) (`rfmap register us-broadcast`) | United States: licensed FM and TV stations with frequency or channel, power and call sign ([details](#united-states-and-canada)) | Work of the US government, public domain |
| [ISED spectrum licences, broadcast](https://open.canada.ca/data/en/dataset/508040d7-6fa9-46e4-afbc-aa61f3ca317e) (`rfmap register ca-broadcast`) | Canada: FM and TV stations with frequency or channel, power and call sign ([details](#united-states-and-canada)) | Open Government Licence - Canada |
| [ACMA broadcast transmitters](#australia) (`rfmap register au-broadcast`) | Australia: FM, DAB+ and TV transmitters with frequency or channel, power and call sign | CC BY, credit "© Commonwealth of Australia (ACMA)" |
| Transmitter list CSV (`rfmap import transmitters`) | `name,lat,lon,freq_mhz,erp_kw,kind`, for FM also `station,pi` and for DAB+ `tii`: [your own list](#your-own-list), or a regulator's rewritten to these columns | As published |
| [OpenCelliD](https://opencellid.org/) CSV (`rfmap import opencellid`) | Mobile cell sites | CC BY-SA 4.0, download with your token |
| [WiGLE](https://wigle.net/) (`rfmap import wigle` or `rfmap wigle-api`) | Counted WiFi networks ([details](#wifi-networks)) | Your account, non-commercial |
| This box's own WiFi card (panel: **WiFi → Count with this box's WiFi card**) | How many networks it hears where it stands | Yours |

Everything is stored under the context store (`rfmap/` next to the
environment data, [environment.md](environment.md)), never in the
repository. Tests use made-up places in `tests/fixtures/rfmap/`.

### Official registers

OpenStreetMap knows that a mast stands somewhere. A regulator knows what it
radiates. **Open data → Get** in the panel, or `rfmap register ID`, downloads
one of:

| ID | Holds | Kept on the box, 2026-12-25 |
| --- | --- | --- |
| `ch-broadcast` | FM, DAB+ and TV transmitters in Switzerland: channels, power per site | 444 sites, 0.1 MB |
| `ch-mobile` | Outdoor mobile base stations in Switzerland: power class, 2G to 5G | 18,505 sites, 1.9 MB |
| `at-broadcast` | FM, DAB+ and TV transmitters in Austria: frequency or channel and power of each programme | 1,877 transmitters, 0.4 MB |
| `fr-transmitters` | FM, DAB+, TV and mobile sites in France, with the bands of each base station | 71,508 sites, 23 MB (a 62 MB download) |
| `us-broadcast` | Licensed FM and TV stations in the United States: frequency or channel, power, call sign | not measured |
| `ca-broadcast` | FM and TV stations in Canada: the same | not measured |
| `au-broadcast` | FM, DAB+ and TV transmitters in Australia: the same | [not tried on the real file yet](#not-tried-on-real-files-yet) |

Two more, `gb-radio` and `it-broadcast`, are [files that you download](#registers-that-come-by-hand).

Each covers the whole country, so the server (`data.geo.admin.ch`,
`data.rtr.at`, `data.gouv.fr`, `transition.fcc.gov`, `www.ic.gc.ca`,
`www.acma.gov.au` or `data.gov.au`) learns the box's network address and not its
place. The box keeps it until you **Refresh** or **Forget** it (`rfmap forget
ch-mobile`), and the panel marks it as old after 180 days. The panel offers
a register only where it applies, and the map credits the regulator when it uses one.

- A register replaces the guesses around it: OpenStreetMap and OpenCelliD
  masts within 500 m of an official broadcast site or 150 m of an official
  mobile site are left out if they are of the same kind or of unknown use.
- The mobile register gives a power class and no frequencies. The map uses
  half the class limit and the usual European downlink bands.
- The French register has no power, and radio and TV sites only with the
  whole band they may use. The map takes a broadcast site on a mast of 50 m or
  more as one of the usual big ones (FM and TV 70 dBm, DAB+ 67 dBm EIRP) and a
  lower one as ten times weaker, so the levels are a rough guess. The bands of
  the base stations are the real ones. Operators on the same mast count as one
  site, stronger by their number.
- The French file is a 62 MB download with a new address each month: the box
  looks the address up, reads the tables line by line and keeps a few per
  cent of them.
- Beyond their near surroundings, base stations fade by 35 dB per decade of
  distance instead of 20: they are low and tilted towards the ground. **Terrain
  shadows** does not trace them one by one.
- Transmitters too weak or too far to change any cell are left out of the
  calculation. The map draws the strongest 400, mobile sites as small dots,
  and says how many weaker ones it counted without drawing them.

#### What there is per country

As found in open sources in December 2026. **Exact** means frequency or
channel, power and place of every transmitter. British TV, AGCOM's own export
and Australia are [not tried on real files yet](#not-tried-on-real-files-yet).

| Country | FM | DAB+ | TV | Source |
| --- | --- | --- | --- | --- |
| Switzerland | exact | exact | exact | `ch-broadcast` |
| Austria | exact | exact | exact | `at-broadcast` |
| United Kingdom | exact | exact | exact, state of 2024 | [your download](#united-kingdom) |
| Italy | exact | exact | exact | [your export](#italy), a part of the country at a time |
| France | site, no frequency or power | the same | the same | `fr-transmitters`. No open list of FM or DAB+ frequencies was found on data.gouv.fr. [TV channels](#french-tv-channels) are not read |
| Germany | mapped masts | mapped masts | mapped masts | None. The regulator gives its [transmitter data](https://www.bundesnetzagentur.de/DE/Fachthemen/Telekommunikation/Frequenzen/OeffentlicheNetze/Rundfunk/start.html) to a closed group of users who apply for it |
| Spain | mapped masts | mapped masts | mapped masts | None. The [ministry](https://digital.gob.es/) lists stations with frequency and power, but without coordinates |
| United States | exact | does not exist | exact | `us-broadcast` |
| Canada | exact | does not exist | exact | `ca-broadcast` |
| Australia | exact | exact | exact | `au-broadcast` |
| Others | mapped masts | mapped masts | mapped masts | None read yet |

Mapped masts come from OpenStreetMap: **Get open data for this area**. A mast
tagged for radio or TV counts as a typical one, on the whole band. Where
mappers wrote its frequencies
([`frequency`](https://wiki.openstreetmap.org/wiki/Key:frequency), with a
unit: `88.5 MHz;101.2 MHz`), it counts on those channels only. Adding them for
the masts around you helps everybody. For the rest, import [your own
list](#your-own-list). Private collections such as FMLIST are not open data and
are not used.

#### Which bands a mapped mast is on

A mast without frequencies counts on the bands of the country it stands in.
The tables are in `sdrdsp/broadcastbands.py`, with the page behind each line.

| Where | FM | TV | Base stations |
| --- | --- | --- | --- |
| Europe (the CEPT countries) with their parts overseas | 87.5 to 108 MHz | 470 to 694 MHz | the European bands |
| United States, Canada | 87.5 to 108 MHz | their channels 2 to 36 | their bands |
| Brazil | from 76 MHz | its channels 7 to 51 | its bands of 2022: the newer rule could not be read |
| Japan | 76 to 99 MHz | its channels 13 to 52 | its bands |
| Australia, New Zealand | from 87 MHz | their channels | their bands |
| China, India, Indonesia, Malaysia, Philippines, Singapore, South Korea, Thailand, Vietnam | from 87 MHz | what the region gives to TV | their bands, from a list of the Asia-Pacific Telecommunity that leaves out some newer 5G bands |
| Other countries | as their ITU region | what their region gives to TV | the two or three bands that nearly every country of the region has |
| Far out at sea, Antarctica | 87.5 to 108 MHz | none | none |

So in most of Africa, Asia and Latin America a base station counts on fewer
bands than it may have, and the map can show too little there. That is better
than a mast on a band that nobody uses. A mast without bands is drawn with
"bands not known here" and adds nothing to the levels. Masts that an older
version imported from OpenCelliD get today's bands when the map is made. Do you
know your country's bands? Please [open an
issue](https://github.com/fantuznet/sdr-revival/issues) with the regulator's page.

#### Your own list

Where no register names the transmitters, such as in Germany and Spain, write a
CSV file with this first line and import it (**Transmitter list CSV**):

```csv
name,lat,lon,freq_mhz,erp_kw,kind,station,pi
Made-up hill,50.10,8.40,98.7,50,fm,Radio One,D123
Made-up hill,50.10,8.40,101.3,20,fm,Radio Two,
```

`kind` is `fm`, `dab`, `tv`, `mobile` or `comms`. The last two columns are for
the [FM station finder](inventions.md#fm-stations), which then names the
transmitter and gives its distance: `station` is the name that the station
shows, `pi` its RDS code. Both may be empty or left out. Without a station name
the finder takes `name`. Several programmes of one mast are several lines. A
line with the same place, name and frequency replaces the old one.

For a DAB+ transmitter, `freq_mhz` is the middle of its block, and an optional column `tii` its
own code in the network as main and sub, such as `12-3`. The antenna map tells the
transmitters of one network apart by it ([known senders](inventions.md#known-senders)). Ofcom's
`TxParamsDAB.csv` brings the codes when it has columns whose names begin with "TII Main" and
"TII Sub"; that was not tried on the real file.

#### French TV channels

The French register says that a mast sends TV and not on which channel. Its
regulator once published the plan of TV channels as open data: [Plans de
fréquences de télévision numérique
terrestre](https://www.data.gouv.fr/datasets/plans-de-frequences-de-television-numerique-terrestre-30383045)
(Licence Ouverte). It is one file in the old Excel format, last changed in
January 2025, without a description of its columns or its state. It could not be opened when this was
written, so whether it has the places of the transmitters is not known. The map
does not read it.

#### Registers that come by hand

Some sites answer people only. Open the link in the panel with a browser,
download the file and import it in the panel (**Open data → Import a file…**)
or as below.

##### United Kingdom

`gb-radio` holds FM, DAB+ and TV transmitters with frequency, block or
channel, and power. FM stations also have their name and RDS code. Ofcom turns
programs away. Get **TxParams VHF data** and **TxParams DAB data** from [this
page](https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/radio-tech-parameters)
and the TV spreadsheet from [this
one](https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/transmitter-frequency):

```sh
sdrdsp rfmap import ofcom TxParamsVHF.csv
sdrdsp rfmap import ofcom TxParamsDAB.csv
sdrdsp rfmap import ofcom 700-plan-clearance.xlsx
```

A new file replaces the old one of the same service. The spreadsheet is from
October 2024.

##### Italy

`it-broadcast` is filled from AGCOM's [Catasto nazionale delle
frequenze](https://catastofrequenze.agcom.it/), which anyone can search
without an account. It has no file of the whole country: search for your area,
export the result, save it as CSV or .xlsx in your spreadsheet program and import it.
More files add up; **replace what is there** (`--replace`) starts afresh.

```sh
sdrdsp rfmap import agcom export.csv
```

The first line must name the columns, as in the [extract of the city of
Milan](https://dati.comune.milano.it/dataset/7fae4996-02e1-4a80-8794-9ec22454041b)
(CC BY 4.0), which is read as it is. AGCOM's own
[guide](https://www.agcom.it/sites/default/files/media/allegato/2024/guida_0.pdf)
shows its list with one column for both coordinates (`45N2735`) and one for the
power. That is read as well.

#### United States and Canada

`us-broadcast` asks the FCC's own search for all licensed stations, in six
parts. That can take some minutes. If the FCC turns the box away, run the
search in a browser with **text list** as output and import the saved pages
with `rfmap import fcc`. `ca-broadcast` is a file that ISED renews every
month. Standby transmitters, plans and applications are left out in both.

In North America RDS codes and programme types have other meanings than in
Europe, so the [FM station finder](inventions.md#fm-stations) follows the
station's position. The code of an American or a Canadian station comes from its
call sign. Some send another one, relays send that of their main station, and
the stations of the CBC send the code of their network, which tells the country only.

#### Australia

`au-broadcast` imports Australian FM, DAB+ and TV transmitters. It skips AM.
Each edition has a different download address. The [importer](../sdrdsp/rfmap/registers.py#L91-L95)
checks ACMA first and then the Australian Government data catalogue,
which can lag behind.

If the automatic download fails, find **Broadcast Transmitter Excel** in
either of these places and import the ZIP file directly.

- ACMA's **List of transmitters licensed to broadcast** at
  `https://www.acma.gov.au/list-transmitters-licence-broadcast`.
- In the Australian Government catalogue at `data.gov.au`, search for
  **Broadcast Transmitter** and match the ACMA dataset ID
  `d8c576fa-47b3-470a-9e83-672bf54e8a80`.

If both services are unavailable, you can import a previously downloaded
copy. Check its publication date before relying on the mapped stations.

```sh
sdrdsp rfmap import acma BroadcastTransmitterExcel.zip
```

The data is © Commonwealth of Australia (Australian Communications and Media
Authority) under CC BY. The map and the FM stations panel name it when they use it.

#### Not tried on real files yet

These readers were written from the regulators' descriptions and tested on
made-up files. If one refuses a real file, please [open an
issue](https://github.com/fantuznet/sdr-revival/issues) with its first lines.

| Reader | What it rests on |
| --- | --- |
| `au-broadcast`, `acma` | The columns of ACMA's stations book (a PDF). The names in the spreadsheet were not seen, nor whether the zip holds .xlsx files. The reader takes several names for each column, and a file that it cannot read makes it say which columns it found |
| `ofcom` spreadsheet | The columns that [Ofcom's page](https://www.ofcom.org.uk/spectrum/information/transmitter-frequency) names. Their exact layout was not seen |
| `agcom` | The columns of Milan's extract, and those in AGCOM's guide. The export itself was not seen |

The weekly [live check](testing.md) downloads every register that a program
may get, and Milan's extract. The American, Canadian and Austrian registers and
Milan's extract were read that way from the real services on 26 December 2026.
Which status codes in the Canadian file mean "not on the air" is still an assumption.

### WiFi networks

The **WiFi density** layer shows networks per km². Where nobody counted, it
is typical of the land use: 1 per km² in quiet countryside, 30 in rural
areas, 1,000 in residential areas and 3,000 in cities. A place without
downloaded land use stays blank. **WiFi counted** (`--layer wifi_counted`)
shows only the counts. In the 2.4 and 5 GHz bands the density also lowers
the quietness score.

Three ways to count, all in the panel's **WiFi** section or under **Import a
file…**:

1. **This box's WiFi card.** The box asks NetworkManager (`nmcli`) or `iw`
   what the card hears and keeps the number at the box's position, this
   device's position or a place you click. It sends nothing over the
   network, though the card itself may look for networks to answer
   ([allow it to](#let-the-card-look-again)).
2. **A WiGLE export** from the phone app, packed (`.csv.gz`) or plain. Each
   network counts once, where it was heard strongest. Phone cells and
   Bluetooth devices in the file are left out.
3. **Your WiGLE account.** The box asks wigle.net for the total in each of
   25 squares of the map. WiGLE receives your account
   and the edges of each square. It limits questions per day: squares
   answered in the last 30 days are not asked again, and an interrupted
   count goes on where it stopped. On the command line, set
   `WIGLE_API_NAME` and `WIGLE_API_TOKEN` and run `rfmap wigle-api`.

What is heard while passing by is a minimum, so a card count or an export
can raise a cell and never lower it. A WiGLE total stands for its whole
square and is shared among the cells by land use.

Only numbers are kept. Network names and hardware addresses are used in
memory to count each network once and are never written, logged or shown.
The WiGLE token goes to the helper in its environment. **Remember on the
box** saves a new account only after WiGLE answers at least one tile request.
If every tile came from the cache, any existing account stays unchanged.
Only the sdrbox user can read `/var/lib/sdrbox/wigle.json`
(`$SDRBOX_WIGLE_FILE`). Backups exclude it. **Forget the account** deletes it.

#### Let the card look again

NetworkManager lets people who are logged in at the box start a scan, and no
service. sdrbox then counts the card's last list and says that it is some minutes
old. A list with only the network the box is connected to is refused, because it
says nothing about the place. To let sdrbox start a scan:

```sh
sudo tee /etc/polkit-1/rules.d/50-sdrbox-wifi.rules >/dev/null <<'EOF'
polkit.addRule(function (action, subject) {
  if (action.id === "org.freedesktop.NetworkManager.wifi.scan" && subject.user === "sdr")
    return polkit.Result.YES;
});
EOF
```

The rule allows this one action. Without NetworkManager (`iw` only) the kernel
lists what the card heard in the last half minute, and only root can start a scan.

The card count works on a real box with NetworkManager. Not tried yet for real
([#276](https://github.com/fantuznet/SDR-revival/issues/276)):

- The count without NetworkManager. The box reads what `iw` 6.7 and 6.17 print
  about made-up networks, hidden and 6 GHz ones among them, but no card was asked.
- The import of a phone's export. The box reads a file of made-up networks
  written the way the app's source code of December 2026 writes it (format 1.6).
- The WiGLE account, tested with saved answers only.

A card counts only the bands that it and its driver support. The BCM4331 of a 2012
iMac hears 2.4 GHz only with Debian's `b43` driver, so networks that only use 5 GHz
are missing from its count. The panel says so next to the number when `iw` or
NetworkManager names the card's bands. `/usr/sbin/iw phy` lists its frequencies.

The [`wifi-census` invention](inventions.md#wifi-census) counts devices
(clients) around the box. It is not a source for this map.

### Got once per area, kept

`rfmap fetch` (or **Get open data for this area** in the dashboard's
[RF map panel](dashboard.md#open-data-for-the-area)) asks Overpass once for
the square around the place (`--radius`, 1 to 40 km) and keeps the answer
as one area in `rfmap/areas/`, with its box, when and from where. Areas
add up: a map uses every area that overlaps it, each OpenStreetMap element
once, so the map is computed from the box's own copy, offline too. If
overpass-api.de is busy or unreachable, the box asks
`overpass.private.coffee`. An answer cut short by the server's time or
memory limit is refused, since it would leave quiet-looking holes. Overpass
requests run only when you ask for an area or refresh one (the panel
suggests it after 90 days). `rfmap data` lists the areas and imports,
`rfmap forget AREA` (or a register's ID, `transmitters`,
`opencellid`, `wifi`) drops one.
A single `rfmap/overpass.json` from older versions still counts as an area.

Imports add to what is there; `--replace` starts that kind afresh. For a
box that is never online:

```sh
python3 -m sdrdsp rfmap query --lat 46.5 --lon 7.0 --radius 15k > area.overpassql
# on any computer: paste it at https://overpass-turbo.eu, Export > raw data (JSON)
python3 -m sdrdsp rfmap import overpass area.json
```

sdrbox runs sdrdsp as its own user (`sdr`), whose store is
`/var/lib/sdrbox/context/rfmap`. Run by hand as another user, `rfmap
fetch` keeps the data in that user's `~/.cache/sdrdsp/context` unless
`--dir /var/lib/sdrbox/context` (or `$SDRDSP_CONTEXT`) says otherwise, and
the dashboard does not see it: getting the data from the panel avoids that.

## Regional repeaters and survey profiles

### Find nearby repeaters without a CSV

1. Save the box position. In **Spectrum & RF → RF map**, open
   **HAM repeaters and sites**. Leave **Plot sites** checked.
2. Choose **Download HearHam** for a single download or **Enable daily
   updates** to keep the directory current. Enabling downloads a copy if
   the box has none or the previous download is at least 24 hours old.
   On a map in or near Austria the same buttons appear for the ÖVSV's list.
3. The map immediately plots entries in the selected square. Try **All
   bands** and a larger radius if the area looks empty. Selecting an output
   updates the map frequency. The map can show sites without any terrain,
   noise readings or other open data.
4. [Ham radio → Nearby repeaters](ham-info.md#nearby-repeaters) lists
   outputs within 100 km of the box, including those outside the map.
   Give the panel up to a minute to refresh after a download.

[HearHam](https://hearham.com/repeaters) permits online and offline use
of its directory in applications. Each download requests the same
[worldwide feed](https://hearham.com/api/repeaters/v1) (about 10 MB).
The provider sees the box's public network address. Coordinates, map
bounds, callsign searches and local logs stay on the box for this lookup.
Moving the map or changing the station position reuses the saved data.
Positions are approximate. The box keeps the callsign, location, output
and input frequency, tones, DMR colour code and mode for public entries
marked operational with no listed restriction. Only reception at your site
can establish what you can hear.

The Austrian society ÖVSV publishes its
[repeater database](https://repeater.oevsv.at/) through an
[open interface](https://github.com/oevsv/repeater-db), under CC BY 4.0. The
box fetches its two lists whole, transmitters and places, and keeps the active
voice repeaters and beacons. Sysops and comments are not kept. For Austria it
is the better list, so a HearHam entry with the same callsign and output
within 20 km of an ÖVSV one is left out. Which other national lists allow
this, and which do not, is in
[ham-info.md](ham-info.md#where-the-lists-come-from-by-country).

Daily updates are off by default. Once enabled, the dashboard service
checks for a due download after a restart and refreshes the cache even
with the browser closed. It pauses without a saved position, in simulation,
with saved space weather responses or with `--spacewx-offline`. A failed
refresh keeps the last good copy. The box starts at most one refresh
per hour. If a connection times out, resets or loses its route before a
response arrives, it retries once within the same 45-second limit.
**Stop daily updates** keeps the offline copy. **Forget
HearHam** stops updates and removes that copy. Neither changes your
manual entries, OpenStreetMap areas or survey readings. The ÖVSV's list has
its own switch and its own hour (`GET` and
`POST /api/rfmap/hearham?action=refresh|enable|disable|forget`,
the same with `oevsv`).

### OpenStreetMap and local directories

**Get open data for this area** sends the selected map bounds to
OpenStreetMap's Overpass service. **Refresh this area** updates an older
download. These requests remain manual. Local contributors sometimes
record an explicit `communication:amateur_radio:repeater:frequency_out`.
The map uses this output where the units are clear. Sites tagged only as
amateur radio locations stay visible with an unknown output. The map
never infers a receive channel from a mast frequency or a repeater input.
For a site with a single output it also reads the documented
[`:shift`, `:ctcss`, `:dcs` and `:toneburst`](https://wiki.openstreetmap.org/wiki/Key:communication:amateur_radio:repeater)
tags. A site tagged `communication:amateur_radio:beacon` is shown as a beacon
without a frequency, because no tag for that is documented.

Open **HAM repeaters and sites → Import repeater CSV…** to add a local
club or regulator directory that you have permission to use. Supply the
**output** frequency heard by the receiver, in MHz. Use a UTF-8 file
with a header, decimal degrees and optional mode. Here is a fictional
example with two bands and a beacon.

```csv
callsign,lat,lon,freq_mhz,mode,shift_mhz,tone,cc,kind
TEST-1,46.51,7.01,145.625,FM,-0.6,88.5,,
TEST-1,46.51,7.01,439.500,DMR,-7.6,,1,
TEST-2/B,46.60,7.20,10368.900,CW,,,,beacon
```

These columns are optional, and an empty cell means unknown:

| Column | Content |
| --- | --- |
| `mode` | text of up to 24 characters |
| `shift_mhz` | input minus output, with its sign (also `offset_mhz`) |
| `input_mhz` | the input itself, instead of a shift (also `rx_mhz`) |
| `tone` | what opens it: CTCSS in Hz, `D023N` or `D023I` for DCS, `1750` for a tone burst (also `ctcss`) |
| `tone_out` | the tone that the repeater sends |
| `cc` | DMR colour code, 0 to 15 (also `color_code`) |
| `kind` | `beacon` for a beacon, which may be up to 250 GHz; else empty or `repeater` |

The CLI equivalent is `sdrdsp rfmap import repeaters sites.csv`.
The limit is 2 MiB per file and 10,000 listings after merging. A bad
row rejects the import before replacing the existing list. A row without
any position is left out, and the import says how many were.

The CSV that you download yourself from
[ukrepeater.net](https://www.ukrepeater.net/) goes in as it is: `txMHz` is the
output, `rxMHz` the input, and the columns `ANALOG`, `DMR`, `DSTAR` and
`FUSION` make the mode. An unclear row in it is left out too, not refused.
Its columns are known from other programs that read it. The real file has not
been tried here.

Records match on callsign, output frequency and coordinates rounded to
five decimal places. **Kept areas → Forget** removes the imported directory.
OpenStreetMap data stays with the downloaded area. When the callsign,
output and rounded coordinates match, your CSV takes precedence, then
OpenStreetMap, then the ÖVSV, then HearHam. Different outputs at a shared site stay separate.

- Diamonds show up to 256 listings inside the map square. In dense
  areas, exact matches have priority, then the closest remaining sites.
  Gold marks the selected frequency, cyan another output and violet a
  site without a known output. The table and hover labels identify each
  source. Use the table for overlapping markers or on touch screens.
- Filter by **All bands**, **Current band** or **Exact frequency**.
  The band filter uses broad international ranges for browsing. Check
  local band plans separately. Selecting an output changes the map and
  checks receiver availability. It neither starts a capture nor transmits.
- Use **Measure here** at the receiver's actual position. **Survey profile**
  lists the latest 64 frequency and receiver setups in the map square,
  with the reading count, median, most recent floor and any clipping
  warning. Select a frequency to revisit it. A reading covers 1 MHz and
  cannot identify a specific transmitter.
- Imported listings never add invented power to the noise model.
  Simulated readings remain labelled in profiles and CSV exports. When a
  band contains real readings, the heatmap excludes simulated points.

## Measured points

Open data says where noise *should* be; readings say where it *is*.
`sdrdsp.rfmap.measured` keeps noise-floor readings (dBFS from `sdrdsp
noisemap`, with radio, gain, place and time) in `rfmap/measurements.json`
and bends the estimate towards them: per group (same radio, gain and gain stages, antenna label, power state and band)
each reading's residual against the estimate for its exact place (20 m from a
power line that is far more than the average of the map cell), minus the group's median,
is spread with a Gaussian of a few cells (at least 700 m) and added to
`noise_db`; the score is recomputed from it. A group needs two readings to
say anything relative. The dashboard takes readings ("Measure here", a
walking survey) and imports or exports them as CSV
([dashboard.md](dashboard.md#measured-points-a-real-survey)); the layer
`measured_db` shows the readings alone, against their median.

## Layers

All layers are for one receive frequency (`--freq`):

| Layer | How |
| --- | --- |
| `manmade_db` | ITU-R P.372 man-made noise for the environment category (city, residential, rural, quiet rural) derived from land use around each cell, in dB above thermal noise |
| `lines_db` | Power lines, electrified railways, trams, substations, wind turbines and solar plants, [averaged over the cell](#what-a-cell-stands-for) ([what the levels rest on](#power-lines-railways-and-plants)) |
| `lines_high_db` | The loudest spot of the cell, at the upper end of what is known. Not part of `noise_db` |
| `noise_db` | Power sum of thermal, man-made, `lines_db` and galactic noise ([the floor](#the-noise-floor)) |
| `spot_db` | The same at the very middle of the cell. In `sdrdsp rfmap map` only |
| `inband_dbm` | Strongest transmitter whose band covers the frequency, at an isotropic antenna; with `--terrain` the DEM shadows it |
| `overload_dbm` | Total power of strong transmitters in any band a wideband SDR sees (FM, DAB, TV, mobile): above about -30 dBm an RTL-SDR or HackRF starts making intermodulation products |
| `wifi_per_km2` | WiFi networks per km², counted or typical of the land use ([WiFi networks](#wifi-networks)) |
| `wifi_counted` | The same, only where somebody counted |
| `score` | 0 (bad) to 1 (quiet), from the noise above the quietest possible at this frequency, overload and in-band occupancy |

### What a cell stands for

At 15 km radius a cell is 500 m wide, at 40 km up to 2 km. A line is loud within some 100 m.
So the map does not take its level at the middle of the cell, where it would show up in some
cells and be missed in the next:

- **The layers and the score** use the average power over the cell. It is the same wherever
  the line runs in the cell, and a coarse map is the average of a fine one. Right beside the
  line it is louder.
- **The upper end** (`lines_high_db`) is the loudest spot of the cell.
- **The map centre and the strip of bands** use the distance from that very spot, because
  the page says how noisy it is there.
- **Quiet places** are named by the middle of their cell. They count the louder of that spot
  and the average. The table says so where a line or plant in the cell can be much louder:
  look at the street map and keep away from it.

Lines of one kind count by the nearest one, not as a sum. OpenStreetMap cuts a line into
many pieces and has every track of a station, and one train makes the noise. Turbines, plants
and substations add up.

The averages were compared with 160,000 spots per cell for made-up lines, turbines and plants:
within 0.6 dB for cells up to 500 m and 1 dB for cells up to 1.3 km. A station 60 m wide in
such a large cell came out 1.4 dB too low.

### The noise floor

All levels are above thermal noise at 290 K (`kT0b`). `noise_db` starts with thermal noise
once, because a receiver with a noise figure of 3 dB adds that much
([ITU-R P.372-18](https://www.itu.int/dms_pubrec/itu-r/rec/p/R-REC-P.372-18-202609-I!!PDF-E.pdf),
equation 1, without loss in antenna and cable). What is not there adds nothing. So a quiet
place has 0 dB on 23 cm and at 1090 MHz.

- **Man-made noise** is `c - d log f` of its table 1. The curves are valid up to 250 MHz,
  the one for quiet places not that far. Above that the map draws them on. They fall below
  thermal noise at 75 MHz (quiet rural), 270 (rural), 410 (residential) and 590 MHz (city).
- **Galactic noise** is `52 - 23 log f`. P.372 says that it does not reach the ground below
  the critical frequency of the ionosphere (foF2), and stays below the formula up to three
  times foF2. The map assumes 7 MHz for foF2: nothing below that, the whole formula from
  21 MHz on, and part of it between them. In truth foF2 changes from some 3 to 12 MHz with
  the hour, the season and the sun. At night the 40 m band can have more galactic noise than the map says.

### Power lines, railways and plants

The panel lists each kind on the map with its estimate at 30 m, the range around it,
an upper bound where one is known, and what it rests on. A cell shows its estimate and
the upper end (`lines_high_db`). Noise and score use the estimate alone. In dB above
thermal noise, at 30 m:

| | 1.8 MHz | 3.6 MHz | 7.1 MHz | 14.2 MHz | 28.5 MHz | 145 MHz | Rests on |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Line of 380 kV | 68 (63 to 88) | 53 (48 to 73) | 37 (32 to 57) | 23 (18 to 43) | 10 (5 to 30) | none | formula |
| Line below 200 kV | 72 (62 to 82) | 64 (54 to 74) | 56 (46 to 66) | 47 (37 to 57) | 39 (29 to 49) | 19 (9 to 29) | measured |
| Railway, tram, trolleybus | 63 (53 to 83) | 52 (42 to 72) | 41 (31 to 61) | 29 (19 to 49) | 18 (8 to 38) | none | measured |
| Substation of 110 kV | 62 (47 to 77) | 53 (38 to 68) | 44 (29 to 59) | 33 (18 to 48) | 19 (4 to 34) | none | limit |
| Wind turbine, solar plant | 91 (76 to 106) | 85 (70 to 100) | 64 (49 to 79) | 58 (43 to 73) | 42 (27 to 57) | 16 (1 to 31) | limit |
| Rural surroundings (P.372) | 60 | 52 | 44 | 35 | 27 | 7 | |

At 7 MHz a line below 200 kV fades into rural noise after some 240 m, a wind turbine
after 260 m (at most 610 m), a railway after 20 m (up to 160 m). A
[measured walk](#measured-points) settles it for your place.

**Measured** and **formula** come from a published level. **Limit** means that only an
emission limit is published: the source makes at most that much. The map then takes
15 dB less, because the German regulator found wind turbines [10 to 20 dB below the
limit](https://arxiv.org/abs/1812.04731). For substations and solar plants the 15 dB is an
assumption. **Guess** means that nothing usable was found.

| Kind | Published level | Fall with distance |
| --- | --- | --- |
| Lines from 200 kV | [CISPR TR 18-3](https://cdn.standards.iteh.ai/samples/16820/66748a6724584166a916836e12560971/CISPR-TR-18-3-2010.pdf), 5.3: `3.5 g + 12 r - 30` dBµV/m, quasi-peak in 9 kHz, at 0.5 MHz, 20 m from the conductor, in fair weather. Usual lines are assumed: gradient `g` 15.5 kV/cm and radius `r` 1.6 cm at 380 kV, 14.5 and 1.4 at 220 kV | 33 dB per decade and the fall with frequency from [LWA memo 168](https://leo.phys.unm.edu/~lwa/memos/memo/lwa0168.pdf) |
| Lines from 1 to 200 kV | [OT Report 74-38](https://its.ntia.gov/publications/download/ot-74-38.pdf), 4.1.2: mean of five 115 kV lines in Colorado, rms, 16 m away, 0.25 to 250 MHz, falling 27.7 dB per decade of frequency. [NTIA Report 96-330](https://its.ntia.gov/publications/download/TR-96-330_Revised.pdf) extends it to about 0 dB at 1 GHz, so 83 dB at 1 MHz | At 102 MHz such a line equals business, residential and rural noise at 130, 180 and 240 m: 13.5 dB per decade up to 240 m, then 36 |
| Railways, trams, trolleybuses | [NBSIR 82-1669](https://www.govinfo.gov/content/pkg/GOVPUB-C13-aa16907301110bf3aa3f93b502ece457/pdf/GOVPUB-C13-aa16907301110bf3aa3f93b502ece457.pdf): metro cars at full power, 16 m, 10 kHz: 10 dB above the ambient from 1 to 3 MHz, 5 dB from 4 to 7 MHz, only short impulses above 8 MHz | [EN 50121-2](https://cdn.standards.iteh.ai/samples/61981/9a26d7f065ec44e19db3d2c2d880ad29/SIST-EN-50121-2-2017.pdf): 36, 33, 24 and 20 dB per decade, changing at 0.4, 1.6 and 110 MHz |
| Substations from 76 kV | Limit: [ICES-004](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/sites/default/files/attachments/2022/ICES-004i5-EN.pdf), table 2, by voltage, quasi-peak in 9 kHz, 15 m from the fence, 0.15 to 30 MHz, fair weather | Its table 3: 30 dB per decade |
| Smaller substations, and transformer kiosks mapped without a voltage (`substation=minor_distribution`) | Guess: 30 dB at 30 m and 1 MHz | Guess: 16 dB per decade |
| Wind turbines, solar plants | Limit: CISPR 11, table 20, class A on site, over 20 kVA, quasi-peak, 30 m away: 13.5, 3.5, -11.5 and -21.5 dBµA/m in 9 kHz, changing at 0.49, 3.95 and 20 MHz, then 30 dBµV/m in 120 kHz up to 230 MHz and 37 up to 1 GHz ([Chinese draft with the text of the 2024 edition](https://www.ylzbzz.org.cn/uploadfile/2024/0719/20240719051135158.pdf)) | 20 dB per decade, as the standard says, and 40 from five wavelengths or 100 m on. That agrees within 2 dB with [table 1 of Hoefsloot’s TNO white paper (2023)](https://repository.tno.nl/SingleDoc?docId=65476) for 160 MHz |
| Wind turbines from 600 MHz | [ECC Report 321](https://docdb.cept.org/download/0ccdddf8-5803/ECC%20Report%20321.pdf): the strongest of 14 turbines, rms from about 150 m: -147 dBW/Hz at 610 MHz, -150 at 1413 MHz. That is below thermal noise at 30 m | As above |

The conversions, all in `sdrdsp/rfmap/linenoise.py`:

- Magnetic to electric field: +51.5 dB (377 Ω). Close to a source, below some
  MHz, this is a convention of the standards and no physics.
- Field strength to dB above thermal: P.372, `Fa = E - 20 log f - 10 log b + 95.5`, with
  `E` in dBµV/m, `f` in MHz and the bandwidth `b` in Hz.
- Quasi-peak to mean (rms): 10 dB less for corona and sparks (LWA memo 168), nothing for
  converters, which send steady carriers.

Read the levels with this in mind:

- **Lines below 200 kV** are loud because of sparks at loose or dirty parts. The report
  says that the state of a line matters more than its voltage, and that lines of lower
  voltage are often noisier. A line in good order can be silent. The five lines
  were measured before 1974. Lines below 1 kV count as silent.
- **Lines from 200 kV** have only their corona noise in the map. Heavy rain adds 17 to 25 dB
  (CISPR TR 18-3, 5.2), which is the upper end. A cracked insulator or a loose fitting can
  be much louder, also on VHF.
- **Railways** are quiet between trains. The report has no number for its ambient noise, so
  the map takes the rural noise of P.372: the true level may be higher.
  Sparks at the pantograph are short and strong. A
  [3 kV train at 50 km/h](https://www.mdpi.com/2079-9292/11/16/2554) reached peaks of
  41.3 dBµA/m at 1.76 MHz and 10 m, some 70 dB above this estimate. The limit of
  EN 50121-2 is a peak too and higher still. The panel shows it as "at most … in short peaks".
  Its values (75 dBµA/m at 150 kHz to 25 at 30 MHz, for the loudest class) were read from
  the text of a [preview](https://webstore.ansi.org/preview-pages/DS/preview_M313309CURES.pdf)
  and not checked in the drawing.
- **Solar plants:** at a [plant of 20 MW](https://iris.uniroma1.it/retrieve/c0d26d4b-83c8-49ee-bd83-9a905d58327b/Stracqualursi_EMC%20Issues%20in%20High-Power_2024.pdf)
  everything below 30 MHz was "always well below the limits" at 30 m.
- **Substations and solar plants** over 20 m across count from their outline, because the
  limits count from the fence. Inside, the level is the one at the fence. The outline is
  simplified to at most 64 points, and a plant of very many parts gets one ring around all
  of them. Wind turbines and small substations are points.
- **Old downloads** have no outline for large sites that are mapped as a relation
  (several parts, or with a hole). Such a site stays a point in the middle: beside the
  fence of a solar plant 300 m wide that is 14 to 18 dB too low. The panel says how many
  there are on the map. **Refresh this area** gets their outlines. The new query follows
  Overpass's documentation and was not run against a public server yet.

Nobody has compared these levels with a radio beside a known source yet.

#### Looked through without a usable level

So that nobody has to search again (December 2026). Many reports have their levels only in
drawings, which were not readable here. Someone with the drawings could still use the first three.

| Report | Why it does not help |
| --- | --- |
| [FOI-R--5308--SE](https://foi.se/rest-api/report/FOI-R--5308--SE) (Sweden, three roofs with optimisers, 20 to 266 m) | Levels in drawings. The text says 10 to 15 dB above the surroundings on short wave at 20 to 37 m |
| [Kroner and others, 2024](https://www.mdpi.com/1996-1073/17/8/1893) (roofs at 10 m, 0.15 to 30 MHz) | Counts of peaks above the background and the limit |
| [Railways from 9 to 150 kHz](https://www.mdpi.com/1996-1073/17/19/4951) (Sweden, 2024) | Below the bands of this map, levels in drawings |
| [Review of rail standards](https://www.mdpi.com/1996-1073/14/3/759) (Mariscotti, 2021), environmental reports of DART+, MetroLink and California's high-speed rail | Methods and limits, no levels |
| [115 kV lines at Pueblo](https://rosap.ntl.bts.gov/view/dot/10442) (1972, 166 to 407 MHz) | A scan without text. The summary has one level, -40 dBm in 1 MHz beside a noisy line, without a distance |
| Pakala and Chartier, 1971 (2.4 to 800 kV) | Behind a paywall. Two values quoted by NTIA, for sparks on 4 and 69 kV, fit within the range |
| Hannover's papers on wind turbines, e.g. [2019](https://ars.copernicus.org/articles/17/19/2019/) | Uncertainty and simulation, no levels |
| [LOFAR and wind turbines](https://www.ursi.org/proceedings/procAT18/papers/brentjenswindturbines.pdf) | Special quiet turbines, 35 dB and more below the usual limit |
| [BAKOM on solar plants](https://www.bakom.admin.ch/dam/de/sd-web/7M6BjUN2TyCI/St%C3%B6rungen%20von%20Funkdiensten%20durch%20Photovoltaikanlagen.pdf), the Dutch regulator's report on inverters (2023) | No levels in the first; the second could not be opened |

### Towns

At HF, man-made noise dominates: a quiet rural site is about 20-25 dB
quieter than a town at 7 MHz. Expect towns to be noisier on HF than the map
says. The [ITU-R P.372](https://www.itu.int/rec/R-REC-P.372) curves know
nothing of today's switching supplies, and
[measurements at 54 homes in the Netherlands](https://research.utwente.nl/en/publications/measurement-methodology-and-results-of-measurements-of-the-man-ma/)
found up to 14 dB more on average in densely built areas, and more than the
curves in residential ones too. At VHF and up, galactic and
receiver noise take over and strong nearby transmitters (overload) matter
more. `rfmap map --layer overload_dbm` shows where a broadcast filter is
needed ([rf-frontend.md](rf-frontend.md)). To export the strongest
modelled in-band signal from the local dataset, use the same layer for
both outputs. A value of -200 dBm marks cells without a modelled source.

```sh
sdrdsp rfmap map --freq 145M --layer inband_dbm --svg inband.svg --tif inband.tif
```

### Rooftop solar

The map has no layer for solar roofs, for two reasons:

- The roofs that OpenStreetMap knows are
  [few and unevenly mapped](https://arxiv.org/abs/2607.25153). A village with a keen mapper
  would look noisy and its neighbour quiet.
- One roof is not like the next, nor like itself a year later. A Swiss amateur measured one
  with optimisers from 75 m away
  ([HBradio 5/2017](https://uska.ch/de/download/hbradio-5-2017/), page 11,
  peak readings in 1.8 kHz, field strength from a beam with a known antenna factor):

| At 21 MHz, 75 m from the roof | Field in 1.8 kHz | Above thermal noise |
| --- | --- | --- |
| Before the repair, strongest carrier | 35.5 dBµV/m | 72 dB |
| Before the repair, between the carriers | 5.5 to 15.5 dBµV/m | 42 to 52 dB |
| After the repair | -4.5 to 3.5 dBµV/m | 32 to 40 dB |
| At night | -4.5 to -1.5 dBµV/m | 32 to 35 dB |
| Residential area in P.372 | | 36 dB |

So such a roof can bury the 15 m band for a station 75 m away, or add next to nothing.
[Systems with optimisers](https://www.mdpi.com/1996-1073/17/8/1893) are the ones to look for. A
[measured walk](#measured-points) on a sunny day and one after dark tell them apart. Residential
areas get no general allowance either: the Dutch measurements above are of all household noise
together, and nobody has published the part of the roofs in it.

## Sites and TDOA nodes

`rfmap sites` lists the quietest cells at least `--min-sep` metres apart
inside the radius, with why each scores as it does. `rfmap tdoa` picks
node sites for locating transmitters ([tdoa.md](tdoa.md)): it starts at
the quietest candidate and adds the one that most lowers the median
position error over the area (the same expected-error model as
`sdrdsp tdoa plan`), penalising noisy sites. `--toml` writes a nodes-file
skeleton; check access, power and network at each site before using it.
