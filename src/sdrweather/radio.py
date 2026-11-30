"""Local radio: record 433.92 MHz in segments and decode them with rtl_433.

Why not let rtl_433 talk to the SDR directly? On this hardware its live
SoapySDR input decodes nothing - the driver hands back short reads which break
pulse timing. Capturing a segment to disk and decoding the file works every
time, so that is what we do. One segment per call also bounds the latency.

Receive-only.
"""
import os
import subprocess
import tempfile
import threading
import time

import numpy as np
import SoapySDR
from SoapySDR import SOAPY_SDR_CS16, SOAPY_SDR_RX

from .decode import parse_json_lines, station_of, to_point

RATE = 250e3
CHUNK = 8192
MAX_HISTORY = 5000


def to_cu8(src, dst, noise):
    """rtl_433 wants unsigned 8-bit; scale so the noise sits ~10 counts up."""
    k = 10.0 / max(noise, 1.0)
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            raw = np.fromfile(fi, dtype=np.int16, count=4_000_000)
            if raw.size == 0:
                break
            c = raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)
            out = np.empty(c.size * 2, np.uint8)
            out[0::2] = np.clip(np.round(c.real * k) + 128, 0, 255)
            out[1::2] = np.clip(np.round(c.imag * k) + 128, 0, 255)
            fo.write(out.tobytes())


def open_radio(freq_mhz, gain, retries=15):
    """Open the SDR, waiting for the API service to release a previous client."""
    for attempt in range(retries):
        try:
            dev = SoapySDR.Device("driver=sdrplay")
            break
        except RuntimeError:
            if attempt == retries - 1:
                raise
            time.sleep(1)
    dev.setSampleRate(SOAPY_SDR_RX, 0, RATE)
    dev.setGainMode(SOAPY_SDR_RX, 0, False)
    dev.setGain(SOAPY_SDR_RX, 0, gain)
    dev.setFrequency(SOAPY_SDR_RX, 0, freq_mhz * 1e6)
    rx = dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CS16)
    dev.activateStream(rx)
    return dev, rx


def capture_segment(dev, rx, seconds, path):
    """Record one segment; returns a noise estimate for the cu8 scaling."""
    buf = np.empty(2 * CHUNK, np.int16)
    env = []
    dev.readStream(rx, [buf], CHUNK, timeoutUs=500000)
    t0 = time.time()
    with open(path, "wb") as f:
        while time.time() - t0 < seconds:
            sr = dev.readStream(rx, [buf], CHUNK, timeoutUs=500000)
            if sr.ret <= 0:
                continue
            n = 2 * sr.ret
            f.write(buf[:n].tobytes())
            a = buf[:n:2].astype(np.float32) + 1j * buf[1:n:2].astype(np.float32)
            env.append(np.abs(a).mean())
    return float(np.median(env)) if env else 40.0


def decode_file(path):
    r = subprocess.run(["rtl_433", "-r", path, "-F", "json",
                        "-M", "level", "-M", "protocol"],
                       capture_output=True, text=True)
    return parse_json_lines(r.stdout)


def decode_once(freq_mhz, gain, seconds):
    """Record once and return the decoded records (for --once / debugging)."""
    tmp = tempfile.mkdtemp(prefix="sdrweather-")
    cs16 = os.path.join(tmp, "seg.cs16")
    cu8 = os.path.join(tmp, f"seg-{int(RATE // 1000)}k.cu8")
    dev, rx = open_radio(freq_mhz, gain)
    try:
        noise = capture_segment(dev, rx, seconds, cs16)
    finally:
        dev.deactivateStream(rx)
        dev.closeStream(rx)
    to_cu8(cs16, cu8, noise)
    recs = decode_file(cu8)
    for f in (cs16, cu8):
        if os.path.exists(f):
            os.unlink(f)
    os.rmdir(tmp)
    return recs


class LocalFeed:
    """Background thread that keeps the latest reading and a history.

    Exposes the same `.version` / `.snapshot()` protocol as RemoteSource so the
    GUI does not care where the data comes from.
    """

    def __init__(self, freq=433.92, gain=12.0, interval=8.0):
        self.freq, self.gain, self.interval = freq, gain, interval
        self.lock = threading.Lock()
        self.version = 0
        self.station = None
        self.key = None
        self.latest = None
        self.last_seen = None
        self.packets = 0
        self.history = []
        self.others = set()
        self.status = "starting"
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def snapshot(self):
        with self.lock:
            return {
                "station": dict(self.station) if self.station else None,
                "latest": dict(self.latest) if self.latest else None,
                "last_seen": self.last_seen,
                "packets": self.packets,
                "history": list(self.history),
                "others": len(self.others),
                "status": self.status,
            }

    def _update(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)
            self.version += 1

    def _run(self):
        tmp = tempfile.mkdtemp(prefix="sdrweather-")
        cs16 = os.path.join(tmp, "seg.cs16")
        cu8 = os.path.join(tmp, f"seg-{int(RATE // 1000)}k.cu8")
        dev = rx = None
        try:
            try:
                dev, rx = open_radio(self.freq, self.gain)
            except RuntimeError as e:
                self._update(status=f"cannot open the radio: {e}")
                return
            self._update(status="listening")
            while True:
                noise = capture_segment(dev, rx, self.interval, cs16)
                to_cu8(cs16, cu8, noise)
                recs = decode_file(cu8)
                if not recs:
                    continue
                rec = recs[-1]
                key = (rec.get("model"), rec.get("id"))
                if self.station is not None and key != self.key:
                    with self.lock:
                        self.others.add(key)
                    continue                    # different sensor: don't mix
                point = to_point(rec)
                now = time.time()
                with self.lock:
                    self.key = key
                    self.station = station_of(rec)
                    self.latest = point
                    self.last_seen = now
                    self.packets += len(recs)
                    self.status = "listening"
                    self.history.append({"t": now, **point})
                    del self.history[:-MAX_HISTORY]
                    self.version += 1
        except Exception as e:                  # noqa: BLE001 - surfaced in the UI
            self._update(status=f"stopped: {e}")
        finally:
            if rx is not None:
                dev.deactivateStream(rx)
                dev.closeStream(rx)
            for f in (cs16, cu8):
                if os.path.exists(f):
                    os.unlink(f)
            os.rmdir(tmp)
