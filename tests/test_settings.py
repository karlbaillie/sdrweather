"""Where the GUI gets its data: precedence, config round-trip, labels."""
from sdrweather.settings import (DEFAULT_HOST, DEFAULT_PORT, label, load,
                                 resolve, save)


def test_default_is_a_local_collector():
    t = resolve(env={}, cfg={})
    assert t == {"local": False, "host": DEFAULT_HOST, "port": DEFAULT_PORT}


def test_precedence_cli_beats_env_beats_config():
    t = resolve(cli_host="cli", env={"SDRWEATHER_HOST": "env"},
                cfg={"host": "cfg", "port": 9999})
    assert (t["host"], t["port"]) == ("cli", 9999)
    t = resolve(env={"SDRWEATHER_HOST": "env", "SDRWEATHER_PORT": "9111"},
                cfg={"host": "cfg", "port": 9999})
    assert (t["host"], t["port"]) == ("env", 9111)
    t = resolve(env={}, cfg={"host": "cfg", "port": 9999})
    assert (t["host"], t["port"]) == ("cfg", 9999)


def test_local_flag_wins_over_everything():
    t = resolve(cli_host="cli", cli_local=True, env={"SDRWEATHER_HOST": "env"},
                cfg={"host": "cfg"})
    assert t["local"] is True and t["host"] is None


def test_bad_ports_fall_through():
    assert resolve(cli_port="nope", env={}, cfg={"port": 1234})["port"] == 1234
    assert resolve(cli_port="99999", env={}, cfg={})["port"] == DEFAULT_PORT
    assert resolve(cli_host="  pi.local  ", env={}, cfg={})["host"] == "pi.local"


def test_save_load_roundtrip(tmp_path):
    path = tmp_path / "nested" / "gui.json"
    save({"local": False, "host": "pi.local", "port": 8721}, path)
    assert load(path) == {"local": False, "host": "pi.local", "port": 8721}


def test_load_rejects_junk(tmp_path):
    path = tmp_path / "gui.json"
    path.write_text('{"host": "   ", "port": "abc", "local": 5}')
    assert load(path) == {}
    path.write_text("not json at all")
    assert load(path) == {}
    assert load(tmp_path / "missing.json") == {}


def test_label_is_short_and_honest():
    assert label({"local": True}) == "local radio"
    assert label({"local": False, "host": "pi.local", "port": 8721}) == "pi.local:8721"
