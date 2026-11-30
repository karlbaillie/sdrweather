"""Pure helpers: rtl_433 record parsing, dew point, history I/O.

No hardware or GUI imports here, so this module is testable anywhere.
"""
import json
import math


def to_point(rec):
    """rtl_433 record -> the handful of fields the UI and HA care about."""
    def g(*keys):
        for k in keys:
            if rec.get(k) is not None:
                return rec[k]
        return None

    temp = g("temperature_C")
    if temp is None and g("temperature_F") is not None:
        temp = (rec["temperature_F"] - 32) * 5 / 9
    return {
        "temp_c": None if temp is None else round(float(temp), 1),
        "hum": g("humidity"),
        "wind": g("wind_avg_m_s"),
        "gust": g("wind_max_m_s"),
        "dir": g("wind_dir_deg"),
        "rain": g("rain_mm"),
        "battery_ok": g("battery_ok"),
        "snr": None if g("snr") is None else round(float(rec["snr"]), 1),
    }


def station_of(rec):
    return {
        "model": rec.get("model"),
        "id": rec.get("id"),
        "channel": rec.get("channel"),
        "modulation": rec.get("mod"),
        "freq_mhz": rec.get("freq"),
    }


def dew_point(temp_c, rh):
    """Magnus formula, the usual approximation."""
    if temp_c is None or rh is None or rh <= 0:
        return None
    a, b = 17.62, 243.12
    g = math.log(rh / 100.0) + a * temp_c / (b + temp_c)
    return b * g / (a - g)


def parse_json_lines(text):
    """rtl_433 -F json output -> list of records, skipping anything else."""
    recs = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            recs.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return recs


def read_history(path, limit=5000):
    """Load a JSONL history file, tolerating a truncated last line."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except FileNotFoundError:
        return []
    return out[-limit:]
