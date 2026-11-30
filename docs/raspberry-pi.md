# Collector on a Raspberry Pi (and this hardware's quirks)

The collector is deliberately dumb and small: it records 250 kSamples/s for a
few seconds at a time, shells out to `rtl_433`, and serves JSON. Any 64-bit
Pi will do — the radio is USB 2.0 high speed and the collector uses a fraction
of one core. A Pi Zero 2 W, Pi 3 or newer is plenty.

## Install

```bash
git clone https://github.com/karlbaillie/sdrweather.git
cd sdrweather
sudo bash scripts/install-pi.sh
```

The script is idempotent and does five things:

1. Debian packages: `soapysdr-tools`, `libsoapysdr-dev`, `rtl-433`,
   build tools, `python3-venv`, `python3-numpy`.
2. Downloads the vendor **SDRplay API 3.15** (`SDRplay_RSP_API-Linux-3.15.2.run`)
   and places the library, headers, daemon and `sdrplay.service`. The vendor
   `.run` is interactive — its pager eats piped answers — so the script extracts
   it with `--noexec` and installs the same files itself.
3. Blacklists the in-kernel **`msi2500`** DVB driver, which otherwise claims the
   radio (`libusb BUSY -6`, daemon starts but finds no device).
4. Builds **SoapySDRPlay3** from source (not packaged in Debian).
5. Creates `/opt/sdrweather` (venv, `--system-site-packages` so it can see the
   apt SoapySDR bindings), installs this package, creates the `sdrweather`
   service user, and enables `sdrweather-collector.service`.

Verify:

```bash
SoapySDRUtil --probe="driver=sdrplay" | head -20     # hardware=RSP1, 2-10.66 MSps
sudo -u sdrweather /opt/sdrweather/bin/sdrweather-collector --once
curl http://localhost:8721/api/latest
```

## Configuration

Either edit the unit:

```bash
sudo systemctl edit sdrweather-collector
```

```ini
[Service]
Environment=SDRWEATHER_MQTT_BROKER=homeassistant.local
Environment=SDRWEATHER_MQTT_USER=mqtt-user
Environment=SDRWEATHER_MQTT_PASSWORD=secret
```

…or edit `packaging/sdrweather-collector.service` before installing and add
flags to `ExecStart`, e.g. `--freq 868.3` for an 868 MHz station, or
`--history-limit 20000`.

State to keep an eye on:

```bash
systemctl status sdrweather-collector
journalctl -u sdrweather-collector -f
curl -s http://localhost:8721/health
```

History is appended to `/var/lib/sdrweather/history.jsonl`; deleting the file
only loses history, not configuration.

## Antenna

* 433.92 MHz wants about **17.3 cm** of whip (quarter wave) — a 433 MHz ham
  antenna or a proper weather-station antenna works better still.
* Get it away from the Pi, its switching PSU and any USB 3 cabling; those are
  the usual source of the noise floor rising.
* One sensor at 20–50 m through two walls typically decodes at SNR 8–12 dB with
  this setup. Below ~6 dB packets start getting dropped (the display's "last
  packet" age is the honest indicator).

## Hardware notes

Everything below was measured on an RSP1 clone reporting `1df7:2500`, not
guessed from datasheets. They explain most of the odd-looking code.

| Observation | Effect / what the code does |
| --- | --- |
| The RSP1 is a Mirics MSi2500 board, so the kernel `msi2500` DVB driver binds it | SDRplay daemon then fails with `libusb_claim_interface() -6` (BUSY). `install-pi.sh` blacklists `msi2500`/`msi001` |
| Only **one process** may use the radio (SDRplay API is a single daemon client) | run the collector *or* the GUI with `--local`, never both |
| The gain knob is **inverted** | Soapy gain 0 = most sensitive, 42 = deafest. Default 12; the noise floor is around −20 dBFS at that setting |
| At 1 MSps the driver overflows constantly (~75 % of blocks flagged) | everything runs at **250 kSps**, where 300 s runs show zero overflows |
| `rtl_433`'s **live** SoapySDR input decodes nothing here (short reads break pulse timing) | the collector records a segment to disk and decodes the file |
| `rtl_433` infers the sample rate from the **filename** | capture files are named `seg-250k.cu8`; without it `rtl_433` assumes 1 MSps and decodes nothing |
| `rtl_433`'s **`cs16`** file reader silently produces nothing (25.12) | the collector converts to `cu8` with the noise scaled to ~10 counts |
| This clone shows a **spur comb every ~200 kHz** around the LO, up to +50 dB above the noise floor, worst at some tuning steps | harmless for wideband OOK weather packets at 8–10 dB SNR, but it is why `sdrweather-spectrum` reports peaks as `signal` or `SPUR` and re-measures each candidate with the LO shifted |
| Strong **24 MHz harmonics** at 288.0, 384.0 and 552.0 MHz | they look like carriers but never move with the LO; ignore them |
| The five SMA sockets are **fixed band filters**, not software-switchable | only the socket the antenna is on receives anything. Ports: 0–30, 30–60, 50–120, 120–250, 250–1000 MHz. 433.92 MHz lives in the last one |
| `rtl_433` reports this station in **°F** only | `decode.to_point` converts to °C and rounds to 0.1 |
| `battery_ok: 0` | the low-battery flag is stuck on for some of these units; don't replace batteries on that alone |
| The station beacons every **16 s**, repeating each packet 2–3× | history has one point per packet; `rtl_433` duplicate decodes are ignored by the store (same `last_seen`) |

If you swap in a genuine RSP1A/RSP2/RSPdx the spurs and the inverted gain
should disappear; the code does not depend on them (it only uses whatever
`rtl_433` reports), but do re-check `--gain`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `--once` prints nothing | antenna on the 250–1000 MHz port? sensor within range? try `--once-seconds 60`, or `sdrweather-spectrum ism` to check the band is alive |
| `no available RSP devices found` | `lsusb -t \| grep msi2500` — if the driver is bound, re-run `install-pi.sh`; if a stale process holds the radio, stop it (`systemctl stop sdrweather-collector` or close the GUI) |
| `Address already in use` | another collector is already running: `systemctl status sdrweather-collector` |
| Service restarts in a loop | `journalctl -u sdrweather-collector -n 50`; usual causes are the driver blacklist or the daemon not running (`systemctl status sdrplay`) |
| Timestamps look wrong in Home Assistant | the collector's clock is the source of truth — enable NTP on the Pi |
