"""Home Assistant MQTT publishing, including discovery.

One JSON state topic carries everything; per-field discovery configs point Home
Assistant at it. Requires paho-mqtt (python3-paho-mqtt).
"""
import json

# field -> (name, unit, device_class, icon)
FIELDS = {
    "temp_c": ("Temperature", "\u00b0C", "temperature", None),
    "hum": ("Humidity", "%", "humidity", None),
    "wind": ("Wind speed", "m/s", "wind_speed", None),
    "gust": ("Wind gust", "m/s", "wind_speed", None),
    "dir": ("Wind direction", "\u00b0", None, "mdi:compass"),
    "rain": ("Rain total", "mm", "precipitation", None),
    "snr": ("Signal SNR", "dB", None, "mdi:signal"),
}


def state_payload(model):
    return json.dumps({
        "station": model.get("station") or {},
        "last_seen": model.get("last_seen"),
        **{k: v for k, v in (model.get("latest") or {}).items() if v is not None},
    })


def discovery_configs(node, device_name, base_topic, model):
    station = model.get("station") or {}
    device = {
        "identifiers": [node],
        "name": device_name,
        "manufacturer": station.get("model") or "unknown",
        "model": f"{station.get('model')} (id {station.get('id')})"
                 if station.get("model") else "433 MHz weather station",
    }
    out = {}
    for field, (name, unit, dclass, icon) in FIELDS.items():
        cfg = {
            "name": name,
            "unique_id": f"{node}_{field}",
            "state_topic": f"{base_topic}/state",
            "value_template": "{{ value_json.%s }}" % field,
            "unit_of_measurement": unit,
            "availability_topic": f"{base_topic}/status",
            "payload_available": "online",
            "payload_not_available": "offline",
            "device": device,
        }
        if dclass:
            cfg["device_class"] = dclass
            # rain is a cumulative tip-bucket counter, not an instantaneous value
            cfg["state_class"] = ("total_increasing" if field == "rain"
                                  else "measurement")
        if icon:
            cfg["icon"] = icon
        out[f"homeassistant/sensor/{node}_{field}/config"] = json.dumps(cfg)
    return out


class Publisher:
    def __init__(self, host, port=1883, user=None, password=None,
                 prefix="sdrweather", node="sdrweather", name="Garden weather"):
        import paho.mqtt.client as mqtt          # imported lazily: optional
        self.base = prefix
        self.node = node
        self.name = name
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        if user:
            self.client.username_pw_set(user, password)
        self.client.will_set(f"{prefix}/status", "offline", retain=True)
        self.client.connect(host, port, keepalive=60)
        self.client.loop_start()
        self.client.publish(f"{prefix}/status", "online", retain=True)
        self._discovered = False

    def publish(self, model):
        if model.get("latest") is None:
            return
        if not self._discovered:
            for topic, payload in discovery_configs(
                    self.node, self.name, self.base, model).items():
                self.client.publish(topic, payload, retain=True)
            self._discovered = True
        self.client.publish(f"{self.base}/state", state_payload(model), retain=True)

    def close(self):
        try:
            self.client.publish(f"{self.base}/status", "offline", retain=True)
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:                        # noqa: BLE001 - best effort
            pass
