# sdrweather

Live display for a cheap 433 MHz garden weather station, using an SDRplay RSP1
(or clone) as the receiver. A headless **collector** sits next to the antenna
and serves the data; a **native GTK4 desktop app** draws it, and **Home
Assistant** can pick it up over MQTT.

![The display at night](docs/screenshots/night.png)

<details>
<summary>Same display at dawn and midday</summary>

| Dawn | Midday |
| --- | --- |
| ![dawn](docs/screenshots/dawn.png) | ![day](docs/screenshots/day.png) |

</details>

## Backstory

The station in these screenshots is not mine.

One evening I spotted a garden weather station over the fence: anemometer
spinning with a suspiciously professional bearing, the sort of kit that costs
more than the SDR. A sweep at 433.92 MHz confirmed it — `Cotech-367959`, id 189,
beaconing every 16 seconds to anyone in range, whether or not they own a garden.

So I asked. They said yes, and found it funny that their anemometer had
developed an audience. They get a free receiver-slash-antenna diagnostic; I get
wind speed and a nice thing to look at in the hall. Arguably the better half of
that deal is mine.

Worth saying plainly, since the whole project hangs off it: these sensors
broadcast in the clear and cannot tell who is listening. "With permission" is
the reason this is a weather project and not a blog post about being a nuisance.

## What you get

* **Collector** (`sdrweather-collector`) — headless, runs on the machine with
  the radio. Decodes 433.92 MHz with `rtl_433`, keeps a history, serves JSON
  over HTTP, and optionally publishes to MQTT with Home Assistant discovery.
* **Display** (`sdrweather-gui`) — GTK4/Wayland, no browser. Reads a collector
  over HTTP (or a local radio with `--local`). Everything is drawn with Cairo,
  and the drawing reacts to the data: clouds drift with the measured wind, the
  sky palette follows the clock and the temperature, rain falls only when the
  rain counter moves.
* **Spectrum tool** (`sdrweather-spectrum`) — for pointing the antenna and
  spotting interference. Optional, not needed for normal use.

## Architecture

```
   antenna ──▶ SDRplay RSP1 ──▶ collector ──HTTP JSON──▶ sdrweather-gui (hall screen)
   (garage)      (Pi)              │      └─MQTT────────▶ Home Assistant
                                   └─ JSONL history file
```

The collector is the only process that touches the radio, and it is the only
place that needs the SDR driver stack. Clients can run anywhere.

## Requirements

Collector (Linux, Raspberry Pi included):

