"""Home Assistant discovery payloads (no broker connection needed)."""
import json

from sdrweather.mqtt import FIELDS, discovery_configs, state_payload

MODEL = {"station": {"model": "Cotech-367959", "id": 189},
         "latest": {"temp_c": 12.6, "hum": 89, "wind": 2.6, "gust": 3.6,
                    "dir": 106, "rain": 162.2, "snr": 10.0, "battery_ok": 0},
         "last_seen": 1796074019.8}


def test_discovery_covers_every_field():
    cfgs = discovery_configs("sdrweather", "Garden weather", "sdrweather", MODEL)
    assert len(cfgs) == len(FIELDS)
    for topic, payload in cfgs.items():
        assert topic.startswith("homeassistant/sensor/sdrweather_")
        cfg = json.loads(payload)
        assert cfg["state_topic"] == "sdrweather/state"
        assert cfg["availability_topic"] == "sdrweather/status"
        assert cfg["device"]["identifiers"] == ["sdrweather"]
        assert cfg["value_template"].startswith("{{ value_json.")


def test_discovery_marks_units_and_classes():
    cfgs = discovery_configs("n", "d", "sdrweather", MODEL)
    temp = json.loads(cfgs["homeassistant/sensor/n_temp_c/config"])
    assert temp["unit_of_measurement"] == "\u00b0C"
    assert temp["device_class"] == "temperature"
    rain = json.loads(cfgs["homeassistant/sensor/n_rain/config"])
    assert rain["device_class"] == "precipitation"
    assert rain["state_class"] == "total_increasing"   # cumulative counter
    hum = json.loads(cfgs["homeassistant/sensor/n_hum/config"])
    assert hum["state_class"] == "measurement"


def test_state_payload_drops_missing_values():
    payload = json.loads(state_payload(MODEL))
    assert payload["temp_c"] == 12.6
    payload = json.loads(state_payload({"latest": {"temp_c": None, "hum": 5}}))
    assert "temp_c" not in payload and payload["hum"] == 5
