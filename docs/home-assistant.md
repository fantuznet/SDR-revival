# Home Assistant and MQTT

The box can tell other programs in your home what it hears and how it is: the readings of
wireless sensors, whether each station runs and each radio is there, and new problems. It uses
MQTT, which Home Assistant, Node-RED, openHAB and many others speak. In the other direction it
can take over what [OpenWebRX+ decodes](#decodes-from-openwebrx-into-the-message-log).

All of it is off until the stations file has an `mqtt:` section.

- [What you need](#what-you-need)
- [Switch it on](#switch-it-on)
- [What Home Assistant shows](#what-home-assistant-shows)
- [Decodes from OpenWebRX+ into the message log](#decodes-from-openwebrx-into-the-message-log)
- [All settings](#all-settings)
- [Topics](#topics)
- [Safety and privacy](#safety-and-privacy)
- [When it does not work](#when-it-does-not-work)

## What you need

MQTT programs do not talk to each other but to a **broker**, a small program that passes
messages on. Mosquitto is the usual one.

- **You have Home Assistant with its Mosquitto app (add-on):** that is the broker. Make a user
  for the box in Home Assistant (Settings, People, Users).
- **You have no broker yet:** put Mosquitto on the box or on any other computer at home:

  ```bash
  sudo apt install mosquitto
  sudo mosquitto_passwd -c /etc/mosquitto/passwd sdrbox
  sudo chown mosquitto: /etc/mosquitto/passwd
  printf 'listener 1883\npassword_file /etc/mosquitto/passwd\n' | sudo tee /etc/mosquitto/conf.d/home.conf
  sudo systemctl restart mosquitto
  ```

  `mosquitto_passwd` asks for a password of your choice. Without a `listener` line, Mosquitto
  answers only programs on the same computer. If the box runs [its firewall](security.md), open
  the port for your own network: `sudo ufw allow from 192.168.1.0/24 to any port 1883 proto tcp`
  (with your network's address).

## Switch it on

Write the password into a file that only the box's service can read:

```bash
sudo install -m 640 -g plugdev /dev/null /etc/sdrbox/mqtt-password
sudo nano /etc/sdrbox/mqtt-password
```

Add this to `/etc/sdrbox/stations.yaml`:

```yaml
mqtt:
  host: 192.168.1.10          # where the broker runs
  user: sdrbox
  password_file: /etc/sdrbox/mqtt-password
```

Try it, then start the box's service again:

```bash
sudo sdrbox mqtt test
sudo systemctl restart sdrbox
```

`sdrbox mqtt test` connects, sends one message and waits until it comes back.
`sdrbox mqtt show` prints every topic with what it would hold, without connecting. The
**System** page of the dashboard then has a panel “MQTT and Home Assistant” that says whether
the box is connected, and why not. After two minutes without the broker, the Health panel says
so as well. The box tries again by itself.

## What Home Assistant shows

In Home Assistant the MQTT integration must be set up with the same broker (Settings, Devices &
services, Add integration, MQTT). Nothing else has to be typed. It needs Home Assistant 2024.11
or newer.

| Device | What it has |
| --- | --- |
| **SDR box** *name* | “Problem”, on when a health check fails, with the list of problems; one entry per station (running or not, with its radio and frequency); one per radio (connected or not); the number of messages since the start; an event for each new problem, each solved one and each [rule](maintenance.md#rules-react-to-what-the-box-hears) that fired |
| **One per wireless sensor** | temperature, humidity, pressure, wind, rain, light, soil moisture, power, energy, CO₂, dust, water level and battery, whatever the sensor sends, in the units of the Sensors panel |

A sensor appears once it was heard three times. Give it a name in the
[Sensors panel](dashboard.md) and it appears at once, with that name. Hide it there and it goes
away in Home Assistant too. Tyre sensors of passing cars stay out unless you name them. At most
200 sensors are shown. One that was not heard for an hour becomes unavailable.

For a message on your phone when something breaks, make an automation in Home Assistant with the
“Event” of the box as its trigger. The box's own [alerts](maintenance.md) do not need Home
Assistant and work beside it.

Home Assistant cannot start, stop or tune anything on the box. The dashboard can.

## Decodes from OpenWebRX+ into the message log

OpenWebRX+ decodes much by itself, some of it while nobody listens (its background decoding).
Usually that is seen only in its own window and on its own map. With one more line, the box
keeps it: it can be searched, it is on the Map, in Tracks and in the callsign log, and rules
react to it.

1. In OpenWebRX+: Settings, **Spotting and reporting**, MQTT settings. Tick **Enable publishing
   reports to MQTT**, leave **Report clients connecting to the server** off, and enter the broker
   with user and password. If the broker runs on the box, give the box's
   address in your network, not `localhost`: OpenWebRX+ runs in a container.
2. In the stations file, name the topic OpenWebRX+ reports on (its default):

   ```yaml
   mqtt:
     host: 192.168.1.10
     user: sdrbox
     password_file: /etc/sdrbox/mqtt-password
     openwebrx: openwebrx
   ```

3. `sudo sdrbox mqtt test --listen 60` says what comes within a minute.

| OpenWebRX+ decodes | In the box |
| --- | --- |
| FT8, FT4, WSPR, JT65, JT9, FST4, FST4W, Q65, MSK144, JS8 | kind `ham`: squares on the Map (layers FT8 and WSPR) and the callsign log. OpenWebRX+ reports only spots with a callsign and a locator |
| APRS, AIS, aircraft (ADS-B, UAT) | as from the box's own decoders; the same aircraft or ship at most once a minute |
| ACARS, VDL2, HFDL | kind `acars`, with the positions that some of them carry |
| Weather balloons | on the Map with height, wind and temperature |
| Sensors at 433 and 868 MHz (ISM) | the Sensors panel, and from there Home Assistant |

These messages are of a station called `OpenWebRX+`. If a radio of the box decodes the same
thing at the same time, both messages are in the log. The [reception maps](reception-3d.md)
count its aircraft and ships as heard by your antenna, so connect only an OpenWebRX+ at your own
place.

Pagers are left out, and so is everything OpenWebRX+ reports about its listeners (their
addresses and the chat). The box ignores those messages.

## All settings

| Key | Meaning | Without it |
| --- | --- | --- |
| `host` | name or address of the broker | needed |
| `port` | its port | 1883, or 8883 with `tls` |
| `user`, `password_file` | login; the password alone in a file | no login |
| `tls` | `true`: encrypted, and the certificate is checked | `false` |
| `ca_file` | your own certificate authority, for `tls` | the system's |
| `topic` | first part of every topic | `sdrbox` |
| `name` | name of this box, the second part | its host name |
| `home_assistant` | `false`: tell Home Assistant nothing about devices | `true` |
| `decodes` | live decodes to send too: `ism`, `adsb`, `ais`, `aprs`, `ham` | none |
| `openwebrx` | topic on which OpenWebRX+ reports | not read |

Several boxes can use one broker: their names keep them apart.

## Topics

With `sdrbox/attic` in front, for a box named `attic`. “Kept” topics are stored by the broker,
so a program that connects later sees the present state at once.

| Topic | Kept | Holds |
| --- | --- | --- |
| `online` | yes | `online` or `offline`; the broker itself says `offline` when the box is gone |
| `station/<name>` | yes | `{"state": "running", "radio": "stick", "frequency_hz": 1090000000, "decoder": "readsb"}` |
| `radio/<name>` | yes | `{"connected": true, "station": "adsb", "trouble": null}` |
| `health` | yes | `{"problem": false, "failed": 0, "warnings": 1, "list": [...]}` |
| `traffic` | yes | messages since the start, in all and per station, once a minute |
| `sensor/<name>` | no | the readings, when one changed or after a minute |
| `event` | no | `event_type` is `problem`, `solved` or `rule` |
| `decode/<kind>` | no | each decode of a kind in `decodes`, at most 20 a second |

A name with other characters than small letters, digits, `-` and `_` gets a short code at its
end, so that no two names share a topic. `sdrbox mqtt show` prints them.

## Safety and privacy

- The box connects to the broker, never the other way round. No port is opened.
- What arrives cannot start, stop, tune or transmit anything. Decodes from OpenWebRX+ are
  checked field by field and kept as messages, up to 50 a second.
- Without `tls` the password and everything else cross your network in the clear. That is usual
  at home. Over the internet use `tls: true` or a [tunnel](wireguard.md).
- Everybody who may read from the broker sees what the box sends. The texts of pagers and calls
  are never sent. The text of a [rule's](maintenance.md#rules-react-to-what-the-box-hears) alert is sent
  as you wrote it.
- Give the box its own user on the broker. In Mosquitto an access list can limit it to
  `sdrbox/#`, `homeassistant/#` and reading `openwebrx/#`.

## When it does not work

| What you see | What to do |
| --- | --- |
| `Connection refused` | The broker does not run there, or it listens only on its own computer: add a `listener` line |
| `wrong user name or password`, `does not allow this user` | Try the same login with `mosquitto_pub -h HOST -u USER -P PASSWORD -t test -m hi` |
| `the test message ... did not come back` | The broker's access list does not let this user write or read there. Mosquitto refuses this without a word |
| `its certificate is not trusted` | `ca_file` for a certificate of your own; the name in `host` must be the one in the certificate |
| Connected, but nothing in Home Assistant | Is its MQTT integration on the same broker? Is it 2024.11 or newer? Did somebody change its discovery prefix from `homeassistant`? |
| Nothing from OpenWebRX+ | It reports only while it decodes: choose a mode with a decoder, or switch background decoding on for the radio |

Tried with Mosquitto 2.0 and Home Assistant 2026.12 in containers, with simulated radios. The
translation of OpenWebRX+'s reports is tested against what the parsers of version 1.2.134 print.
A long run with real radios is on the [list of field tests](field-tests.md).