* SDRplay RSP1, RSP1A, RSP2, RSPduo or RSPdx (a clone reporting `1df7:2500`
  works — see [hardware notes](docs/raspberry-pi.md#hardware-notes))
* Python ≥ 3.10, `numpy`, `rtl_433`, SoapySDR + SoapySDRPlay3, SDRplay API 3.15
* Optional: an MQTT broker for Home Assistant

Display:

* Python ≥ 3.10, GTK 4, `python3-gi-cairo`, pycairo, the **Inter** font
  (`fonts-inter`)

`scripts/install-pi.sh` installs everything on the collector side, including
building the SoapySDRPlay3 module.

## Quick start

### 1. Collector (the machine with the radio)

```bash
git clone https://github.com/karlbaillie/sdrweather.git
cd sdrweather
sudo bash scripts/install-pi.sh          # drivers, venv at /opt/sdrweather, systemd unit
sudo -u sdrweather /opt/sdrweather/bin/sdrweather-collector --once   # sanity check
```

`--once` prints a decoded packet and exits. Then:

```bash
curl http://localhost:8721/api/latest
sudo systemctl status sdrweather-collector
```

### 2. Display (the screen in the hall)

```bash
python3 -m venv --system-site-packages ~/.venvs/sdrweather
~/.venvs/sdrweather/bin/pip install /path/to/sdrweather
~/.venvs/sdrweather/bin/sdrweather-gui --host garage.local    # first run
~/.venvs/sdrweather/bin/sdrweather-gui                        # from then on
```

Keys: **C** data source, **F11** fullscreen, **Esc**/**Q** quit, drag anywhere
to move (the window has no title bar). `--fps 20` roughly halves the CPU cost of
the animation.

#### Choosing the data source

Press **C** in the app and type the collector's host and port — or tick "use a
radio attached to this machine". The choice is remembered in
`~/.config/sdrweather/gui.json`, and the header always shows where the numbers
came from (`via garage.local:8721`), which makes a misconfigured hall screen
obvious instead of mysterious.

```json
{ "host": "garage.local", "port": 8721, "local": false }
```

Precedence, highest first: `--local`, `--host`/`--port`,
`SDRWEATHER_HOST`/`SDRWEATHER_PORT`, that config file, then `127.0.0.1:8721`.
So a kiosk can be pinned with flags while the same binary is used interactively
elsewhere.

For a kiosk screen, launch it at login with `--fullscreen`
(see `packaging/sdrweather-gui.desktop`).

### 3. Home Assistant

```bash
sudo systemctl edit sdrweather-collector      # set SDRWEATHER_MQTT_BROKER
sudo systemctl restart sdrweather-collector
```

Entities appear automatically under *Settings → Devices & Services → MQTT*.
Details and a REST alternative: [docs/home-assistant.md](docs/home-assistant.md).

## Usage

```
sdrweather-collector [--freq 433.92] [--gain 12] [--interval 8]
                     [--host 0.0.0.0] [--port 8721]
                     [--history-file PATH] [--history-limit 5000]
                     [--mqtt-broker HOST] [--mqtt-port 1883]
                     [--mqtt-user U] [--mqtt-password P] [--mqtt-prefix sdrweather]
                     [--once] [--once-seconds 20]

sdrweather-gui       [--host HOST] [--port PORT] | [--local]
                     [--fullscreen] [--fps 30]
                     [--snapshot out.png [--hour 13]] [--selftest]

sdrweather-spectrum  [fm|air|marine|ism|pmr|tetra|dvbt|lte800|gsm900|all]
                     [--start MHz --stop MHz] [--profile 8]
```

`--gain` is inverted on this hardware: **0 is most sensitive, 42 is deafest.**
The default 12 works for a station a few tens of metres away; raise it if the
ADC clips (the collector logs `snr` in every reading, so watch that).

## HTTP API

| Endpoint | Returns |
| --- | --- |
| `GET /api/latest` | station, latest reading, status |
| `GET /api/state?history=N` | the above plus the last N history points |
| `GET /health` | liveness, uptime, age of the last packet |

```console
$ curl -s http://garage.local:8721/api/latest
{"station": {"model": "Cotech-367959", "id": 189, "channel": null,
             "modulation": "ASK", "freq_mhz": 433.915},
 "latest": {"temp_c": 12.2, "hum": 90, "wind": 2.1, "gust": 3.0, "dir": 165,
            "rain": 162.2, "battery_ok": 0, "snr": 9.2},
 "last_seen": 1796078323.58, "packets": 4, "others": 0,
 "status": "listening", "history": []}
```

`last_seen` is a Unix timestamp. `status` is `listening`, `starting`, or an
error string (`cannot open the radio: ...`), which is what the display shows in
red when something is wrong.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| `no available RSP devices found` | the kernel's `msi2500` DVB driver claimed the radio, or a previous client still holds it. `scripts/install-pi.sh` blacklists the driver; only one process may use the radio at a time. |
| `/health` shows `last_seen_age_s` growing | nothing is being decoded: wrong band (`--freq`), too little gain, or the antenna is on the wrong port (see below). |
| `systemctl stop` hangs | fixed in 1.0.0; on older builds `sdrweather-collector` deadlocked on SIGTERM. |
| Display ignores `--host` | another display was already running: 1.0.0 allows multiple instances, older builds forwarded the launch to the existing window (and silently dropped your flag). |
| Display says *collector unreachable* | wrong `--host`/`--port`, or the collector is bound to `127.0.0.1` only. |
| Everything decodes but numbers look wrong | gain too high — this radio clips easily above ~12. |

## Development

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e ".[dev,mqtt]"
.venv/bin/python -m pytest          # 14 tests, no hardware needed
```

Layout:

```
src/sdrweather/
  collector.py   HTTP API + history + MQTT wiring (the service)
  radio.py       SoapySDR capture + rtl_433 invocation (the only hardware code)
  client.py      HTTP client used by the GUI
  settings.py    data-source config file, precedence, labels
  gui.py         GTK4/Cairo display
  decode.py      pure parsing helpers (tested without hardware)
  mqtt.py        Home Assistant discovery + state publishing
  spectrum.py    spectrum sweep tool
docs/            Home Assistant guide, Pi/hardware notes, screenshots
packaging/       systemd unit, .desktop launcher
scripts/         install-pi.sh
```

## Licence

MIT — see [LICENSE](LICENSE). The SDRplay API is downloaded at install time and
carries its own licence; nothing of it is redistributed here. Receiving is
passive, but what you may listen to and keep varies by country — this project
only decodes licence-free weather sensors.
