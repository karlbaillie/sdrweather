"""Remote source: poll a collector's HTTP API.

Exposes the same `.version` / `.snapshot()` protocol as the local feed, so the
GUI can be pointed at a collector on another machine (the Pi in the garage).
"""
import json
import threading
import time
import urllib.error
import urllib.request


class RemoteSource:
    def __init__(self, host, port=8721, history=600, poll=3.0, timeout=6.0):
        self.url = f"http://{host}:{port}/api/state?history={int(history)}"
        self.poll = poll
        self.timeout = timeout
        self.lock = threading.Lock()
        self.version = 0
        self._model = {"station": None, "latest": None, "last_seen": None,
                       "packets": 0, "history": [], "others": 0,
                       "status": "connecting"}

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self._model))   # cheap deep copy

    def _run(self):
        while True:
            try:
                with urllib.request.urlopen(self.url, timeout=self.timeout) as r:
                    model = json.loads(r.read().decode())
                model["status"] = model.get("status") or "listening"
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError,
                    OSError) as e:
                model = dict(self.snapshot())
                model["status"] = f"collector unreachable ({type(e).__name__})"
            with self.lock:
                changed = model.get("last_seen") != self._model.get("last_seen") \
                    or model.get("status") != self._model.get("status")
                self._model = model
                if changed:
                    self.version += 1
            time.sleep(self.poll)
