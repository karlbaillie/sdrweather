#!/usr/bin/env python3
"""Sweep a frequency range with an SDRplay RSP and report signal peaks.

usage: sdrweather-spectrum [band] [--start MHz --stop MHz] [--rate MSps]
                           [--gain G] [--thr dB] [--profile 8]
       bands: tetra, dvbt, lte800, gsm900, ism, pmr, all

Receive-only.

Notes for this particular RSP1 clone (measured, not assumed):
 * the gain knob is inverted: 0 = most sensitive, 42 = least
 * it has a spur comb every 1.2 MHz either side of the LO, so the sweep
   measures every frequency from two different LOs and keeps the lower value;
   a spur cannot survive both, a real carrier can
 * its five SMA ports are fixed band filters: only the port the antenna is on
   receives anything
 * it also has 24 MHz harmonics at 288/384/552 MHz that look like carriers
"""
import argparse, sys
import numpy as np
import SoapySDR
from SoapySDR import SOAPY_SDR_RX, SOAPY_SDR_CF32

BANDS = {  # name: (start MHz, stop MHz)
    "tetra":  (380.0, 400.0),
    "dvbt":   (470.0, 790.0),
    "lte800": (790.0, 862.0),
    "gsm900": (925.0, 960.0),
    "ism":    (430.0, 440.0),
    "pmr":    (446.0, 446.2),
    "all":    (250.0, 1000.0),
}

FFT_N = 4096
AVG = 8
USABLE = 0.8      # fraction of each step kept; steps overlap 50%
GRID_HZ = 2000.0  # output bin width


