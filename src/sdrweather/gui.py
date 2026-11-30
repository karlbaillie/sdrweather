#!/usr/bin/env python3
"""Native GTK4 / Wayland live weather display.

Everything on screen is drawn procedurally with Cairo; none of it is
decoration - the clouds drift with the measured wind, the sky palette follows
the clock and the temperature, and rain only falls when the rain counter moves.

Data comes from a collector (see collector.py) over HTTP, or straight from a
locally attached radio with --local.

usage:
  sdrweather-gui --host garage.local          # display a remote collector
  sdrweather-gui --local                      # use the radio in this machine
  sdrweather-gui --snapshot out.png           # render a frame of demo data
  sdrweather-gui --snapshot day.png --hour 13
Keys: F11 fullscreen, Esc or Q quit, drag to move (no title bar).
"""
import argparse
import math
import random
import sys
import time

import cairo

import gi

gi.require_foreign("cairo")          # let PangoCairo draw onto pycairo contexts
gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import (Gdk, Gio, GLib, Gtk, Pango,  # noqa: E402
                           PangoCairo)

from .decode import dew_point  # noqa: E402
from . import settings  # noqa: E402

FAMILY = "Inter"
FAMILY_BIG = "Inter Display"

# sky: hour -> (top, bottom) far from sunrise/sunset it stays dark and calm
SKY = [
    (0.0, (0.016, 0.024, 0.050), (0.043, 0.063, 0.130)),
    (4.5, (0.020, 0.028, 0.060), (0.060, 0.075, 0.150)),
    (6.5, (0.075, 0.055, 0.150), (0.330, 0.170, 0.240)),
    (8.5, (0.030, 0.070, 0.130), (0.110, 0.230, 0.360)),
    (13.0, (0.040, 0.095, 0.175), (0.150, 0.310, 0.470)),
    (17.5, (0.070, 0.075, 0.170), (0.330, 0.200, 0.250)),
    (19.5, (0.055, 0.045, 0.130), (0.280, 0.130, 0.180)),
    (22.0, (0.016, 0.024, 0.055), (0.045, 0.065, 0.135)),
    (24.0, (0.016, 0.024, 0.050), (0.043, 0.063, 0.130)),
]

TEMP_STOPS = [
    (-12.0, (0.45, 0.72, 1.00)),
    (-2.0, (0.42, 0.86, 0.98)),
    (6.0, (0.44, 0.92, 0.86)),
    (13.0, (0.62, 0.93, 0.66)),
    (19.0, (1.00, 0.84, 0.47)),
    (26.0, (1.00, 0.62, 0.36)),
    (34.0, (1.00, 0.40, 0.34)),
]


_FONT_CACHE = {}


def font_desc(size, weight, family):
    key = (family, round(size * 4), weight)
    fd = _FONT_CACHE.get(key)
    if fd is None:
        fd = Pango.FontDescription()
        fd.set_family(family)
        fd.set_size(int(size * Pango.SCALE))
        fd.set_weight(Pango.Weight.BOLD if weight == "bold" else Pango.Weight.NORMAL)
        _FONT_CACHE[key] = fd
    return fd


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def lerp(a, b, t):
    return a + (b - a) * t


def mix(c1, c2, t):
    return tuple(lerp(c1[i], c2[i], t) for i in range(3))


def stops_color(stops, x):
    if x <= stops[0][0]:
        return stops[0][1]
    for (x0, c0), (x1, c1) in zip(stops, stops[1:]):
        if x <= x1:
            return mix(c0, c1, (x - x0) / (x1 - x0) if x1 > x0 else 0.0)
    return stops[-1][1]


def temp_color(t):
    return stops_color(TEMP_STOPS, t)


def smooth(cur, target, dt, tau=0.55):
    return cur + (target - cur) * (1.0 - math.exp(-dt / tau))


def smooth_angle(cur, target, dt, tau=0.7):
    d = ((target - cur + 180.0) % 360.0) - 180.0
    return cur + d * (1.0 - math.exp(-dt / tau))


def rgba(cr, color, a=1.0):
    cr.set_source_rgba(color[0], color[1], color[2], a)


def text(cr, s, x, y, size, color, weight="normal", align="center",
         alpha=1.0, family=FAMILY, spacing=0.0):
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(font_desc(size, weight, family))
    if spacing:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_letter_spacing_new(int(spacing * Pango.SCALE)))
        layout.set_attributes(attrs)
    layout.set_text(s, -1)
    tw, th = layout.get_pixel_size()
    dx = {"left": 0, "center": -tw / 2, "right": -tw}[align]
    cr.move_to(x + dx, y - th / 2)
    rgba(cr, color, alpha)
    PangoCairo.show_layout(cr, layout)
    return tw, th


def text_b(cr, s, x, baseline, size, color, weight="bold", align="left",
           alpha=1.0, family=FAMILY_BIG, spacing=0.0):
    """Draw text on a given baseline - needed to mix font sizes on one line."""
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(font_desc(size, weight, family))
    if spacing:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_letter_spacing_new(int(spacing * Pango.SCALE)))
        layout.set_attributes(attrs)
    layout.set_text(s, -1)
    tw = layout.get_pixel_size()[0]
    dx = {"left": 0, "center": -tw / 2, "right": -tw}[align]
    cr.move_to(x + dx, baseline - layout.get_baseline() / Pango.SCALE)
    rgba(cr, color, alpha)
    PangoCairo.show_layout(cr, layout)
    return tw, layout.get_pixel_size()[1]


def measure(cr, s, size, family=FAMILY_BIG, weight="bold", spacing=0.0):
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(font_desc(size, weight, family))
    if spacing:
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_letter_spacing_new(int(spacing * Pango.SCALE)))
        layout.set_attributes(attrs)
    layout.set_text(s, -1)
    return layout.get_pixel_size()


