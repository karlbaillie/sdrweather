# Home Assistant

Two ways to get the readings in. MQTT with discovery is the least work; the
REST sensor needs no broker.

## Option A — MQTT with auto-discovery (recommended)

Point the collector at your broker (Mosquitto add-on, or any broker HA can
see):

```bash
sudo systemctl edit sdrweather-collector
```

```ini
[Service]
Environment=SDRWEATHER_MQTT_BROKER=homeassistant.local
Environment=SDRWEATHER_MQTT_USER=mqtt-user
Environment=SDRWEATHER_MQTT_PASSWORD=secret
```

```bash
sudo systemctl restart sdrweather-collector
```

Restarting the unit replaces `--mqtt-broker ${SDRWEATHER_MQTT_BROKER}`, so if
you set the broker only in the environment, keep that argument in place. You can
also pass everything on the command line:

```bash
sdrweather-collector --mqtt-broker homeassistant.local \
                     --mqtt-user mqtt-user --mqtt-password secret
```

As soon as the first packet is decoded, entities are published with discovery
and appear on the MQTT integration page as one device:

| Entity | Unit | Home Assistant device class |
| --- | --- | --- |
| Temperature | °C | `temperature` |
| Humidity | % | `humidity` |
| Wind speed | m/s | `wind_speed` |
| Wind gust | m/s | `wind_speed` |
| Wind direction | ° | — (compass icon) |
| Rain total | mm | `precipitation` |
| Signal SNR | dB | — (diagnostic-ish, useful for antenna aiming) |

Topics (retained, so HA has values immediately after a restart):

```
sdrweather/state      JSON: station info + every field + last_seen
sdrweather/status     online / offline (LWT)
homeassistant/sensor/sdrweather_<field>/config
```

`prefix` and `node` are configurable via `--mqtt-prefix`; the device name is
`Garden weather`.

### A nicer rain sensor

`rain_mm` from these stations is a cumulative tip-bucket counter, not a rate.
If you want "rain in the last hour", build a derivative helper in HA:

```yaml
sensor:
  - platform: derivative
    source: sensor.garden_weather_rain_total
    name: Rain rate
    unit_time: h
```

## Option B — REST sensor (no broker)

The collector's HTTP API is enough. In `configuration.yaml`:

```yaml
rest:
  - resource: http://garage.local:8721/api/latest
    scan_interval: 60
    sensor:
      - name: Garden temperature
        value_template: "{{ value_json.latest.temp_c }}"
        unit_of_measurement: "°C"
        device_class: temperature
        state_class: measurement
      - name: Garden humidity
        value_template: "{{ value_json.latest.hum }}"
        unit_of_measurement: "%"
        device_class: humidity
        state_class: measurement
      - name: Garden wind speed
        value_template: "{{ value_json.latest.wind }}"
        unit_of_measurement: "m/s"
        device_class: wind_speed
        state_class: measurement
      - name: Garden wind direction
        value_template: "{{ value_json.latest.dir }}"
        unit_of_measurement: "°"
      - name: Garden rain total
        value_template: "{{ value_json.latest.rain }}"
        unit_of_measurement: "mm"
        device_class: precipitation
        state_class: total_increasing
```

Add a template binary sensor for staleness if you want to alert on a dead
collector:

```yaml
template:
  - binary_sensor:
      - name: Garden weather online
        state: >
          {{ (now().timestamp() - (states('sensor.garden_weather_last_seen') | float(0))) < 120 }}
```

…which needs `last_seen` exposed, e.g. one more REST sensor with
`value_template: "{{ value_json.last_seen }}"`.

## Which one?

* MQTT: one device, all entities, units and device classes done for you,
  retained state, availability topic. Use this unless you have a reason not to.
* REST: nothing extra to install, but you write the YAML and polling is slower.

Both can run at once — they read the same collector.