def block(dev, rx, freq, n=FFT_N, avg=AVG):
    """Mean power spectrum (dBFS) for one tuning step."""
    dev.setFrequency(SOAPY_SDR_RX, 0, freq)
    buf = np.empty(n, np.complex64)
    win = np.hanning(n)
    # Drop 6 ms: the stream keeps delivering the old LO for a few ms after a
    # retune, and those stale blocks clone every carrier one step away.
    settle = np.empty(int(dev.getSampleRate(SOAPY_SDR_RX, 0) * 0.006), np.complex64)
    dev.readStream(rx, [settle], settle.size, timeoutUs=500000)
    acc = np.zeros(n)
    got = 0
    while got < avg:
        sr = dev.readStream(rx, [buf], n, timeoutUs=500000)
        if sr.ret < n:
            continue
        acc += np.abs(np.fft.fftshift(np.fft.fft(buf * win))) ** 2
        got += 1
    psd = 10 * np.log10(acc / avg + 1e-20)
    offs = (np.arange(n) - n // 2) * (dev.getSampleRate(SOAPY_SDR_RX, 0) / n)
    return freq + offs, psd


def scan(dev, start_hz, stop_hz, rate, gain, grid_hz=GRID_HZ):
    """Sweep with 50% overlapping steps, min-combined per output bin."""
    step = rate * USABLE / 2
    grid = np.arange(start_hz, stop_hz, grid_hz)
    out = np.full(grid.size, np.nan)

    dev.setGainMode(SOAPY_SDR_RX, 0, False)
    dev.setGain(SOAPY_SDR_RX, 0, gain)
    rx = dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
    dev.activateStream(rx)
    try:
        f = start_hz + rate * USABLE / 2
        while True:
            freqs, psd = block(dev, rx, f)
            keep = (freqs >= start_hz) & (freqs <= stop_hz)
            keep &= np.abs(freqs - f) <= rate * USABLE / 2   # inner fraction
            keep &= np.abs(freqs - f) > 20e3                 # LO/DC spike
            on_grid = np.interp(grid, freqs[keep], psd[keep], left=np.nan, right=np.nan)
            out = np.fmin(out, on_grid)      # fmin ignores NaN
            if freqs[-1] > stop_hz:
                break
            f += step
    finally:
        dev.deactivateStream(rx)
        dev.closeStream(rx)
    good = ~np.isnan(out)
    return grid[good], out[good]


def confirm(dev, freq, rate, gain, shift=0.45e6, avg=6):
    """Re-measure one frequency with the LO moved. Real carriers stay put,
    LO-mixing spurs move with the LO."""
    dev.setGainMode(SOAPY_SDR_RX, 0, False)
    dev.setGain(SOAPY_SDR_RX, 0, gain)
    rx = dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
    dev.activateStream(rx)
    try:
        freqs, psd = block(dev, rx, freq + shift, avg=avg)
    finally:
        dev.deactivateStream(rx)
        dev.closeStream(rx)
    floor = float(np.median(psd))
    k = int(np.argmin(np.abs(freqs - freq)))
    return float(psd[max(0, k - 2):k + 3].max() - floor)


def peaks(axis, spec, floor, thr_db, merge_hz=150e3):
    """Widest-bin maxima at least thr_db above floor, merged within merge_hz."""
    hot = np.where(spec > floor + thr_db)[0]
    if hot.size == 0:
        return []
    groups, cur = [], [hot[0]]
    for i in hot[1:]:
        if axis[i] - axis[cur[-1]] < merge_hz:
            cur.append(i)
        else:
            groups.append(cur)
            cur = [i]
    groups.append(cur)
    out = [(axis[g[int(np.argmax(spec[g]))]], spec[g].max()) for g in groups]
    return sorted(out, key=lambda p: -p[1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("band", nargs="?", default="dvbt", choices=BANDS)
    ap.add_argument("--start", type=float, help="MHz")
    ap.add_argument("--stop", type=float, help="MHz")
    ap.add_argument("--rate", type=float, default=8.0, help="MSps")
    ap.add_argument("--gain", type=float, default=20.0, help="0=sensitive, 42=deaf")
    ap.add_argument("--thr", type=float, default=12.0, help="dB above noise floor")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--noconfirm", action="store_true", help="skip the retune check")
    ap.add_argument("--profile", type=float, default=0,
                    help="print a bar chart, averaged per N MHz")
    a = ap.parse_args()

    start, stop = BANDS[a.band]
    start = a.start if a.start else start
    stop = a.stop if a.stop else stop
    dev = SoapySDR.Device("driver=sdrplay")
    dev.setSampleRate(SOAPY_SDR_RX, 0, a.rate * 1e6)
    rate = dev.getSampleRate(SOAPY_SDR_RX, 0)
    print(f"# {start}-{stop} MHz, {rate/1e6:.2f} Msps, gain {a.gain}", file=sys.stderr)

    axis, spec = scan(dev, start * 1e6, stop * 1e6, rate, a.gain)
    if axis.size == 0:
        sys.exit("swept nothing")
    floor = float(np.percentile(spec, 40))
    print(f"# noise floor ~{floor:.1f} dBFS ({axis.size} bins)", file=sys.stderr)

    if a.profile:
        w = a.profile * 1e6
        for lo in np.arange(start * 1e6, stop * 1e6, w):
            m = (axis >= lo) & (axis < lo + w)
            if not m.any():
                continue
            v = float(np.median(spec[m]) - floor)
            print(f"{lo/1e6:7.0f} MHz {v:6.1f} {'#' * max(0, min(60, int(v)))}")
        return

    found = peaks(axis, spec, floor, a.thr)
    if not found:
        print("no signals above threshold")
        return
    for f, p in found[:a.top]:
        d = p - floor
        bar = "########" if d > 30 else "######" if d > 20 else "####"
        if a.noconfirm:
            print(f"{f/1e6:9.4f} MHz  +{d:5.1f} dB  {bar}")
        else:
            c = confirm(dev, f, rate, a.gain)
            tag = "signal" if c > a.thr else "SPUR  "
            print(f"{f/1e6:9.4f} MHz  +{d:5.1f} dB  {bar}  {tag} (retuned +{c:.1f} dB)")


if __name__ == "__main__":
    main()
