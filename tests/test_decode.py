"""Parsing and derived-value tests. No hardware needed."""
import json

from sdrweather.decode import (dew_point, parse_json_lines, read_history,
                               station_of, to_point)

# a real record shape from this station (rtl_433 Cotech-367959, °F only)
REC = {
    "time": "2026-11-30 21:20:05", "model": "Cotech-367959", "id": 189,
    "battery_ok": 0, "humidity": 89, "rain_mm": 162.2,
    "temperature_F": 54.6, "wind_avg_m_s": 2.6, "wind_max_m_s": 3.6,
    "wind_dir_deg": 106, "mod": "ASK", "freq": 433.914, "snr": 10.05,
}


def test_to_point_converts_fahrenheit():
    p = to_point(REC)
    assert p["temp_c"] == 12.6           # 54.6 F -> 12.56 C, one decimal
    assert p["hum"] == 89
    assert p["wind"] == 2.6
    assert p["gust"] == 3.6
    assert p["dir"] == 106
    assert p["rain"] == 162.2
    assert p["snr"] == 10.1            # 10.05 rounds up


def test_to_point_prefers_celsius_when_present():
    p = to_point({"temperature_C": 7.25, "humidity": 80})
    assert p["temp_c"] == 7.2
    assert p["wind"] is None


def test_station_of_uses_rtl433_short_names():
    s = station_of(REC)
    assert s == {"model": "Cotech-367959", "id": 189, "channel": None,
                 "modulation": "ASK", "freq_mhz": 433.914}


def test_dew_point_is_close_to_reference():
    # 12.6 C at 89 % RH -> about 10.8 C
    assert 10.4 < dew_point(12.6, 89) < 11.2


def test_dew_point_guards():
    assert dew_point(None, 50) is None
    assert dew_point(10, 0) is None


def test_parse_json_lines_skips_noise():
    text = "\n".join([
        "rtl_433 version 25.12",
        json.dumps(REC),
        "[Input] Test mode active",
        "{not json}",
        json.dumps({"model": "x"}),
    ])
    recs = parse_json_lines(text)
    assert len(recs) == 2
    assert recs[0]["id"] == 189


def test_read_history_tolerates_truncated_last_line(tmp_path):
    path = tmp_path / "history.jsonl"
    path.write_text('{"t": 1, "temp_c": 5}\n{"t": 2, "temp_c"')
    assert read_history(path) == [{"t": 1, "temp_c": 5}]
    assert read_history(tmp_path / "missing.jsonl") == []