def rounded_rect(cr, x, y, w, h, r):
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class View:
    """Holds the animated values and draws one frame."""

    def __init__(self):
        self.t = 0.0
        self.hour_override = None
        self.source_label = ""
        self.temp = 11.0
        self.hum = 70.0
        self.wind = 0.0
        self.gust = 0.0
        self.dir = 180.0
        self.rain = None
        self.snr = None
        self.show_temp = 0.0          # eases the gauge in on first packet
        self.rain_boost = 0.0
        self.last_rain = None
        self.last_rain_t = 0.0
        self.history = []
        self.station = None
        self.last_seen = None
        self.packets = 0
        self.status = "starting"
        self.others = 0
        self._bg = None
        self._bg_key = None
        self._sprites = None
        self._sprite_key = None
        self._hist_cache = None
        self._hist_key = None
        self.seed = random.Random(20260101)
        self.clouds = [[(self.seed.uniform(-0.1, 1.1), self.seed.uniform(0.05, 0.5),
                        self.seed.uniform(0.10, 0.24), self.seed.uniform(0.03, 0.08),
                        self.seed.uniform(0.03, 0.08)) for _ in range(3)]
                       for _ in range(3)]
        self.streaks = [(self.seed.uniform(0, 1), self.seed.uniform(0, 1),
                         self.seed.uniform(0.6, 1.4), self.seed.uniform(0.4, 1.0))
                        for _ in range(64)]
        self.stars = [(self.seed.uniform(0, 1), self.seed.uniform(0, 0.75),
                       self.seed.uniform(0.5, 1.6), self.seed.uniform(0, 6.3))
                      for _ in range(130)]
        self.drops = [(self.seed.uniform(0, 1), self.seed.uniform(0, 1),
                       self.seed.uniform(0.8, 1.6), self.seed.uniform(0.6, 1.0))
                      for _ in range(120)]

    def reset(self):
        """Forget the history when the data source changes."""
        self.history = []
        self.last_seen = None
        self.station = None
        self.packets = 0
        self.show_temp = 0.0
        self.last_rain = None
        self._hist_key = None

    # ---------------------------------------------------------------- data
    def update(self, model, dt):
        latest = model.get("latest")
        self.status = model.get("status", "")
        self.others = model.get("others", 0)
        self.packets = model.get("packets", 0)
        self.history = model.get("history") or []
        self.last_seen = model.get("last_seen")
        if model.get("station"):
            self.station = model["station"]
        if not latest:
            self.show_temp = smooth(self.show_temp, 0.0, dt, 0.4)
            return
        self.show_temp = smooth(self.show_temp, 1.0, dt, 0.8)
        if latest.get("temp_c") is not None:
            self.temp = smooth(self.temp, latest["temp_c"], dt)
        if latest.get("hum") is not None:
            self.hum = smooth(self.hum, latest["hum"], dt)
        if latest.get("wind") is not None:
            self.wind = smooth(self.wind, latest["wind"], dt, 0.9)
        if latest.get("gust") is not None:
            self.gust = smooth(self.gust, max(latest["gust"], latest.get("wind") or 0), dt, 0.9)
        if latest.get("dir") is not None:
            self.dir = smooth_angle(self.dir, latest["dir"], dt)
        if latest.get("snr") is not None:
            self.snr = latest["snr"]
        rain = latest.get("rain")
        if rain is not None:
            if self.last_rain is not None and rain > self.last_rain + 0.05:
                self.rain_boost = 1.0            # it is raining (or the tip bucket moved)
                self.last_rain_t = time.time()
            self.last_rain = rain
            self.rain = rain
        if self.rain_boost > 0 and time.time() - self.last_rain_t > 25:
            self.rain_boost = max(0.0, self.rain_boost - dt * 0.5)
        elif self.rain_boost > 0:
            self.rain_boost = min(1.0, self.rain_boost + dt)

    # ---------------------------------------------------------------- draw
    def draw(self, cr, w, h, dt=0.0):
        self.t += dt
        hour = self.hour_override
        if hour is None:
            lt = time.localtime()
            hour = lt.tm_hour + lt.tm_min / 60.0
        accent = temp_color(self.temp)
        sky_top = stops_color([(s[0], s[1]) for s in SKY], hour)
        sky_bot = stops_color([(s[0], s[2]) for s in SKY], hour)

        dusk = max(clamp(1.0 - abs(hour - 7.0) / 3.0, 0.0, 1.0),
                   clamp(1.0 - abs(hour - 19.5) / 3.0, 0.0, 1.0))
        self.draw_background(cr, w, h, hour, sky_top, sky_bot, accent, dusk)
        self.draw_stars(cr, w, h, hour)
        self.draw_celestial(cr, w, h, hour)
        self.draw_clouds(cr, w, h, dusk)

        self.draw_streaks(cr, w, h, accent)
        self.draw_rain(cr, w, h)
        pass

        pad = 34
        self.draw_header(cr, w, h, pad, accent)

        r = min(w * 0.195, h * 0.265)
        self.draw_temp_gauge(cr, w * 0.275, h * 0.465, r, accent)
        dial_r = min(w * 0.105, h * 0.17)
        self.draw_wind_dial(cr, w * 0.66, h * 0.345, dial_r, accent)
        col_y = h * 0.44
        self.draw_humidity(cr, w - pad - 96, col_y, 62, h * 0.13, accent)
        self.draw_rain_chip(cr, w - pad - 96, col_y + h * 0.13 + 44, 62, accent)
        self.draw_history(cr, pad, h * 0.755, w - 2 * pad, h * 0.20, accent)
        self.draw_hint(cr, w, h)

    # ------------------------------------------------------------ backdrop
    def draw_background(self, cr, w, h, hour, top, bot, accent, dusk):
        key = (w, h, round(hour * 4), tuple(round(c * 20) / 20 for c in accent))
        if self._bg is not None and self._bg_key == key:
            cr.set_source_surface(self._bg, 0, 0)
            cr.paint()
            return
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
        b = cairo.Context(surf)

        g = cairo.LinearGradient(0, 0, w * 0.35, h)
        g.add_color_stop_rgb(0, *top)
        g.add_color_stop_rgb(0.55, *mix(top, bot, 0.55))
        g.add_color_stop_rgb(1, *bot)
        b.set_source(g)
        b.paint()

        rg = cairo.RadialGradient(w * 0.275, h * 0.465, 0, w * 0.275, h * 0.465,
                                  max(w, h) * 0.72)
        rg.add_color_stop_rgba(0, accent[0], accent[1], accent[2], 0.10)
        rg.add_color_stop_rgba(0.45, accent[0], accent[1], accent[2], 0.035)
        rg.add_color_stop_rgba(1, accent[0], accent[1], accent[2], 0.0)
        b.set_source(rg)
        b.paint()

        hg = cairo.LinearGradient(0, h * 0.72, 0, h)
        hg.add_color_stop_rgba(0, accent[0], accent[1], accent[2], 0.0)
        hg.add_color_stop_rgba(1, accent[0], accent[1], accent[2], 0.05)
        b.set_source(hg)
        b.paint()

        scrim = cairo.LinearGradient(0, 0, 0, h)
        scrim.add_color_stop_rgba(0, 0, 0, 0, 0.05)
        scrim.add_color_stop_rgba(0.55, 0, 0, 0, 0.10)
        scrim.add_color_stop_rgba(1, 0, 0, 0, 0.17)
        b.set_source(scrim)
        b.paint()

        vg = cairo.RadialGradient(w / 2, h / 2, min(w, h) * 0.35,
                                  w / 2, h / 2, max(w, h) * 0.78)
        vg.add_color_stop_rgba(0, 0, 0, 0, 0.0)
        vg.add_color_stop_rgba(1, 0, 0, 0, 0.36)
        b.set_source(vg)
        b.paint()

        self._bg, self._bg_key = surf, key
        cr.set_source_surface(surf, 0, 0)
        cr.paint()

    def draw_stars(self, cr, w, h, hour):
        night = 0.0
        if hour > 20.5 or hour < 5.5:
            night = 1.0
        elif 19.0 < hour <= 20.5:
            night = (hour - 19.0) / 1.5
        elif 5.5 <= hour < 7.0:
            night = 1.0 - (hour - 5.5) / 1.5
        if night <= 0:
            return
        for fx, fy, rad, phase in self.stars:
            tw = 0.55 + 0.45 * math.sin(self.t * 1.1 + phase)
            rgba(cr, (1, 1, 1), 0.30 * night * tw)
            cr.arc(fx * w, fy * h, rad, 0, 2 * math.pi)
            cr.fill()

    def draw_celestial(self, cr, w, h, hour):
        cr.new_path()      # cairo_arc connects from any current point
        day = 5.8 <= hour <= 20.2
        if day:
            p = (hour - 5.8) / 14.4
            x, y = w * (0.07 + 0.86 * p), h * (0.20 - 0.13 * math.sin(math.pi * p))
            col, rad = (1.0, 0.88, 0.62), 17.0
        else:
            p = ((hour - 20.2) % 24.0) / 9.6
            x, y = w * (0.09 + 0.82 * p), h * (0.21 - 0.14 * math.sin(math.pi * p))
            col, rad = (0.88, 0.92, 1.0), 13.0

        # one soft gradient does the body and its halo; no hard rim
        g = cairo.RadialGradient(x, y, 0, x, y, rad * 8)
        g.add_color_stop_rgba(0, col[0], col[1], col[2], 0.80)
        g.add_color_stop_rgba(0.10, col[0], col[1], col[2], 0.62)
        g.add_color_stop_rgba(0.22, col[0], col[1], col[2], 0.16)
        g.add_color_stop_rgba(0.50, col[0], col[1], col[2], 0.05)
        g.add_color_stop_rgba(1, col[0], col[1], col[2], 0.0)
        cr.set_source(g)
        cr.arc(x, y, rad * 8, 0, 2 * math.pi)
        cr.fill()

        if not day:      # bite a crescent out of the moon
            cr.save()
            cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
            g2 = cairo.RadialGradient(x, y, 0, x, y, rad * 1.05)
            g2.add_color_stop_rgba(0, 0.03, 0.05, 0.11, 0.95)
            g2.add_color_stop_rgba(0.85, 0.03, 0.05, 0.11, 0.85)
            g2.add_color_stop_rgba(1, 0.03, 0.05, 0.11, 0.0)
            cr.set_source(g2)
            cr.arc(x, y, rad * 1.05, 0, 2 * math.pi)
            cr.arc(x + rad * 0.55, y - rad * 0.35, rad * 0.95, 0, 2 * math.pi)
            cr.fill()
            cr.restore()

    def draw_clouds(self, cr, w, h, dusk=0.0):
        cr.new_path()      # cairo_arc connects from any current point
        # drift speed and direction come from the measured wind
        tint = mix((1.0, 1.0, 1.0), (1.0, 0.78, 0.66), dusk * 0.55)
        drift = 0.004 + self.wind * 0.0035
        side = 1.0 if math.cos(math.radians(self.dir)) >= 0 else -1.0
        key = (round(w), round(h), round(dusk * 4))
        if self._sprite_key != key:
            self._sprites = []
            for li, layer in enumerate(self.clouds):
                alpha_scale = 0.5 + 0.5 * li
                for bx, by, rx, ry, a in layer:
                    rw = int(rx * w)
                    rh = max(3, int(rw * max(0.25, ry / rx)))
                    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 2 * rw, 2 * rh)
                    sc = cairo.Context(surf)
                    sc.scale(1.0, rh / rw)          # bake the ellipse into it
                    g = cairo.RadialGradient(rw, rw, 0, rw, rw, rw)
                    al = min(0.16, a * alpha_scale * 1.7)
                    g.add_color_stop_rgba(0, tint[0], tint[1], tint[2], al)
                    g.add_color_stop_rgba(0.55, tint[0], tint[1], tint[2], al * 0.45)
                    g.add_color_stop_rgba(1, tint[0], tint[1], tint[2], 0)
                    sc.set_source(g)
                    sc.arc(rw, rw, rw, 0, 2 * math.pi)
                    sc.fill()
                    self._sprites.append((li, bx, by, rw, rh, surf))
            self._sprite_key = key
        for li, bx, by, rw, rh, surf in self._sprites:
            speed = drift * (0.45 + 0.35 * li)
            x = round(((bx + self.t * speed * side * 0.06) % 1.4 - 0.2) * w) - rw
            y = round(by * h) - rh
            if x > w or x + 2 * rw < 0:
                continue
            cr.set_source_surface(surf, x, y)
            cr.rectangle(x, y, 2 * rw, 2 * rh)
            cr.fill()

    def draw_streaks(self, cr, w, h, accent):
        cr.new_path()      # cairo_arc connects from any current point
        if self.wind < 0.3:
            return
        bearing = math.radians(self.dir + 180.0)      # wind blows toward
        dx, dy = math.sin(bearing), -math.cos(bearing)
        speed = 0.02 + self.wind * 0.020
        length = 6 + self.wind * 3.2
        for fx, fy, fs, fa in self.streaks:
            travel = (self.t * speed * fs) % 1.5 - 0.25
            x = (fx + dx * travel) * w
            y = (fy + dy * travel * (h / w)) * h
            if not (-50 < x < w + 50 and -50 < y < h + 50):
                continue
            rgba(cr, accent, 0.05 + 0.07 * fa)
            cr.set_line_width(1.1)
            cr.move_to(x, y)
            cr.line_to(x - dx * length * fs, y - dy * length * fs)
            cr.stroke()

    def draw_rain(self, cr, w, h):
        cr.new_path()      # cairo_arc connects from any current point
        if self.rain_boost <= 0.02:
            return
        a0 = 0.16 * self.rain_boost
        for fx, fy, fs, fa in self.drops:
            y = ((fy + self.t * 0.55 * fs) % 1.1) * h
            x = fx * w
            rgba(cr, (0.70, 0.85, 1.0), a0 * fa)
            cr.set_line_width(1.0)
            cr.move_to(x, y)
            cr.line_to(x - 3.0, y + 14 * fs)
            cr.stroke()

    def draw_header(self, cr, w, h, pad, accent):
        cr.new_path()      # cairo_arc connects from any current point
        st = self.station
        label = "listening for a weather station"
        sub = "433.92 MHz"
        if st:
            label = f"{st.get('model') or 'sensor'}"
            bits = [f"ID {st.get('id')}"]
            if st.get("modulation"):
                bits.append(str(st["modulation"]))
            if st.get("freq_mhz"):
                bits.append(f"{st['freq_mhz']} MHz")
            sub = "  ·  ".join(bits)

        text(cr, label, pad, pad + 9, 15, (1, 1, 1), "bold", "left", 0.92,
             spacing=0.2)
        text(cr, sub, pad, pad + 30, 11.5, (1, 1, 1), "normal", "left", 0.45,
             spacing=0.3)

        # packet age
        now = time.time()
        age = None if not self.last_seen else now - self.last_seen
        fresh = age is not None and age < 45
        col = accent if fresh else (1.0, 0.72, 0.32)
        dot = False
        if self.status.startswith("listening") and self.history:
            msg = f"updated {int(age)} s ago"
            dot = True
        elif self.status.startswith("listening"):
            msg = "waiting for the first packet"
            col = (1.0, 1.0, 1.0)
        else:
            msg = self.status
            col = (1.0, 0.45, 0.42)
        mw = measure(cr, msg, 12.5, family=FAMILY, weight="normal")[0]
        tx = w - pad - mw
        if dot:
            pulse = 0.55 + 0.45 * math.sin(self.t * 3.0)
            rgba(cr, col, 0.5 + 0.5 * pulse)
            cr.arc(tx - 12, pad + 9, 4.0, 0, 2 * math.pi)
            cr.fill()
        text(cr, msg, tx, pad + 9, 12.5, col, "normal", "left", 0.9)

        if self.packets:
            bits = [f"{self.packets} packets"]
            if self.snr is not None:
                bits.append(f"SNR {self.snr:.1f} dB")
            if self.others:
                bits.append(f"{self.others} other sensor(s) ignored")
            text(cr, "  ·  ".join(bits), w - pad, pad + 30, 11.5, (1, 1, 1),
                 "normal", "right", 0.42)
        if self.source_label:
            text(cr, f"via {self.source_label}", w - pad, pad + 48, 11,
                 (1, 1, 1), "normal", "right", 0.28)

    def draw_temp_gauge(self, cr, cx, cy, r, accent):
        cr.new_path()      # cairo_arc connects from any current point
        a0, a1 = math.radians(135), math.radians(405)
        span = a1 - a0
        lo, hi = -12.0, 38.0
        frac = clamp((self.temp - lo) / (hi - lo), 0.0, 1.0)
        fade = self.show_temp

        # track
        cr.set_line_width(9)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        rgba(cr, (1, 1, 1), 0.07)
        cr.arc(cx, cy, r, a0, a1)
        cr.stroke()

        # ticks every 10 degrees C
        for i in range(0, 11):
            a = a0 + span * i / 10.0
            major = i % 5 == 0
            rr = r - 20
            ln = 9 if major else 5
            rgba(cr, (1, 1, 1), 0.22 if major else 0.11)
            cr.set_line_width(1.4)
            cr.move_to(cx + math.cos(a) * rr, cy + math.sin(a) * rr)
            cr.line_to(cx + math.cos(a) * (rr - ln), cy + math.sin(a) * (rr - ln))
            cr.stroke()

        # value arc: soft wide pass then a crisp one
        end = a0 + span * frac
        if frac > 0.001:
            cr.set_line_width(16)
            rgba(cr, accent, 0.16 * fade)
            cr.arc(cx, cy, r, a0, end)
            cr.stroke()
            cr.set_line_width(7)
            rgba(cr, accent, 0.95 * fade)
            cr.arc(cx, cy, r, a0, end)
            cr.stroke()
            # knob
            kx, ky = cx + math.cos(end) * r, cy + math.sin(end) * r
            kr = cairo.RadialGradient(kx, ky, 0, kx, ky, 16)
            kr.add_color_stop_rgba(0, 1, 1, 1, 0.55 * fade)
            kr.add_color_stop_rgba(1, accent[0], accent[1], accent[2], 0.0)
            cr.set_source(kr)
            cr.arc(kx, ky, 16, 0, 2 * math.pi)
            cr.fill()
            rgba(cr, (1, 1, 1), 0.9 * fade)
            cr.arc(kx, ky, 4.2, 0, 2 * math.pi)
            cr.fill()
            # slow shimmer running along the arc
            if frac > 0.06:
                ph = (self.t * 0.20) % 1.0
                mid = a0 + span * frac * ph
                cr.set_line_width(3.0)
                rgba(cr, (1, 1, 1), 0.16 * fade)
                cr.arc(cx, cy, r, max(a0, mid - 0.22), min(end, mid))
                cr.stroke()

        # subtle inner ring anchors the number
        rgba(cr, (1, 1, 1), 0.05)
        cr.set_line_width(1.0)
        cr.arc(cx, cy, r * 0.85, 0, 2 * math.pi)
        cr.stroke()

        # number: big integer, smaller decimal, both on one baseline
        whole, frac = f"{self.temp:.1f}".split(".")
        bs = r * 0.70
        ds = bs * 0.46
        w_whole = measure(cr, whole, bs, spacing=-3)[0] - bs * 0.05
        w_frac = measure(cr, "." + frac, ds, spacing=-1)[0]
        us = ds * 0.70
        w_unit = measure(cr, "°C", us, family=FAMILY)[0]
        gap = bs * 0.07
        total = w_whole + w_frac + gap + w_unit
        x0 = cx - total / 2
        base = cy + bs * 0.36
        a = 0.97 * (0.30 + 0.70 * fade)
        if fade < 0.05:
            text_b(cr, "--", cx, base, bs * 0.62, (1, 1, 1), alpha=0.18,
                   align="center")
            return
        text_b(cr, whole, x0, base, bs, (1, 1, 1), alpha=a, spacing=-3)
        text_b(cr, "." + frac, x0 + w_whole, base, ds, (1, 1, 1), alpha=a * 0.72,
               spacing=-1)
        text_b(cr, "°C", x0 + w_whole + w_frac + gap, base - bs * 0.38, us,
               accent, family=FAMILY, alpha=0.95 * fade)

        text(cr, "TEMPERATURE", cx, cy + r * 0.62, 10.5, (1, 1, 1),
             "normal", "center", 0.34 * fade, spacing=2.6)
        dp = dew_point(self.temp, self.hum)
        if dp is not None:
            text(cr, f"dew point {dp:4.1f} °C", cx, cy + r * 0.80, 12,
                 (1, 1, 1), "normal", "center", 0.42 * fade)
        text(cr, self.conditions(), cx, cy + r * 1.02, 13, accent, "normal",
             "center", 0.62 * fade, spacing=0.8)

    def draw_wind_dial(self, cr, cx, cy, r, accent):
        cr.new_path()      # cairo_arc connects from any current point
        # rings
        cr.set_line_width(1.0)
        rgba(cr, (1, 1, 1), 0.10)
        cr.arc(cx, cy, r, 0, 2 * math.pi)
        cr.stroke()
        for i in range(72):
            a = i * math.pi / 36
            major = i % 6 == 0
            rr = r - (2 if major else 5)
            rgba(cr, (1, 1, 1), 0.26 if major else 0.10)
            cr.set_line_width(1.6 if major else 1.0)
            cr.move_to(cx + math.cos(a) * rr, cy + math.sin(a) * rr)
            cr.line_to(cx + math.cos(a) * (r - 11), cy + math.sin(a) * (r - 11))
            cr.stroke()

        # gust arc on the outside
        gfrac = clamp(self.gust / 16.0, 0.0, 1.0)
        if gfrac > 0.01:
            cr.set_line_width(3.0)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            rgba(cr, accent, 0.30)
            cr.arc(cx, cy, r + 9, -math.pi / 2, -math.pi / 2 + 2 * math.pi * gfrac)
            cr.stroke()

        for ang, lab in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):
            a = math.radians(ang - 90)
            text(cr, lab, cx + math.cos(a) * (r - 25), cy + math.sin(a) * (r - 25),
                 12, (1, 1, 1), "bold", "center", 0.55)

        # needle points at where the wind comes from
        na = 1.0 if self.show_temp >= 0.05 else 0.18
        a = math.radians(self.dir - 90)
        tipx, tipy = cx + math.cos(a) * r * 0.60, cy + math.sin(a) * r * 0.60
        tailx, taily = cx - math.cos(a) * r * 0.24, cy - math.sin(a) * r * 0.24
        px, py = -math.sin(a) * 7, math.cos(a) * 7
        cr.set_line_width(1)
        grd = cairo.LinearGradient(tailx, taily, tipx, tipy)
        grd.add_color_stop_rgba(0, accent[0], accent[1], accent[2], 0.15 * na)
        grd.add_color_stop_rgba(1, accent[0], accent[1], accent[2], 0.95 * na)
        cr.set_source(grd)
        cr.move_to(tipx, tipy)
        cr.line_to(cx + px, cy + py)
        cr.line_to(cx - px, cy - py)
        cr.close_path()
        cr.fill()
        rgba(cr, accent, 0.55 * na)
        cr.set_line_width(2.2)
        cr.move_to(cx, cy)
        cr.line_to(tailx, taily)
        cr.stroke()

        rgba(cr, (1, 1, 1), 0.9 * na)
        cr.arc(cx, cy, 4.0, 0, 2 * math.pi)
        cr.fill()

        ss, us = r * 0.46, r * 0.13
        if self.show_temp < 0.05:
            text_b(cr, "--", cx, cy + r + 30 + ss * 0.36, ss, (1, 1, 1),
                   alpha=0.25, align="center")
            text(cr, "WIND FROM", cx, cy + r + 30 + ss * 0.36 + 46, 9.5,
                 (1, 1, 1), "normal", "center", 0.22, spacing=1.6)
            return
        w_num = measure(cr, f"{self.wind:.1f}", ss, spacing=-1)[0]
        w_u = measure(cr, "m/s", us, family=FAMILY, weight="normal")[0]
        gx = cx - (w_num + 6 + w_u) / 2
        wspd_base = cy + r + 30 + ss * 0.36
        text_b(cr, f"{self.wind:.1f}", gx, wspd_base, ss, (1, 1, 1), spacing=-1)
        text_b(cr, "m/s", gx + w_num + 6, wspd_base, us, (1, 1, 1), weight="normal",
               family=FAMILY, alpha=0.45)
        compass = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW",
                   "SW", "WSW", "W", "WNW", "NW", "NNW"][int(round(self.dir / 22.5)) % 16]
        text(cr, f"{compass}  {self.dir:.0f}°", cx, wspd_base + 26, 13, accent,
             "bold", "center", 0.85, spacing=0.4)
        text(cr, f"WIND FROM   gust {self.gust:.1f}", cx, wspd_base + 46, 9.5,
             (1, 1, 1), "normal", "center", 0.32, spacing=1.6)

    def draw_humidity(self, cr, x, y, w, h, accent):
        cr.new_path()      # cairo_arc connects from any current point
        label_col = (1, 1, 1)
        if self.show_temp < 0.05:
            text(cr, "HUMIDITY", x + w / 2, y - 18, 9.5, label_col, "normal",
                 "center", 0.22, spacing=2.6)
            text(cr, "--", x + w / 2, y - 45, 21, label_col, "bold",
                 "center", 0.3)
            rounded_rect(cr, x, y, w, h, w / 2)
            rgba(cr, (1, 1, 1), 0.05)
            cr.fill()
            return
        text(cr, "HUMIDITY", x + w / 2, y - 18, 9.5, label_col, "normal",
             "center", 0.34, spacing=2.6)
        text(cr, f"{self.hum:.0f}%", x + w / 2, y - 45, 21, label_col, "bold",
             "center", 0.9)

        rounded_rect(cr, x, y, w, h, w / 2)
        rgba(cr, (1, 1, 1), 0.06)
        cr.fill()
        rounded_rect(cr, x, y, w, h, w / 2)
        rgba(cr, (1, 1, 1), 0.10)
        cr.set_line_width(1.0)
        cr.stroke()

        frac = clamp(self.hum / 100.0, 0.0, 1.0)
        fh = h * frac
        if fh > 3:
            cr.save()
            rounded_rect(cr, x, y, w, h, w / 2)
            cr.clip()
            g = cairo.LinearGradient(0, y + h - fh, 0, y + h)
            g.add_color_stop_rgba(0, 0.45, 0.72, 1.0, 0.85)
            g.add_color_stop_rgba(1, 0.20, 0.45, 0.95, 0.55)
            cr.set_source(g)
            cr.rectangle(x, y + h - fh, w, fh)
            cr.fill()
            rgba(cr, (1, 1, 1), 0.5)
            cr.set_line_width(1.4)
            cr.move_to(x + 3, y + h - fh + 1.4)
            cr.line_to(x + w - 3, y + h - fh + 1.4)
            cr.stroke()
            # light sheen sliding down the column
            ph = (self.t * 0.22) % 1.4 - 0.2
            sy = y + h - fh + fh * ph
            sg = cairo.LinearGradient(0, sy - 18, 0, sy + 18)
            sg.add_color_stop_rgba(0, 1, 1, 1, 0.0)
            sg.add_color_stop_rgba(0.5, 1, 1, 1, 0.16)
            sg.add_color_stop_rgba(1, 1, 1, 1, 0.0)
            cr.set_source(sg)
            cr.rectangle(x, sy - 18, w, 36)
            cr.fill()
            cr.restore()

        dp = dew_point(self.temp, self.hum)
        if dp is not None:
            text(cr, f"dew {dp:.0f}°", x + w / 2, y + h + 16, 11, label_col,
                 "normal", "center", 0.4)

    def draw_rain_chip(self, cr, x, y, w, accent):
        cr.new_path()      # cairo_arc connects from any current point
        if self.rain is None:
            return
        raining = self.rain_boost > 0.05
        text(cr, "RAIN", x + w / 2, y, 9.5, (1, 1, 1), "normal", "center", 0.34,
             spacing=2.6)
        text(cr, f"{self.rain:.1f} mm", x + w / 2, y + 17, 12.5,
             (0.70, 0.86, 1.0) if raining else (1, 1, 1), "normal", "center",
             0.75 if raining else 0.5)
        text(cr, "raining" if raining else "dry", x + w / 2, y + 34, 10,
             (0.70, 0.86, 1.0) if raining else (1, 1, 1), "normal", "center",
             0.6 if raining else 0.3)

    def conditions(self):
        t, wd = self.temp, self.wind
        if t < 0:
            temp_word = "freezing"
        elif t < 8:
            temp_word = "cold"
        elif t < 14:
            temp_word = "cool"
        elif t < 20:
            temp_word = "mild"
        elif t < 26:
            temp_word = "warm"
        else:
            temp_word = "hot"
        if wd < 0.4:
            wind_word = "calm"
        elif wd < 2:
            wind_word = "light air"
        elif wd < 4:
            wind_word = "light breeze"
        elif wd < 6:
            wind_word = "moderate breeze"
        elif wd < 9:
            wind_word = "fresh wind"
        else:
            wind_word = "strong wind"
        return f"{temp_word}  \u00b7  {wind_word}"

    def draw_hint(self, cr, w, h):
        if self.t > 22.0:
            return
        a = clamp((22.0 - self.t) / 6.0, 0.0, 1.0) * 0.28
        text(cr, "drag to move   \u00b7   F11 fullscreen   \u00b7   C data source   \u00b7   esc quit",
             w - 34, h - 14, 10.5, (1, 1, 1), "normal", "right", a, spacing=0.5)

    def draw_history(self, cr, x, y, w, h, accent):
        cr.new_path()      # cairo_arc connects from any current point
        hist = [p for p in self.history if p.get("temp_c") is not None]
        key = (round(w), round(h), len(hist), hist[-1]["t"] if hist else 0,
               tuple(round(c * 20) / 20 for c in accent))
        if self._hist_key == key and self._hist_cache is not None:
            cr.set_source_surface(self._hist_cache, x, y)
            cr.paint()
            return
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, int(w)),
                                  max(1, int(h)))
        c = cairo.Context(surf)
        c.translate(-x, -y)
        self._render_history(c, x, y, w, h, accent, hist)
        self._hist_cache, self._hist_key = surf, key
        cr.set_source_surface(surf, x, y)
        cr.paint()

    def _render_history(self, cr, x, y, w, h, accent, hist):
        cr.new_path()      # cairo_arc connects from any current point
        rounded_rect(cr, x, y, w, h, 16)
        rgba(cr, (1, 1, 1), 0.035)
        cr.fill()
        rounded_rect(cr, x, y, w, h, 16)
        rgba(cr, (1, 1, 1), 0.07)
        cr.set_line_width(1.0)
        cr.stroke()

        text(cr, "TEMPERATURE, THIS SESSION", x + 18, y + 17, 9.5, (1, 1, 1),
             "normal", "left", 0.34, spacing=2.4)
        if len(hist) < 2:
            text(cr, "collecting - one point per packet, about every 16 s",
                 x + 18, y + h / 2 + 8, 12, (1, 1, 1), "normal", "left", 0.35)
            return

        padl, padr, padt, padb = 46, 46, 30, 22
        plot_w, plot_h = w - padl - padr, h - padt - padb
        vals = [p["temp_c"] for p in hist]
        lo, hi = min(vals), max(vals)
        if hi - lo < 1.0:
            mid = (hi + lo) / 2
            lo, hi = mid - 0.5, mid + 0.5
        m = (hi - lo) * 0.18
        lo, hi = lo - m, hi + m
        t0, t1 = hist[0]["t"], hist[-1]["t"] or hist[0]["t"] + 1

        def X(tt):
            return x + padl + (tt - t0) / max(1e-6, t1 - t0) * plot_w

        def Y(v):
            return y + padt + plot_h - (v - lo) / (hi - lo) * plot_h

        # gridlines
        for i in range(3):
            gy = y + padt + plot_h * i / 2
            rgba(cr, (1, 1, 1), 0.05)
            cr.set_line_width(1.0)
            cr.move_to(x + padl, gy)
            cr.line_to(x + padl + plot_w, gy)
            cr.stroke()
        text(cr, f"{hi:.0f}°", x + 16, y + padt + 4, 10, (1, 1, 1), "normal", "left", 0.35)
        text(cr, f"{lo:.0f}°", x + 16, y + padt + plot_h - 4, 10, (1, 1, 1),
             "normal", "left", 0.35)

        # area
        cr.move_to(X(hist[0]["t"]), y + padt + plot_h)
        for p in hist:
            cr.line_to(X(p["t"]), Y(p["temp_c"]))
        cr.line_to(X(hist[-1]["t"]), y + padt + plot_h)
        cr.close_path()
        g = cairo.LinearGradient(0, y + padt, 0, y + padt + plot_h)
        g.add_color_stop_rgba(0, accent[0], accent[1], accent[2], 0.26)
        g.add_color_stop_rgba(1, accent[0], accent[1], accent[2], 0.0)
        cr.set_source(g)
        cr.fill()

        # glowing stroke
        for width, alpha in ((7.0, 0.10), (3.4, 0.28), (1.8, 0.95)):
            cr.set_line_width(width)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            rgba(cr, accent, alpha)
            cr.move_to(X(hist[0]["t"]), Y(hist[0]["temp_c"]))
            for p in hist[1:]:
                cr.line_to(X(p["t"]), Y(p["temp_c"]))
            cr.stroke()

        last = hist[-1]
        lx, ly = X(last["t"]), Y(last["temp_c"])
        g = cairo.RadialGradient(lx, ly, 0, lx, ly, 11)
        g.add_color_stop_rgba(0, 1, 1, 1, 0.55)
        g.add_color_stop_rgba(1, accent[0], accent[1], accent[2], 0.0)
        cr.set_source(g)
        cr.arc(lx, ly, 11, 0, 2 * math.pi)
        cr.fill()
        rgba(cr, (1, 1, 1), 0.95)
        cr.arc(lx, ly, 3.0, 0, 2 * math.pi)
        cr.fill()

        text(cr, time.strftime("%H:%M", time.localtime(t0)), x + padl + 18,
             y + h - 8, 10, (1, 1, 1), "normal", "center", 0.3)
        text(cr, time.strftime("%H:%M", time.localtime(t1)), x + padl + plot_w - 18,
             y + h - 8, 10, (1, 1, 1), "normal", "center", 0.3)
        text(cr, f"now {hist[-1]['temp_c']:.1f}°   min {min(vals):.1f}°   "
                 f"max {max(vals):.1f}°   {len(hist)} readings",
             x + w - 16, y + 17, 10, (1, 1, 1), "normal", "right", 0.4, spacing=0.3)





