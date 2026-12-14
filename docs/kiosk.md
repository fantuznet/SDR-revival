# Touch kiosk and screensaver

A small screen next to the box shows the dashboard full screen, made for
fingers: receivers with big Start and Stop buttons, the latest decodes, a
map of the positions heard, the spectrum and the box's health. After two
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

| Screen | How it connects | Setting |
| --- | --- | --- |
| Raspberry Pi Touch Display, 7", first model (800x480) | DSI ribbon; power from the Pi's GPIO or the driver board's micro-USB | none (`panel=auto`) |
| Raspberry Pi Touch Display 2, 5" or 7" (720x1280, portrait) | DSI ribbon | none; `rotate=90` or `270` to use it landscape |
| HDMI screen with USB touch (Waveshare, generic 5" to 10") | HDMI for the picture, USB for touch and often power | none; `video_mode=1024x600@60` if the picture is wrong |
| Small SPI screen on the GPIO header (3.5" type) | 40-pin header | `panel=spi`, `spi_overlay=<its overlay>` |
| Any monitor, no touch | HDMI | `kiosk=on` (a mouse works too, `cursor=1`) |

Raspberry Pi OS and Ubuntu both detect the official DSI panels by
themselves (`display_auto_detect=1` in `config.txt`). Third-party DSI panels
(Waveshare DSI and similar) need their maker's overlay: add their
`dtoverlay=` line to `config.txt` by hand and keep `panel=auto`, which leaves
your lines alone.

SPI screens need a DRM driver overlay (the kind that makes a `/dev/dri/card`
device, such as `piscreen` or `mipi-dbi-spi`). Old framebuffer-only drivers
(`fbtft`, `/dev/fb1` only) cannot show the kiosk: cage draws through DRM.
These screens are slow for anything that moves; expect the waterfall and the
slide fades to stutter.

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
the display lines change (`panel`, `touch_params`, `spi_overlay`), it writes
them into a marked block at the end of `config.txt` and reboots once; your
own lines in `config.txt` are kept, and the old file stays as
`config.txt.sdr-kiosk.bak`. On a PC, edit `/etc/sdr-box/kiosk.conf`
directly. Each value is checked; a bad one is ignored and logged
(`journalctl -u sdr-kiosk-setup`).

| Setting | Default | What it does |
| --- | --- | --- |
| `kiosk` | `auto` | `auto`: start when a display and a touch screen are connected (a USB touch panel gets 20 s to appear); `on`: always; `off`: never (the text console stays) |
| `panel` | `auto` | `auto`, `dsi7`, `dsi7-v2`, `dsi5-v2`, `hdmi`, `spi` (see above) |
| `rotate` | `0` | `90`, `180`, `270`: the picture and the touch turn together |
| `touch_params` | | options for the `dsi*` overlays, such as `invx,invy` or `swapxy` |
| `spi_overlay` | | overlay with its options for `panel=spi`, such as `piscreen,speed=24000000` |
| `video_mode` | | force a mode, such as `1024x600@60` |
| `url` | `http://127.0.0.1:8080/kiosk` | what to show: this box, or another box, such as `http://sdrbox.local:8080/kiosk` |
| `token_file` | `/etc/sdrbox/token` | the dashboard token, when the dashboard has a login |
| `mode` | `ui` | `ui`: touch screens with the screensaver after `idle`; `screensaver`: rolling data only; `ui-only`: never the screensaver |
| `idle` | `120` | seconds without a touch before the screensaver (`0`: never) |
| `slide_seconds` | `12` | seconds per screensaver slide |
| `slides` | all | which slides and in what order: `overview,decodes,map,waterfall,activity,system` |
| `control` | `1` | `0`: look only, no Start and Stop buttons (a screen in a public place) |
| `dim` | | hours the screensaver dims, such as `23-7` |
| `cursor` | `0` | `1`: show the mouse pointer |
| `browser` | `auto` | `auto`/`webkit`: the built-in web view; `chromium` or `cog` if installed |

A Pi that is an edge node often has few decoders of its own; point `url` at
the main box to show everything there.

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
  temperature, load, memory, disk and addresses. The map is drawn on the box
  (no map tiles), so it works without internet and nothing leaves the LAN.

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

When the dashboard has a token (`sudo sdrbox token`), the kiosk service
reads it from `token_file` and passes it to the page once, in the address
fragment; the page swaps it for the login cookie and drops it from the
address. The built-in web view gets the address in its environment, so the
token never shows in the process list or the journal (the file itself is
readable by group `plugdev`). With `browser=chromium` or `cog` the address
is on the browser's command line, where local users can see it.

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
