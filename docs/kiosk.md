# Touch kiosk and screensaver

A small screen next to the box shows the dashboard full screen, made for
fingers: receivers with big Start and Stop buttons, the latest decodes, a
map of the positions heard, the spectrum (live from a free radio, or the
latest capture) and the box's health. After two
minutes without a touch it turns into a screensaver that cycles live data
(clock and counts, decodes, map, a waterfall, activity, system); a tap wakes
it.

![The kiosk on an 800x480 screen: receivers, map, and two screensaver slides](img/kiosk.png)

It is built into the Raspberry Pi images ([raspberry-pi.md](raspberry-pi.md))
and installs on any Debian 13 or Ubuntu 26.04 box with a screen:

```bash
sudo scripts/07-kiosk.sh install
```

## Which screens

Any screen the Raspberry Pi kernel can drive works, with touch over USB, I2C
or SPI. The usual ones need no setting at all; the others take one line
(`panel=<name>`) in `sdrbox-kiosk.txt`.

| Screen | How it connects | Setting |
| --- | --- | --- |
| Raspberry Pi Touch Display, 7", first model (800x480) | DSI ribbon; power from the GPIO or the driver board's micro-USB | none (`panel=auto`) |
| Raspberry Pi Touch Display 2, 5" or 7" (720x1280, portrait) | DSI ribbon | none; `rotate=90` or `270` for landscape |
| HDMI screen with USB touch (Waveshare, generic 4.3" to 10") | HDMI for the picture, USB for touch and often power | none; `panel=hdmi-1024x600` (or `-800x480`, `-1280x800`) if the picture stays black or wrong |
| Waveshare DSI panels (4.3" to 10.1", both series) | DSI ribbon | `panel=waveshare-dsi-7c`, `waveshare-touch-7c` and so on |
| Pimoroni HyperPixel (4.0, 4.0 Square, 2.1 Round) | GPIO header (DPI) | `panel=hyperpixel4` and so on |
| Small SPI screen on the GPIO header (2.8" to 3.5") | 40-pin header | `panel=spi-piscreen`, `spi-pitft35`, `spi-pitft28c`, or `panel=spi` with `spi_overlay=` |
| Anything else the kernel has an overlay for | any | `panel=custom` with `overlays=<overlay,options>;<overlay,options>` |
| Any monitor, no touch | HDMI | `kiosk=on` (a mouse works too, `cursor=1`) |

The named panels and what they write are in
[image/kiosk/panels.txt](../image/kiosk/panels.txt); on a box,
`/usr/lib/sdr-box/kiosk/sdr-kiosk --list-panels` lists them. A new model is
one line there, or `panel=custom` without any change to the software. CI
checks that every overlay the list uses is on the boot partition of both Pi
images.

How the combinations are handled:

- **Touch over USB** (most HDMI panels): found whenever it appears, also
  after boot or when the panel powers up late; the kiosk then starts by
  itself (a udev rule). Controllers that report themselves as a "tablet"
  (eGalax, ILITEK and other single-touch ones) count as touch screens.
- **HDMI panels without good screen data (EDID)**: the `hdmi-*` panels and
  `video_mode=` put the mode on the kernel command line (`cmdline.txt`),
  forced on, so the screen lights even when it reports nothing. The HDMI
  port is HDMI0 (next to the power socket on a Pi 4); `output=HDMI-A-2`
  for the other.
- **Two screens** (a panel and a monitor): the kiosk uses the panel on the
  ribbon or the GPIO header and turns the HDMI output off, so touch lands on
  the picture; `output=HDMI-A-1` (or `DSI-1`...) picks another.
- **Touch that does not line up** with the picture (mirrored, swapped, off
  by a bit): `rotate=` turns both together; `touch_params=invx,invy` or
  `swapxy` for panels with their own overlay; `touch_matrix=` (a libinput
  calibration matrix, such as `-1 0 1 0 1 0` to mirror left-right) for USB
  touch.

The **Map** tab shows everything the box placed in the last hour, the same
tracks as the dashboard's [Map page](traffic-map.md): aircraft and ships
pointing where they go, APRS stations, sensors and weather balloons, each with
its trail. **+** and **−** change how far it reaches, the third button shows
everything again, and a tap on a marker tells its name, height, speed, distance
and age. Where markers crowd, only the names that fit are written. Positions
refresh every 10 seconds while the map is on the screen.