def demo_model(hour=None):
    """Plausible data so --snapshot can render without the radio."""
    now = time.time()
    hist = []
    for i in range(48):
        t = now - (48 - i) * 16
        hist.append({
            "t": t,
            "temp_c": 10.4 + 1.9 * math.sin(i / 7.0) + 0.35 * math.sin(i / 2.1),
            "hum": 84 + 4 * math.sin(i / 9.0),
            "wind": 2.2 + 1.4 * math.sin(i / 5.0),
            "gust": 3.4 + 1.6 * math.sin(i / 4.0),
            "dir": (200 + 70 * math.sin(i / 6.0)) % 360,
            "rain": 162.2,
            "battery_ok": 0,
            "snr": 9.1,
        })
    return {
        "station": {"model": "Cotech-367959", "id": 189, "modulation": "ASK",
                    "freq_mhz": 433.914},
        "latest": hist[-1],
        "last_seen": now - 3,
        "packets": 412,
        "history": hist,
        "others": 0,
        "status": "listening",
    }


def snapshot(path, width=1180, height=760, model=None, seconds=6.0, hour=None):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surf)
    view = View()
    view.hour_override = hour
    model = model or demo_model()
    steps = int(seconds * 60)
    for _ in range(steps):
        view.update(model, 1 / 60)
        view.t += 1 / 60
    view.draw(cr, width, height, 0.0)
    surf.write_to_png(path)
    print(f"wrote {path} ({width}x{height})")


