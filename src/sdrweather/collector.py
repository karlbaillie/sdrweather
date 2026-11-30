"""Collector service: radio on one machine, data over HTTP/MQTT.

Runs on the box that has the SDR (the Pi in the garage) and serves:

  GET /api/state?history=N   station + latest reading + history
  GET /api/latest            station + latest reading only
  GET /health                liveness for systemd / uptime checks

With --mqtt-broker it also publishes to MQTT with Home Assistant discovery.
"""
import argparse
import json
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__
from .decode import read_history, to_point


class Store:
    """History with optional JSONL persistence, kept in step with the feed."""

    def __init__(self, path=None, limit=5000):
        self.path = path
        self.limit = limit
        self.lock = threading.Lock()
        self.history = read_history(path, limit) if path else []
        self.model = {"station": None, "latest": None, "last_seen": None,
                      "packets": 0, "others": 0, "status": "starting"}
        self._last_seen = None

    def update(self, model):
        """Merge a feed snapshot; returns True when a new reading arrived."""
        new = model.get("last_seen") != self._last_seen
        with self.lock:
            self.model = {k: model.get(k) for k in
                          ("station", "latest", "last_seen", "packets",
                           "others", "status")}
            if new and model.get("latest") is not None:
                self._last_seen = model.get("last_seen")
                point = {"t": model["last_seen"], **model["latest"]}
                self.history.append(point)
                del self.history[:-self.limit]
                if self.path:
                    self._append(point)
        return new

    def _append(self, point):
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(point) + "\n")
        except OSError as e:
            print(f"warning: cannot write history: {e}", file=sys.stderr)

    def snapshot(self, history=600):
        with self.lock:
            out = dict(self.model)
            out["history"] = self.history[-history:] if history else []
            out["others"] = out.get("others") or 0
            return out


def make_handler(store, started):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"sdrweather/{__version__}"

        def _json(self, payload, code=200):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path in ("/api/state", "/api/latest"):
                q = parse_qs(url.query)
                try:
                    n = int(q.get("history", ["600"])[0])
                except ValueError:
                    n = 600
                if url.path == "/api/latest":
                    n = 0
                self._json(store.snapshot(n))
            elif url.path == "/health":
                snap = store.snapshot(0)
                age = None if not snap["last_seen"] else round(
                    time.time() - snap["last_seen"], 1)
                self._json({"ok": True, "version": __version__,
                            "uptime_s": round(time.time() - started, 1),
                            "status": snap["status"], "last_seen_age_s": age,
                            "packets": snap["packets"]})
            elif url.path == "/":
                body = (b"sdrweather collector " + __version__.encode() +
                        b"\n\n/api/latest\n/api/state?history=600\n/health\n")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json({"error": "not found"}, 404)

        def log_message(self, fmt, *args):
            pass

    return Handler


def watch(feed, store, publisher, stop):
    """Move readings from the feed into the store, publish to MQTT."""
    while not stop.is_set():
        model = feed.snapshot()
        if store.update(model) and publisher is not None:
            try:
                publisher.publish(store.snapshot(0))
            except Exception as e:                # noqa: BLE001 - keep collecting
                print(f"warning: mqtt publish failed: {e}", file=sys.stderr)
        stop.wait(0.5)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="sdrweather-collector",
        description="Collect 433 MHz weather data and serve it over HTTP/MQTT.")
    ap.add_argument("--freq", type=float, default=433.92, help="MHz (default 433.92)")
    ap.add_argument("--gain", type=float, default=12.0,
                    help="0 = most sensitive, 42 = deafest (this radio is inverted)")
    ap.add_argument("--interval", type=float, default=8.0,
                    help="capture segment length in seconds")
    ap.add_argument("--host", default="0.0.0.0", help="HTTP bind address")
    ap.add_argument("--port", type=int, default=8721, help="HTTP port")
    ap.add_argument("--history-file", default=None,
                    help="append readings to this JSONL file (kept across restarts)")
    ap.add_argument("--history-limit", type=int, default=5000)
    ap.add_argument("--mqtt-broker", default=os.environ.get("SDRWEATHER_MQTT_BROKER"),
                    help="MQTT broker host (enables Home Assistant discovery)")
    ap.add_argument("--mqtt-port", type=int,
                    default=int(os.environ.get("SDRWEATHER_MQTT_PORT", 1883)))
    ap.add_argument("--mqtt-user", default=os.environ.get("SDRWEATHER_MQTT_USER"))
    ap.add_argument("--mqtt-password",
                    default=os.environ.get("SDRWEATHER_MQTT_PASSWORD"))
    ap.add_argument("--mqtt-prefix", default="sdrweather")
    ap.add_argument("--once", action="store_true",
                    help="decode one segment, print it and exit (install check)")
    ap.add_argument("--once-seconds", type=float, default=20.0)
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)

    if a.once:
        from .radio import decode_once
        try:
            recs = decode_once(a.freq, a.gain, a.once_seconds)
        except RuntimeError as e:
            print(f"cannot open the radio: {e}\n"
                  "Only one process may use the SDRplay device at a time - stop "
                  "the collector (or a GUI running with --local) first.",
                  file=sys.stderr)
            return 2
        if not recs:
            print(f"no packets decoded in {a.once_seconds:g}s at {a.freq} MHz")
            return 1
        seen = set()
        for rec in recs:
            point = {"station": rec.get("model"), "id": rec.get("id"),
                     **to_point(rec)}
            key = json.dumps(point, sort_keys=True)
            if key in seen:                     # the same packet decodes 2-3x
                continue
            seen.add(key)
            print(key)
        return 0

    from .radio import LocalFeed

    store = Store(a.history_file, a.history_limit)
    feed = LocalFeed(freq=a.freq, gain=a.gain, interval=a.interval)
    feed.start()

    publisher = None
    if a.mqtt_broker:
        from .mqtt import Publisher
        publisher = Publisher(a.mqtt_broker, a.mqtt_port, a.mqtt_user,
                              a.mqtt_password, a.mqtt_prefix)
        print(f"publishing to mqtt://{a.mqtt_broker}:{a.mqtt_port} "
              f"prefix {a.mqtt_prefix}", file=sys.stderr)

    started = time.time()
    stop = threading.Event()
    threading.Thread(target=watch, args=(feed, store, publisher, stop),
                     daemon=True).start()

    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store, started))
    srv.daemon_threads = True
    print(f"listening on http://{a.host}:{a.port}  "
          f"({a.freq} MHz, gain {a.gain})", file=sys.stderr)

    def shutdown(*_):
        # shutdown() blocks until serve_forever() returns, so it must not run in
        # the thread that is sitting inside serve_forever() - that deadlocks and
        # makes the service ignore SIGTERM from systemd.
        stop.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    try:
        srv.serve_forever()
    finally:
        if publisher is not None:
            publisher.close()
        srv.server_close()
        print("stopped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