The **Spectrum** tab has a **Live** card: tap a free radio to see its band
and waterfall as it is now, step a quarter of the span up or down, **Stop**
to let go. It runs only while that tab is open and the screen is awake (the
screensaver stops it), and a station that starts on the radio takes it back
at once ([dashboard](dashboard.md#live-spectrum)). With `control=0` only
simulated radios are offered, since a view holds the radio.

The live trace shows its current upper and lower limits in dBFS. Tap or
drag across the trace to follow one FFT bin. The yellow marker starts at
the centre and shows that bin's frequency and level as new rows arrive.
You can also move it with the pointer, the left and right arrow keys or
Home and End. Levels are limited to the displayed range and change with
automatic gain. **Floor** shows the receiver's estimated noise density
in dBFS/Hz when the spectrum stream supplies it. When samples get lost on
their way from the radio, a line above the trace says since when, how many
seconds of signal are missing and what helps
([lost samples](monitoring.md#lost-samples)).

The saved waterfall checks for new recordings every five minutes. At startup
it skips the extra scan if the box reports a complete, empty catalogue. If
the box is busy, each request gets up to two retries, waiting one to five
seconds each. Longer waits defer to the next scheduled refresh.
The initial status and feed requests share a 10-second timeout. Live updates
can start even if either stalls. A saved waterfall refresh gets 150 seconds
in total, including retries and reading the response. If it times out, the
kiosk keeps the last image and tries again on the next scheduled refresh.

SPI screens need a DRM driver overlay (the kind that makes a `/dev/dri/card`
device; the named `spi-*` panels add `drm`). Old framebuffer-only drivers
(`fbtft`, `/dev/fb1` only) cannot show the kiosk: cage draws through DRM.
These screens are slow for anything that moves; expect the waterfall and the
slide fades to stutter.

## Wall view

For a spare monitor, a television or an old tablet that nobody touches:
`https://<box>:8080/kiosk?mode=wall` shows everything at once. On the left is the map
of the last hour, on the right each radio with its station, what the health check complains
about, and the newest decodes. At the top are the time and the counts. There is nothing to
press on it, it starts and stops nothing, and it never opens a radio.

![The wall view: map, radios and newest decodes on one screen](img/wall-view.png)

- Letters grow with the screen, so a large one can be read from across the room. On an
  upright screen the map stands above the lists.
- Everybody in the room can read it, so the text of pager messages and of ACARS stays off it.
- When the box no longer answers, a red note says since when. What stands around it is
  the last that came.
- `&dim=23-7` darkens it from 23:00 to 7:00. Every five minutes the picture moves by a few
  pixels, so that nothing burns in.
- Over HTTPS most browsers keep the screen awake for it. Otherwise turn off the screen
  saver of that computer.
- With a [login token](#login-token) add `#token=<token>` once. The page removes it from
  the address and stays logged in. That screen's browser can then open the whole
  dashboard, so choose one that you trust with it.
- On a Raspberry Pi with the kiosk, `mode=wall` in `sdrbox-kiosk.txt` starts it at boot.

It ran in a browser against simulated radios so far, not on a real wall screen.

## Turn it on, off, or pick the panel

On a Pi, open `sdrbox-kiosk.txt` on the SD card's boot partition from any
computer and remove the `#` in front of the lines you change:

```ini
kiosk=on
rotate=180
mode=screensaver
dim=23-7
```

At every boot the Pi copies these lines to `/etc/sdr-box/kiosk.conf`. When
the display lines change (`panel`, `touch_params`, `spi_overlay`,
`overlays`, `video_mode` of an HDMI panel), it writes them into a marked
block at the end of `config.txt` (and the mode into `cmdline.txt`) and
reboots once; your own lines are kept, and the old files stay as
`*.sdr-kiosk.bak`. On a PC, edit `/etc/sdr-box/kiosk.conf`
directly. Each value is checked; a bad one is ignored and logged
(`journalctl -u sdr-kiosk-setup`).

| Setting | Default | What it does |
| --- | --- | --- |
| `kiosk` | `auto` | `auto`: start when a display and a touch screen are connected (a USB touch panel gets 20 s to appear); `on`: always; `off`: never (the text console stays) |
| `panel` | `auto` | a name from [panels.txt](../image/kiosk/panels.txt) (see above), `spi` or `custom` |
| `rotate` | `0` | `90`, `180`, `270`: the picture and the touch turn together |
| `touch_params` | | options for the panel's own overlay, such as `invx,invy` or `swapxy` |
| `spi_overlay` | | overlay with its options for `panel=spi`, such as `piscreen,drm,speed=24000000` |
| `overlays` | | for `panel=custom`: overlays with options, `;` between them |
| `video_mode` | | force a mode, such as `1024x600@60` (with an HDMI panel also at boot) |
| `output` | `auto` | the screen to use when several are connected: `auto` (a panel before HDMI), `DSI-1`, `HDMI-A-1`, `HDMI-A-2`... |
| `touch_matrix` | | libinput calibration matrix for USB touch, six numbers |
| `url` | `https://127.0.0.1:8080/kiosk` | what to show: this box, or another box, such as `https://sdrbox.local:8080/kiosk` |
| `token_file` | `/etc/sdrbox/token` | the dashboard token, when the dashboard has a login |
| `tls_ca_file` | `/etc/sdrbox/tls/server.crt` | exact certificate/CA used to verify HTTPS; for another box, securely copy and pin that box's certificate here |
| `mode` | `ui` | `ui`: touch screens with the screensaver after `idle`; `screensaver`: rolling data only; `ui-only`: never the screensaver; `wall`: the [wall view](#wall-view) |
| `idle` | `120` | seconds without a touch before the screensaver (`0`: never) |
| `slide_seconds` | `12` | seconds per screensaver slide |
| `slides` | all | which slides and in what order: `overview,decodes,map,waterfall,activity,system` |
| `control` | `1` | `0`: look only, no Start and Stop buttons (a screen in a public place) |
| `dim` | | hours the screensaver dims, such as `23-7` |
| `cursor` | `0` | `1`: show the mouse pointer |
| `browser` | `auto` | `auto`/`webkit`: the built-in web view; `chromium` or `cog` if installed |

A Pi that is an edge node often has few decoders of its own; point `url` at
the main box to show everything there. Its own default certificate is never
trusted for a remote URL. Copy the main box's certificate over a trusted
channel and set `tls_ca_file` to that copy; the launcher passes an exact SPKI
pin to Chromium and a CA file to WebKit/Cog/curl rather than disabling
certificate checks.

Automatic token login is available only with the default WebKit view, which
receives the fragment through a private environment variable and immediately
exchanges it for an HttpOnly cookie. Chromium and Cog require manual login:
their URL is visible in the process list, so the launcher deliberately never
puts a bearer token there.

## What runs

- `sdr-kiosk-setup.service` (every boot): the boot file to `kiosk.conf`,
  and the `config.txt` block on a Pi.
- `sdr-kiosk.service`: on tty7, as the box's user, in a logind session.
  It first checks `kiosk=` and the screens (`sdr-kiosk --check`); when it
  is not needed it is skipped and the text console stays on tty1.
  Otherwise it waits for the dashboard, then runs
  [cage](https://github.com/cage-kiosk/cage), a Wayland compositor that
  shows one window full screen, with `sdr-kiosk-web` in it: a web view on
  WebKitGTK with no address bar, menus or gestures. It retries when the
  dashboard is not up and reloads if the page crashes.
- The page is `/kiosk` of the sdrbox dashboard (`sdrbox serve`). It uses the
  same API as the dashboard, plus `/api/kiosk` for the host name,
  temperature, load, memory, disk and addresses. The street map under the
  Map tab comes through the box, which keeps the tiles it fetched; without
  internet the positions are drawn on a plain background, and `sdrbox serve
  --map-tiles off` asks nobody.

The same stack on Raspberry Pi OS, Debian and Ubuntu: cage, wlr-randr and
WebKitGTK from the distribution. Ubuntu's Chromium is a snap, which cannot go
into an image; `--browser chromium` installs and uses Chromium on Debian and
Raspberry Pi OS instead.

The console stays reachable: Ctrl+Alt+F1 for tty1, Ctrl+Alt+F7 back to the
kiosk (with a USB keyboard), or SSH.

```bash
/usr/lib/sdr-box/kiosk/sdr-kiosk --status   # settings, screens, touch, what it would open
sudo systemctl restart sdr-kiosk            # after editing kiosk.conf
journalctl -u sdr-kiosk -u sdr-kiosk-setup
sudo scripts/07-kiosk.sh remove             # take it off (settings kept)
```

## Login token

When the dashboard has a token (`sudo sdrbox token`), the default WebKit view
reads it from `token_file` and receives it once through its environment in an
address fragment; the page swaps it for an HttpOnly login cookie and drops it
from the address. It never appears in the command line or journal (the file
itself is readable by group `plugdev`). Chromium and Cog accept their address
only on the command line, so the launcher deliberately does **not** append the
bearer token for those browsers; log in manually or use `browser=webkit`.

On a box with [accounts](accounts.md) the token opens everything except the
transmitter, to whoever touches the screen. Where that is too much, write
`token_file=` with nothing behind it and log in as a viewer (every 30 days).

When `url` points at another box, this box's own token is not sent there:
copy that box's token into a file and point `token_file` at it.
`sdr-kiosk --status` says whether the token is passed and why. Without a
token the page shows a login form (with a USB keyboard).

## Tested

CI runs `scripts/ci/kiosk-test.sh` on Debian 13 and Ubuntu 26.04, amd64 and
arm64: the boot-file settings and `config.txt` for each panel (bad values
refused, at most one reboot per change), the install, and cage (headless)
opening the page in `sdr-kiosk-web`. The browser tests (`sdrbox/tests_ui`)
cover the tabs, Start and Stop by touch, the look-only mode and the
screensaver. The Pi image check looks for the kiosk in both images. It has
not run on a real panel yet: the first boot with the 7" screen is part of
the hardware bring-up ([bringup.md](bringup.md)).
