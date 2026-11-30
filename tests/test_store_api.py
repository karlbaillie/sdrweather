"""Store, HTTP API and the remote client, exercised end to end."""
import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

from sdrweather.client import RemoteSource
from sdrweather.collector import Store, make_handler


def model(t, temp=10.0, status="listening"):
    return {"station": {"model": "Cotech-367959", "id": 1}, "latest":
            {"temp_c": temp, "hum": 80}, "last_seen": t, "packets": 1,
            "others": 0, "status": status}


def test_store_dedupes_and_limits(tmp_path):
    path = tmp_path / "h.jsonl"
    s = Store(str(path), limit=3)
    assert s.update(model(100.0, 10.0)) is True
    assert s.update(model(100.0, 10.0)) is False      # same reading again
    for i, t in enumerate((101.0, 102.0, 103.0)):
        s.update(model(t, 11.0 + i))
    snap = s.snapshot(10)
    assert [p["temp_c"] for p in snap["history"]] == [11.0, 12.0, 13.0]
    assert snap["latest"]["temp_c"] == 13.0
    # the file is an append log (every reading), memory is the bounded part
    Store(str(path), limit=2)
    lines = [json.loads(l) for l in path.read_text().splitlines()]
    assert len(lines) == 4 and lines[-1]["temp_c"] == 13.0
    assert len(Store(str(path), limit=2).snapshot(10)["history"]) == 2


def test_history_flag_limits_response():
    s = Store(None, limit=100)
    for i in range(10):
        s.update(model(1000.0 + i))
    assert len(s.snapshot(3)["history"]) == 3
    assert s.snapshot(0)["history"] == []


def _serve(store):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, time.time()))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def test_http_endpoints():
    store = Store(None, limit=10)
    store.update(model(time.time()))
    srv, port = _serve(store)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/latest") as r:
            assert json.loads(r.read())["latest"]["temp_c"] == 10.0
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as r:
            body = json.loads(r.read())
            assert body["ok"] is True and body["status"] == "listening"
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/nope")
            assert False, "expected 404"
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_remote_source_sees_new_readings():
    store = Store(None, limit=10)
    store.update(model(time.time(), 10.0))
    srv, port = _serve(store)
    src = RemoteSource("127.0.0.1", port, poll=0.05)
    src.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline and src.snapshot()["latest"] is None:
            time.sleep(0.05)
        assert src.snapshot()["latest"]["temp_c"] == 10.0
        v = src.version
        store.update(model(time.time() + 16, 12.5))
        deadline = time.time() + 5
        while time.time() < deadline and src.version == v:
            time.sleep(0.05)
        assert src.snapshot()["latest"]["temp_c"] == 12.5
    finally:
        srv.shutdown()
        srv.server_close()