def build_source(target):
    """Create and start the data source described by `target`."""
    if target.get("local"):
        from .radio import LocalFeed
        return LocalFeed(freq=target.get("freq", 433.92),
                         gain=target.get("gain", 12.0),
                         interval=target.get("interval", 8.0))
    from .client import RemoteSource
    return RemoteSource(target["host"], target["port"])


class App(Gtk.Application):
    def __init__(self, source, target, fps=30, fullscreen=False):
        # NON_UNIQUE: launching with a different --host must open its own window
        # instead of being forwarded to (and ignored by) an already running one
        super().__init__(application_id="uk.local.WeatherDisplay",
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.source = source
        self.target = target
        self.fullscreen = fullscreen
        self.frame_ms = max(8, int(1000 / fps))
        self.view = View()
        self.last = time.time()
        self.hist_ver = -1
        self.model = {}
        self.frames = 0
        self._selftest_start = None
        self.settings_dialog = None
        self.view.source_label = settings.label(target)

    def do_activate(self):
        win = Gtk.ApplicationWindow(application=self, title="Garden Weather")
        win.set_decorated(False)
        win.set_default_size(1180, 760)
        area = Gtk.DrawingArea()
        area.set_draw_func(self.on_draw)
        handle = Gtk.WindowHandle()
        handle.set_child(area)
        win.set_child(handle)
        self.win, self.area = win, area

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        win.add_controller(keys)
        win.present()
        if self.fullscreen:
            win.fullscreen()
        GLib.timeout_add(self.frame_ms, self.tick)
        if self.selftest:
            GLib.timeout_add_seconds(30, self.capture_window)

    def capture_window(self):
        """Headless liveness check: is the window drawing, is data arriving?"""
        if self._selftest_start is None:
            self._selftest_start = time.time()
        if self.model.get("latest") is None and time.time() - self._selftest_start < 40:
            GLib.timeout_add_seconds(5, self.capture_window)
            return False
        print(f"drawn {self.frames} frames; status={self.model.get('status')}; "
              f"latest={self.model.get('latest')}")
        self.quit()
        return False

    def set_source(self, target):
        """Swap the data source live, without restarting the window."""
        try:
            source = build_source(target)
        except Exception as e:                   # noqa: BLE001 - show the reason
            self.view.source_label = f"{settings.label(target)} (failed: {e})"
            return False
        source.start()
        self.source = source
        self.target = target
        self.hist_ver = -1
        self.view.reset()
        self.view.source_label = settings.label(target)
        return True

    def open_settings(self):
        if self.settings_dialog is not None:
            self.settings_dialog.present()
            return
        target = dict(self.target)
        dlg = Gtk.Window(transient_for=self.win, modal=True, title="Data source")
        self.settings_dialog = dlg
        dlg.connect("close-request", self._settings_closed)
        dlg.set_default_size(380, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for edge in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{edge}")(18)

        title = Gtk.Label(xalign=0)
        title.set_markup("<b>Where should the display get its data?</b>")
        box.append(title)

        local = Gtk.CheckButton(label="Use a radio attached to this machine")
        local.set_active(bool(target.get("local")))
        box.append(local)

        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.attach(Gtk.Label(label="Collector host", xalign=0), 0, 0, 1, 1)
        host = Gtk.Entry()
        host.set_text(target.get("host") or settings.DEFAULT_HOST)
        host.set_hexpand(True)
        grid.attach(host, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Port", xalign=0), 0, 1, 1, 1)
        port = Gtk.Entry()
        port.set_text(str(target.get("port") or settings.DEFAULT_PORT))
        port.set_input_purpose(Gtk.InputPurpose.DIGITS)
        grid.attach(port, 1, 1, 1, 1)
        box.append(grid)

        problem = Gtk.Label(xalign=0)
        problem.add_css_class("error")
        box.append(problem)

        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        keep = Gtk.Button(label="Save")
        keep.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(keep)
        box.append(buttons)
        dlg.set_child(box)

        def sync(*_):
            live = not local.get_active()
            for w in (host, port):
                w.set_sensitive(live)

        def apply(*_):
            new = {"local": local.get_active()}
            if not new["local"]:
                new["host"] = host.get_text().strip() or settings.DEFAULT_HOST
                try:
                    new["port"] = int(port.get_text().strip())
                except ValueError:
                    problem.set_text("Port must be a number.")
                    return
                if not 0 < new["port"] < 65536:
                    problem.set_text("Port must be between 1 and 65535.")
                    return
            for k in ("freq", "gain", "interval"):
                if k in self.target:
                    new[k] = self.target[k]
            try:
                # only the source itself is a setting; freq/gain belong to --local
                settings.save({k: new[k] for k in ("local", "host", "port")
                               if k in new})
            except OSError as e:
                problem.set_text(f"Cannot save settings: {e}")
                return
            self.set_source(new)
            dlg.close()

        local.connect("toggled", sync)
        cancel.connect("clicked", lambda *_: dlg.close())
        keep.connect("clicked", apply)
        host.connect("activate", apply)
        port.connect("activate", apply)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, kv, *_: (
            dlg.close() if kv == Gdk.KEY_Escape else None))
        dlg.add_controller(keys)
        sync()
        dlg.present()
        host.grab_focus()

    def _settings_closed(self, *_):
        self.settings_dialog = None
        return False

    def on_key(self, _c, keyval, _code, _state):
        if keyval == Gdk.KEY_c:
            self.open_settings()
            return True
        if keyval in (Gdk.KEY_Escape, Gdk.KEY_q):
            self.quit()
            return True
        if keyval == Gdk.KEY_F11:
            if self.win.is_fullscreen():
                self.win.unfullscreen()
            else:
                self.win.fullscreen()
            return True
        return False

    def tick(self):
        now = time.time()
        dt = min(0.1, now - self.last)
        self.last = now
        if self.source.version != self.hist_ver:
            self.hist_ver = self.source.version
            self.model = self.source.snapshot()
        self.view.update(self.model, dt)
        self.area.queue_draw()
        return True

    def on_draw(self, area, cr, width, height):
        self.frames += 1
        dt = 1 / 60
        self.view.draw(cr, width, height, dt)


def main(argv=None):
    from . import __version__

    ap = argparse.ArgumentParser(
        prog="sdrweather-gui",
        description="Live display for a 433 MHz weather station.")
    ap.add_argument("--host", default=None,
                    help="collector host to read from (e.g. garage.local)")
    ap.add_argument("--port", type=int, default=None,
                    help="collector HTTP port (default 8721, or the saved setting)")
    ap.add_argument("--local", action="store_true",
                    help="use a radio attached to this machine instead of a collector")
    ap.add_argument("--fullscreen", action="store_true", help="start fullscreen")
    ap.add_argument("--fps", type=int, default=30,
                    help="redraw rate; 20 cuts the animation CPU cost")
    ap.add_argument("--snapshot", metavar="PNG",
                    help="render one frame of demo data and exit")
    ap.add_argument("--width", type=int, default=1180)
    ap.add_argument("--height", type=int, default=760)
    ap.add_argument("--hour", type=float, default=None,
                    help="pretend it is this hour (snapshot only)")
    ap.add_argument("--freq", type=float, default=433.92, help="MHz (--local only)")
    ap.add_argument("--gain", type=float, default=12.0,
                    help="0 = most sensitive, 42 = deafest (--local only)")
    ap.add_argument("--interval", type=float, default=8.0,
                    help="capture segment seconds (--local only)")
    ap.add_argument("--selftest", action="store_true",
                    help="check that the window draws and data arrives, then exit")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)

    if a.snapshot:
        snapshot(a.snapshot, a.width, a.height, hour=a.hour)
        return 0

    target = settings.resolve(a.host, a.port, a.local)
    target.update({"freq": a.freq, "gain": a.gain, "interval": a.interval})
    source = build_source(target)
    source.start()

    app = App(source, target, fps=a.fps, fullscreen=a.fullscreen)
    app.selftest = a.selftest
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
