"""Driver display on the PiSugar Whisplay HAT (Pi Zero 2 W, first model).

The Whisplay HAT (Hardware/whisplay-hat.md) is the driver-facing part of
DRIFTS: a 1.69" 240 x 280 colour LCD, an RGB LED, a speaker and a button.
What it shows is the Pi's own alertness score (the camera's face score and
its drowsy alert, drifts/ui_model.py), the same alert that runs the buzzer and
motors on the Pi (drifts/actuators.py). With the optional driving module linked
(OBD-II), its combined score is shown instead.

    python -m drifts.whisplay_ui --demo          # on the Pi: cycle OK -> Level 1 -> Level 2 on the HAT
    python -m drifts.whisplay_ui --demo --sim    # anywhere: writes the screens as PNGs instead
    python -m drifts.whisplay_ui --gallery       # every screen as a PNG + one contact sheet

In the car it runs inside `python -m drifts` (drifts/app.py) when
[whisplay] enabled = true in config.toml: driving-module data only. With the camera
pipeline, `python -m drifts.live --face mesh --esp uart --whisplay` adds the
eye, blink and head-pose readings.

The screen is a status display: the driver does nothing on it. Everything
the driver chooses happens in the phone app; the LCD follows.

What it does:
  screen  welcome while starting, then the alertness score on its own (a ring
          gauge, green / yellow / red by the alert level, drifts/ui_model.py).
          It changes by itself:
            calibration  while a calibration started in the phone app runs
                         (quick road pose, the 9-pose profile or the accuracy
                         test), then "Calibration complete" for 3 s
            I am awake   when an alert has lasted awake_after_s: asks the driver
                         to say "I am awake" (Level 3 check-in), awake_window_s
  LED     green = OK, yellow = Intervention 1, red 1 s/1 s = Intervention 2,
          red slow blink = no score (camera lost), blue = starting
  voice   the clips in Voice/clips (Voice/phrases.json) on level changes,
          lost links, a finished calibration and the awake check, played on
          the HAT's speaker
  button  screen brightness (short press: 10 -> 30 -> 50 -> 70 -> 100 %,
          remembered over restarts), plus developer actions (config.toml
          [whisplay]): brightness_up / _down, repeat_voice, calibrate,
          awake_check (shows the awake screen) or none.
          During an alert or the awake check any press confirms "I'm awake"
          (the backup until the voice reply is built). A press never silences
          the buzzer or motors.

Pure parts (render, led_color, VoiceDirector, ButtonDecoder) are tested in
tests/test_whisplay_ui.py without the HAT.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import shlex
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Callable, Optional

from drifts.config import WhisplayConfig
from drifts.ui_model import (BANDS, CAUTION, HIGH, RGB, UNAVAILABLE, UiState, band_color,  # noqa: F401
                             state_from_live, state_from_status)  # noqa: F401  (re-exported)

log = logging.getLogger(__name__)

W, H = 240, 280
REPO = Path(__file__).resolve().parents[2]
PHRASES = REPO / "Voice" / "phrases.json"
CLIPS = REPO / "Voice" / "clips"

# Colours: the shared design tokens (drifts/ui_model.py).
BG = RGB["lcd_bg"]
SURFACE = RGB["lcd_surface"]
LINE = RGB["lcd_line"]
TRACK = RGB["track"]
MAROON = RGB["burgundy"]
MAROON_DEEP = RGB["burgundy_deep"]
ACCENT = RGB["burgundy_accent"]
BUTTON = RGB["button"]
INK = RGB["lcd_text"]
MUTED = RGB["lcd_muted"]
GREEN, YELLOW, RED, GREY = RGB["green"], RGB["yellow"], RGB["red"], RGB["grey"]
DARK_INK = (11, 11, 13)
ON_BAR = (255, 255, 255)        # text and icons on the maroon bars: white in both themes

# Light and dark screens (phone app, or the button's "theme" action; [whisplay] theme).
THEMES = {
    "dark": {"BG": RGB["lcd_bg"], "SURFACE": RGB["lcd_surface"], "LINE": RGB["lcd_line"],
             "TRACK": RGB["track"], "INK": RGB["lcd_text"], "MUTED": RGB["lcd_muted"]},
    "light": {"BG": (244, 244, 246), "SURFACE": (255, 255, 255), "LINE": (222, 222, 228),
              "TRACK": (226, 226, 232), "INK": RGB["text"], "MUTED": RGB["text_muted"]},
}
THEME = "dark"


def apply_theme(name: str) -> str:
    """Switch the screen colours (module-wide: every view reads them when it draws)."""
    global THEME, BG, SURFACE, LINE, TRACK, INK, MUTED
    name = name if name in THEMES else "dark"
    t = THEMES[name]
    BG, SURFACE, LINE, TRACK, INK, MUTED = t["BG"], t["SURFACE"], t["LINE"], t["TRACK"], t["INK"], t["MUTED"]
    THEME = name
    return name

BOOT_S = 4.0
S = 2                       # drawn at 2x, then scaled down: smooth arcs and text

# Every screen. The UI picks one by itself (WhisplayUI.view); there are no pages to flip.
VIEWS = ("welcome", "calibration", "score", "awake", "shutdown", "face", "start")
DONE_S = 3.0                # "Calibration complete" stays this long


# ---------------------------------------------------------------- LED
def led_color(st: UiState, now: float, booted: bool = True) -> tuple:
    if not booted:
        return (0, 0, 120)                                   # blue while starting
    if st.tier >= 2:
        return (255, 0, 0) if (now % 2.0) < 1.0 else (0, 0, 0)   # with the buzzer's 1 s / 1 s
    if st.score is None:
        return (255, 0, 0) if (now % 1.0) < 0.5 else (0, 0, 0)   # no score (camera lost): slow red blink
    if st.tier == 1:
        return (255, 170, 0)
    return (0, 200, 40)


# ---------------------------------------------------------------- fonts
FONT_DIRS = ("/usr/share/fonts/opentype/inter", "/usr/share/fonts/truetype/inter",
             str(Path.home() / ".local/share/fonts"), "/usr/share/fonts/truetype/dejavu")
WEIGHTS = {700: ("Inter-Bold.otf", "Inter-Bold.ttf", "DejaVuSans-Bold.ttf"),
           600: ("Inter-SemiBold.otf", "Inter-SemiBold.ttf", "DejaVuSans-Bold.ttf"),
           500: ("Inter-Medium.otf", "Inter-Medium.ttf", "DejaVuSans.ttf"),
           400: ("Inter-Regular.otf", "Inter-Regular.ttf", "DejaVuSans.ttf")}
_font_cache: dict = {}


def font(size: int, weight: int = 400):
    """Inter (fonts-inter) at size px, falling back to DejaVu Sans."""
    from PIL import ImageFont
    key = (size, weight)
    if key not in _font_cache:
        f = None
        for name in WEIGHTS[weight]:
            for d in FONT_DIRS:
                try:
                    f = ImageFont.truetype(str(Path(d) / name), size * S)
                    break
                except OSError:
                    continue
            if f:
                break
        _font_cache[key] = f or ImageFont.load_default()
    return _font_cache[key]


def font_name() -> str:
    f = font(14)
    return getattr(f, "path", "built-in")


# ---------------------------------------------------------------- drawing helpers (logical 240 x 280 px)
class Canvas:
    def __init__(self, size=(W, H), bg=None):
        from PIL import Image, ImageDraw
        self.size = size                      # (240, 280) portrait; (280, 240) for the landscape welcome
        self.img = Image.new("RGB", (size[0] * S, size[1] * S), BG if bg is None else bg)
        self.d = ImageDraw.Draw(self.img)

    def _p(self, *v):
        return [round(x * S) for x in v]

    def text(self, x, y, s, size=14, weight=400, fill=None, anchor="la"):
        fill = INK if fill is None else fill
        self.d.text(self._p(x, y), s, font=font(size, weight), fill=fill, anchor=anchor)

    def width(self, s, size=14, weight=400) -> float:
        return self.d.textlength(s, font=font(size, weight)) / S

    def rect(self, x0, y0, x1, y1, fill=None, outline=None, width=1):
        self.d.rectangle(self._p(x0, y0, x1, y1), fill=fill, outline=outline, width=round(width * S))

    def rrect(self, x0, y0, x1, y1, r, fill=None, outline=None, width=1):
        self.d.rounded_rectangle(self._p(x0, y0, x1, y1), radius=r * S, fill=fill, outline=outline,
                                 width=round(width * S))

    def line(self, pts, fill=None, width=1.6, joint="curve"):
        fill = INK if fill is None else fill
        self.d.line([round(v * S) for p in pts for v in p], fill=fill, width=max(1, round(width * S)), joint=joint)

    def circle(self, x, y, r, fill=None, outline=None, width=1.6):
        self.d.ellipse(self._p(x - r, y - r, x + r, y + r), fill=fill, outline=outline,
                       width=max(1, round(width * S)))

    def arc(self, x, y, r, start, end, fill, width=1.6):
        self.d.arc(self._p(x - r, y - r, x + r, y + r), start, end, fill=fill, width=max(1, round(width * S)))

    def poly(self, pts, fill=None, outline=None, width=1.6):
        self.d.polygon([round(v * S) for p in pts for v in p], fill=fill, outline=outline,
                       width=max(1, round(width * S)) if outline else 0)

    def done(self):
        from PIL import Image
        return self.img.resize(self.size, Image.LANCZOS)


def mix(a, b, t):
    """Colour a blended toward b by t (0-1)."""
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


# ---------------------------------------------------------------- icons: simple line icons, size ~ 16 px
def icon(c: Canvas, name: str, x: float, y: float, col=None, s: float = 16, bg=None) -> None:
    """Draws icon `name` centred on (x, y), about s px across (bg: the colour behind it)."""
    col = INK if col is None else col
    bg = BG if bg is None else bg
    h = s / 2
    w = max(1.4, s / 10)
    if name == "check":
        c.circle(x, y, h, fill=col)
        c.line([(x - h * .45, y), (x - h * .1, y + h * .38), (x + h * .5, y - h * .35)], fill=bg, width=w * 1.2)
    elif name == "warning":
        c.poly([(x, y - h), (x + h * 1.1, y + h * .85), (x - h * 1.1, y + h * .85)], outline=col, width=w)
        c.line([(x, y - h * .3), (x, y + h * .25)], fill=col, width=w)
        c.circle(x, y + h * .55, w * .6, fill=col)
    elif name == "alert":
        c.circle(x, y, h, outline=col, width=w)
        c.line([(x, y - h * .5), (x, y + h * .1)], fill=col, width=w)
        c.circle(x, y + h * .45, w * .6, fill=col)
    elif name == "dash":
        c.circle(x, y, h, outline=col, width=w)
        c.line([(x - h * .45, y), (x + h * .45, y)], fill=col, width=w)
    elif name == "eye":
        c.arc(x, y + h * .9, h * 1.35, 222, 318, col, w)
        c.arc(x, y - h * .9, h * 1.35, 42, 138, col, w)
        c.circle(x, y, h * .38, fill=col)
    elif name in ("person", "user"):
        c.circle(x, y - h * .45, h * .42, outline=col, width=w)
        c.arc(x, y + h * 1.0, h * .85, 200, 340, col, w)
    elif name == "gauge":
        c.arc(x, y + h * .3, h, 180, 360, col, w)
        c.line([(x, y + h * .3), (x + h * .5, y - h * .3)], fill=col, width=w)
    elif name == "car":
        c.rrect(x - h, y - h * .1, x + h, y + h * .55, h * .25, outline=col, width=w)
        c.line([(x - h * .7, y - h * .1), (x - h * .45, y - h * .65), (x + h * .45, y - h * .65), (x + h * .7, y - h * .1)],
               fill=col, width=w)
        c.circle(x - h * .55, y + h * .7, h * .2, fill=col)
        c.circle(x + h * .55, y + h * .7, h * .2, fill=col)
    elif name == "speaker":
        c.poly([(x - h, y - h * .3), (x - h * .5, y - h * .3), (x, y - h * .8), (x, y + h * .8),
                (x - h * .5, y + h * .3), (x - h, y + h * .3)], outline=col, width=w)
        c.arc(x + h * .1, y, h * .45, -50, 50, col, w)
        c.arc(x + h * .1, y, h * .85, -50, 50, col, w)
    elif name == "vibe":
        c.rrect(x - h * .4, y - h * .8, x + h * .4, y + h * .8, h * .2, outline=col, width=w)
        for sx in (-1, 1):
            c.line([(x + sx * h * .7, y - h * .45), (x + sx * h * .9, y - h * .15), (x + sx * h * .7, y + h * .15),
                    (x + sx * h * .9, y + h * .45)], fill=col, width=w * .8)
    elif name == "link":                     # radio waves: a Bluetooth link
        c.circle(x, y + h * .55, w * .8, fill=col)
        c.arc(x, y + h * .55, h * .55, 225, 315, col, w)
        c.arc(x, y + h * .55, h * 1.05, 225, 315, col, w)
    elif name == "chip":
        c.rrect(x - h * .6, y - h * .6, x + h * .6, y + h * .6, h * .15, outline=col, width=w)
        for k in (-.3, .3):
            for a, b in (((x + k * h, y - h * .6), (x + k * h, y - h)), ((x + k * h, y + h * .6), (x + k * h, y + h)),
                         ((x - h * .6, y + k * h), (x - h, y + k * h)), ((x + h * .6, y + k * h), (x + h, y + k * h))):
                c.line([a, b], fill=col, width=w * .8)
    elif name == "camera":
        c.rrect(x - h, y - h * .45, x + h, y + h * .7, h * .2, outline=col, width=w)
        c.line([(x - h * .35, y - h * .45), (x - h * .2, y - h * .75), (x + h * .2, y - h * .75), (x + h * .35, y - h * .45)],
               fill=col, width=w)
        c.circle(x, y + h * .1, h * .35, outline=col, width=w)
    elif name == "pi":
        for dx, dy in ((-.35, -.1), (.35, -.1), (0, .25), (-.35, .55), (.35, .55), (0, -.45)):
            c.circle(x + dx * h, y + dy * h, h * .27, outline=col, width=w * .8)
        c.line([(x - h * .3, y - h * .9), (x, y - h * .7), (x + h * .3, y - h * .9)], fill=col, width=w * .8)
    elif name == "wifi":
        c.circle(x, y + h * .6, w * .8, fill=col)
        for r in (.5, .9, 1.3):
            c.arc(x, y + h * .6, h * r, 225, 315, col, w)
    elif name == "sliders":
        for k, p in ((-.5, -.3), (0, .4), (.5, -.1)):
            c.line([(x - h, y + k * h), (x + h, y + k * h)], fill=col, width=w * .8)
            c.circle(x + p * h, y + k * h, h * .22, fill=BG, outline=col, width=w * .8)
    elif name == "target":
        c.circle(x, y, h * .65, outline=col, width=w)
        for a, b in (((x, y - h), (x, y - h * .35)), ((x, y + h), (x, y + h * .35)),
                     ((x - h, y), (x - h * .35, y)), ((x + h, y), (x + h * .35, y))):
            c.line([a, b], fill=col, width=w)
    elif name == "mic":
        c.rrect(x - h * .3, y - h, x + h * .3, y + h * .25, h * .3, outline=col, width=w)
        c.arc(x, y - h * .05, h * .6, 20, 160, col, w)
        c.line([(x, y + h * .55), (x, y + h * .95)], fill=col, width=w)
    elif name == "sparkle":
        pts = []
        for i in range(8):
            a = math.pi / 4 * i - math.pi / 2
            r = h if i % 2 == 0 else h * .28
            pts.append((x + r * math.cos(a), y + r * math.sin(a)))
        c.poly(pts, outline=col, width=w)
        c.line([(x + h * .85, y - h * .95), (x + h * .85, y - h * .55)], fill=col, width=w * .8)
        c.line([(x + h * .65, y - h * .75), (x + h * 1.05, y - h * .75)], fill=col, width=w * .8)
    elif name == "pin":
        c.circle(x, y - h * .3, h * .62, outline=col, width=w)
        c.line([(x - h * .55, y), (x, y + h), (x + h * .55, y)], fill=col, width=w)
        c.circle(x, y - h * .3, h * .22, fill=col)
    elif name == "phone":
        c.line([(x - h * .7, y - h * .8), (x - h * .35, y - h * .85), (x - h * .15, y - h * .4), (x - h * .4, y - h * .15),
                (x + h * .15, y + h * .4), (x + h * .4, y + h * .15), (x + h * .85, y + h * .35), (x + h * .8, y + h * .7),
                (x + h * .4, y + h * .9), (x - h * .5, y + h * .1), (x - h * .85, y - h * .4), (x - h * .7, y - h * .8)],
               fill=col, width=w)
    elif name == "chat":
        c.rrect(x - h, y - h * .75, x + h, y + h * .45, h * .3, outline=col, width=w)
        c.line([(x - h * .4, y + h * .45), (x - h * .55, y + h * .95), (x, y + h * .45)], fill=col, width=w)
        for dx in (-.45, 0, .45):
            c.circle(x + dx * h, y - h * .15, w * .7, fill=col)
    elif name == "chevron":
        c.line([(x - h * .25, y - h * .5), (x + h * .25, y), (x - h * .25, y + h * .5)], fill=col, width=w)
    elif name == "clock":
        c.circle(x, y, h * .85, outline=col, width=w)
        c.line([(x, y - h * .5), (x, y), (x + h * .4, y + h * .25)], fill=col, width=w)


# ---------------------------------------------------------------- shared pieces
def _fmt(v, fmt="{:.0f}", unit=""):
    return "--" if v is None else fmt.format(v) + unit


def header(c: Canvas, st: UiState) -> None:
    """The maroon DRIFTS bar across the whole screen (240 wide, or 280 in landscape)."""
    from PIL import Image
    w = c.size[0]
    grad = Image.new("RGB", (2, 1))
    grad.putpixel((0, 0), MAROON_DEEP)
    grad.putpixel((1, 0), MAROON)
    c.img.paste(grad.resize((w * S, 30 * S), Image.BILINEAR), (0, 0))
    c.text(12, 15, "DRIFTS", 18, 700, ON_BAR, "lm")
    if st.demo:
        x = 14 + c.width("DRIFTS", 18, 700) + 6
        c.rrect(x, 8, x + 36, 22, 4, fill=(255, 255, 255))
        c.text(x + 18, 15, "DEMO", 9, 700, MAROON, "mm")
    if st.esp_linked:                                       # the optional driving module: OBD-II
        x, ok = w - 18, st.obd_ok
        icon(c, "car", x, 15, ON_BAR if ok else (200, 150, 160), 15, bg=MAROON)
        if not ok:
            c.line([(x - 8, 22), (x + 8, 8)], fill=RED, width=1.8)


def header_bar(c: Canvas, text: str) -> None:
    """The maroon top bar with a plain title (bring-up tools)."""
    from PIL import Image
    grad = Image.new("RGB", (2, 1))
    grad.putpixel((0, 0), MAROON_DEEP)
    grad.putpixel((1, 0), MAROON)
    w = c.size[0]                                   # the whole width: 240, or 280 in landscape
    c.img.paste(grad.resize((w * S, 30 * S), Image.BILINEAR), (0, 0))
    c.text(12, 15, "DRIFTS", 18, 700, ON_BAR, "lm")
    c.text(w - 12, 15, text, 13, 600, ON_BAR, "rm")


def title(c: Canvas, text: str, y: float = 47, ico: Optional[str] = None) -> None:
    if ico:
        tw = c.width(text, 17, 600)
        x0 = 120 - (tw + 24) / 2
        icon(c, ico, x0 + 8, y, INK, 16)
        c.text(x0 + 24, y, text, 17, 600, INK, "lm")
    else:
        c.text(120, y, text, 17, 600, INK, "mm")


def rows(c: Canvas, items, y0: float = 66, h: float = 38, value_size: int = 15) -> None:
    """Icon, label, right-aligned value, thin dividers (the metric lists)."""
    for i, (ico, label, value, vcol) in enumerate(items):
        y = y0 + i * h + h / 2
        if i:
            c.line([(14, y - h / 2), (226, y - h / 2)], fill=LINE, width=1)
        icon(c, ico, 26, y, INK, 16)
        c.text(44, y, label, 14, 500, INK, "lm")
        c.text(226, y, value, value_size, 700, vcol or INK, "rm")


def gauge(c: Canvas, x: float, y: float, r: float, thick: float, score: Optional[float], col) -> None:
    """Grey track, coloured arc from 12 o'clock clockwise, rounded ends."""
    c.arc(x, y, r, 0, 360, TRACK, thick)
    if score is None or score <= 0:
        return
    frac = max(0.0, min(1.0, score / 100.0))
    start, end = -90.0, -90.0 + 360.0 * frac
    if frac < 1.0:
        c.arc(x, y, r, start, end, col, thick)
        rc = r - thick / 2
        for a in (start, end):
            c.circle(x + rc * math.cos(math.radians(a)), y + rc * math.sin(math.radians(a)), thick / 2, fill=col)
    else:
        c.arc(x, y, r, 0, 360, col, thick)


def pill(c: Canvas, x0, y0, x1, y1, text, fill, ink=None, ico: Optional[str] = None, size=15, weight=700,
         r: Optional[float] = None):
    ink = INK if ink is None else ink
    c.rrect(x0, y0, x1, y1, r if r is not None else ((y1 - y0) / 2 if y1 - y0 < 30 else 12), fill=fill)
    cy = (y0 + y1) / 2
    tw = c.width(text, size, weight)
    if ico:
        x = (x0 + x1) / 2 - (tw + 22) / 2
        icon(c, ico, x + 8, cy, ink, 16, bg=fill)
        c.text(x + 22, cy, text, size, weight, ink, "lm")
    else:
        c.text((x0 + x1) / 2, cy, text, size, weight, ink, "mm")


def badge(c: Canvas, x1: float, y: float, state: Optional[bool]) -> None:
    text, col = {True: ("Online", GREEN), False: ("Offline", RED), None: ("Unknown", GREY)}[state]
    w = c.width(text, 11, 600) + 24
    c.rrect(x1 - w, y - 10, x1, y + 10, 10, fill=mix(BG, col, 0.22))
    c.circle(x1 - w + 9, y, 3, fill=col)
    c.text(x1 - 8, y, text, 11, 600, col, "rm")


def footer(c: Canvas, text: str, col=None, y: float = 262) -> None:
    c.text(120, y, text, 11, 400, MUTED if col is None else col, "mm")


def wrap(c: Canvas, text: str, width: float, size: int, weight: int = 400) -> list:
    out, line = [], ""
    for word in text.split():
        test = (line + " " + word).strip()
        if c.width(test, size, weight) <= width or not line:
            line = test
        else:
            out.append(line)
            line = word
    if line:
        out.append(line)
    return out


# ---------------------------------------------------------------- views
BARS = ((255, 255, 255), (255, 255, 0), (0, 255, 0), (0, 255, 255), (255, 0, 255), (255, 0, 0), (0, 0, 255))
WELCOME_RED = (190, 24, 44)                 # the logo's red


ASSETS = Path(__file__).with_name("assets")
WELCOME_LOGO = ASSETS / "drifts_logo_full.png"       # globe + road, DRIFTS, DRIVER SAFETY (on white)
WELCOME_BG = (255, 255, 255)
WELCOME_TRACK = (232, 232, 234)
WELCOME_MUTED = (110, 110, 116)
_welcome_cache: dict = {}


def welcome_logo():
    """The DRIFTS logo (PIL, RGB on white), or None if the file can't be read."""
    if "logo" not in _welcome_cache:
        from PIL import Image
        try:
            _welcome_cache["logo"] = Image.open(WELCOME_LOGO).convert("RGB")
        except (OSError, ValueError):
            _welcome_cache["logo"] = None
    return _welcome_cache["logo"]


def _exit_icon(c: Canvas, x: float, y: float, col, s: float = 15) -> None:
    """A door with an arrow leaving it (the mockup's exit mark)."""
    h = s / 2
    c.line([(x - h * .1, y - h * .8), (x - h * .9, y - h * .8), (x - h * .9, y + h * .8), (x - h * .1, y + h * .8)],
           fill=col, width=s / 7, joint="curve")
    c.line([(x - h * .35, y), (x + h * .9, y)], fill=col, width=s / 7)
    c.poly([(x + h * 1.05, y), (x + h * .45, y - h * .5), (x + h * .45, y + h * .5)], fill=col)


def welcome_frame(progress: float = 0.0, landscape: bool = False):
    """Start-up screen: maroon DRIFTS bar, the logo on white, a progress bar and "Starting up...".
    Portrait 240 x 280, or 280 x 240 drawn for a screen mounted sideways ([whisplay] rotate 90 / 270)."""
    from PIL import Image
    w, h = (H, W) if landscape else (W, H)
    c = Canvas((w, h), bg=WELCOME_BG)
    bar_h = 34 if landscape else 38
    grad = Image.new("RGB", (2, 1))
    grad.putpixel((0, 0), MAROON_DEEP)
    grad.putpixel((1, 0), MAROON)
    c.img.paste(grad.resize((w * S, bar_h * S), Image.BILINEAR), (0, 0))
    c.text(14, bar_h / 2, "DRIFTS", 19, 700, (255, 255, 255), "lm")
    icon(c, "wifi", w - 44, bar_h / 2, (255, 255, 255), 16, bg=MAROON)
    _exit_icon(c, w - 18, bar_h / 2, (255, 255, 255), 15)
    logo = welcome_logo()
    bottom = 58 if landscape else 64                 # room for the bar and the words under the logo
    box_w, box_h = w - 40, h - bar_h - bottom - 8
    if logo is not None:
        k = min(box_w / logo.width, box_h / logo.height)
        lw, lh = round(logo.width * k * S), round(logo.height * k * S)
        lx = (w * S - lw) // 2
        ly = round((bar_h + 6) * S + (box_h * S - lh) / 2)
        c.img.paste(logo.resize((lw, lh), Image.LANCZOS), (lx, ly))
    else:
        c.text(w / 2, bar_h + 6 + box_h / 2, "DRIFTS", 30, 700, MAROON, "mm")
    p = max(0.0, min(1.0, progress))
    bx0, bx1, by = w * 0.18, w * 0.82, h - bottom + 16
    c.rrect(bx0, by, bx1, by + 7, 3.5, fill=WELCOME_TRACK)
    if p > 0:
        c.rrect(bx0, by, bx0 + max(7, (bx1 - bx0) * p), by + 7, 3.5, fill=WELCOME_RED)
    c.text(w / 2, by + 26, "Starting up...", 15, 500, WELCOME_MUTED, "mm")
    return c.done()


def view_welcome(c: Canvas, st: UiState, ctx: dict) -> None:
    """Start-up (portrait canvas): the DRIFTS logo screen; the colour bars if the logo is missing."""
    if welcome_logo() is None:
        view_welcome_bars(c, st, ctx)
        return
    c.img.paste(welcome_frame(ctx.get("boot_progress", 0.0)).resize(c.img.size))


def view_welcome_bars(c: Canvas, st: UiState, ctx: dict) -> None:
    """Start-up fallback: the colour-bar test screen, as DRIFTS. Three squares fill in while it starts."""
    c.text(120, 26, "DRIFTS", 26, 700, INK, "mm")
    for x in (16, 224):                                           # red corner marks
        c.rect(x - 5, 21, x + 5, 31, fill=WELCOME_RED)
    bw = W / len(BARS)
    for i, col in enumerate(BARS):
        c.rect(i * bw, 50, (i + 1) * bw + 0.6, 182, fill=col)
    c.text(120, 210, "Starting...", 22, 700, INK, "mm")
    c.text(120, 236, "Driver Fatigue Detection System", 13, 400, INK, "mm")
    step = int(ctx.get("boot_step") or 0)
    for k in range(3):
        x = 120 + (k - 1) * 22
        c.rect(x - 6, 254, x + 6, 266, fill=WELCOME_RED if k <= step else (90, 90, 96))


def _bar(c: Canvas, p: Optional[float], y: float = 232, label: Optional[str] = None) -> None:
    p = max(0.0, min(1.0, p or 0.0))
    c.rrect(18, y, 182, y + 14, 7, fill=(232, 232, 236))
    if p > 0:
        c.rrect(18, y, 18 + max(14, 164 * p), y + 14, 7, fill=ACCENT)
    c.text(224, y + 7, label if label is not None else f"{p * 100:.0f}%", 14, 700, INK, "rm")


def _check(c: Canvas, y: float, col=GREEN, r: float = 34) -> None:
    c.circle(120, y, r, fill=col)
    c.line([(120 - r * 0.42, y + r * 0.02), (120 - r * 0.1, y + r * 0.32), (120 + r * 0.44, y - r * 0.3)],
           fill=DARK_INK, width=r * 0.17, joint=None)


def view_calibration(c: Canvas, st: UiState, ctx: dict) -> None:
    """A calibration the driver started in the phone app."""
    mode = st.calibrating
    if ctx.get("calib_done"):
        _check(c, 108)
        c.text(120, 168, "Calibration complete", 18, 700, INK, "mm")
        c.text(120, 192, {"profile": "Your profile is saved", "test": "Results are on the phone"}
               .get(ctx["calib_done"], "Road pose saved"), 13, 400, MUTED, "mm")
        return
    if mode in ("profile", "test"):
        title(c, "Create Profile" if mode == "profile" else "Accuracy Test")
        if st.calib_step and st.calib_total:
            c.text(120, 70, f"Step {st.calib_step} of {st.calib_total}", 13, 500, MUTED, "mm")
        lines = wrap(c, st.calib_prompt or "Follow the phone", 204, 22, 700)[:3]
        y0 = 136 - (len(lines) - 1) * 14
        for i, ln in enumerate(lines):
            c.text(120, y0 + i * 28, ln, 22, 700, INK, "mm")
        if st.face_found is False:
            c.text(120, 206, "No face: look at the road", 12, 500, YELLOW, "mm")
        else:
            c.text(120, 206, "Hold it" if mode == "profile" else "Keep doing this", 12, 500, MUTED, "mm")
        _bar(c, st.calib_progress)
        return
    # quick: the road pose (also the start-up pass in the gallery)
    title(c, "Calibration")
    icol = (150, 150, 158)
    c.circle(120, 96, 21, fill=icol)
    c.d.pieslice(c._p(78, 120, 162, 196), 180, 360, fill=icol)
    c.rect(70, 152, 170, 160, fill=BG)
    for sx, sy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        cx, cy = 120 + sx * 44, 108 + sy * 40
        c.line([(cx, cy - sy * 12), (cx, cy), (cx - sx * 12, cy)], fill=INK, width=2.4, joint=None)
    c.text(120, 172, "Look at the road", 13, 500, INK, "mm")
    c.text(120, 189, "and hold still.", 13, 500, INK, "mm")
    if st.face_found is False:
        status, col = "No face: look at the road", YELLOW
    else:
        status, col = "Face detected: hold position", MUTED
    c.text(120, 210, status, 11, 500, col, "mm")
    _bar(c, st.calib_progress)


def _score_rows(st: UiState) -> list:
    band = st.band
    if band == UNAVAILABLE:
        if st.vision and st.camera_ok is False:
            first = ("eye", "Waiting for the camera")
        else:
            first = ("eye", "Look at the road")
        return [first, ("person", "Calibrate in the DRIFTS app")]
    if band == HIGH:
        return [("vibe", "Intervention active" if st.outputs_on else "Intervention pending"),
                ("speaker", "Audio + vibration")]
    if st.partial:
        first = ("gauge", f"Driving score: {_fmt(st.driving)}")
        return [first, ("eye", "No face data: driving only")]
    if band == CAUTION:
        if st.vision and st.face_found:
            return [("eye", f"Blinks: {_fmt(st.blink_rate)}/min"), ("person", f"Yaw: {_fmt(st.yaw, '{:+.0f}')}°")]
        return [("gauge", f"Driving score: {_fmt(st.driving)}"), ("car", f"Speed: {_fmt(st.speed, unit=' km/h')}")]
    if st.vision and st.face_found:
        return [("eye", f"Eyes: {(st.eyes or '--').capitalize()}"), ("person", f"Pose: {st.pose_label or '--'}")]
    return [("gauge", f"Driving score: {_fmt(st.driving)}"), ("car", "OBD: linked" if st.obd_ok else "OBD: not linked")]


def view_score(c: Canvas, st: UiState, ctx: dict) -> None:
    band = st.band
    col = band_color(band)
    if st.partial and band != UNAVAILABLE:
        col = mix(BG, col, 0.6)                       # dimmer: driving data only
    gauge(c, 120, 106, 70, 14, st.score, col)
    c.text(120, 98, _fmt(st.score), 52, 700, INK if band != UNAVAILABLE else MUTED, "mm")
    c.text(120, 135, "/ 100", 17, 500, INK if band != UNAVAILABLE else MUTED, "mm")
    b = BANDS[band]
    ink = INK if band in (HIGH, UNAVAILABLE) else DARK_INK
    fill = col if band != UNAVAILABLE else SURFACE
    pw = min(216, c.width(b["title"], 15, 700) + 46)          # the pill fits its words, as in the mockup
    pill(c, 120 - pw / 2, 184, 120 + pw / 2, 212, b["title"], fill, ink if band != UNAVAILABLE else MUTED,
         b["icon"], 15, 700, r=8)
    if ctx.get("banner"):
        return
    for i, (ico, text) in enumerate(_score_rows(st)):
        y = 231 + i * 25
        icon(c, ico, 46, y, INK, 17)
        c.text(64, y, text, 14, 500, INK, "lm")


def _fit_size(c: Canvas, text: str, max_w: float, size: int, weight: int, smallest: int = 10) -> int:
    """The largest font size from `size` down to `smallest` at which text fits max_w."""
    while size > smallest and c.width(text, size, weight) > max_w:
        size -= 1
    return size


LAND_BAR = 30                     # the landscape top bar's height


def view_score_land(c: Canvas, st: UiState, ctx: dict) -> None:
    """The score screen for a 280 x 240 landscape mount, laid out like the portrait one:
    the ring centred, the status pill under it, then the two detail lines."""
    band = st.band
    col = band_color(band)
    if st.partial and band != UNAVAILABLE:
        col = mix(BG, col, 0.6)                       # dimmer: driving data only
    cx, cy, r = H / 2, 96, 52
    gauge(c, cx, cy, r, 12, st.score, col)
    num = INK if band != UNAVAILABLE else MUTED
    c.text(cx, cy - 7, _fmt(st.score), 40, 700, num, "mm")
    c.text(cx, cy + 21, "/ 100", 13, 500, num, "mm")
    b = BANDS[band]
    ink = INK if band in (HIGH, UNAVAILABLE) else DARK_INK
    fill = col if band != UNAVAILABLE else SURFACE
    pw = min(H - 40, c.width(b["title"], 14, 700) + 44)        # the pill fits its words
    pill(c, cx - pw / 2, 158, cx + pw / 2, 182, b["title"], fill, ink if band != UNAVAILABLE else MUTED,
         b["icon"], 14, 700, r=8)
    if ctx.get("banner"):
        return
    for i, (ico, text) in enumerate(_score_rows(st)):
        y = 203 + i * 22
        size = _fit_size(c, text, H - 60, 13, 500)
        tw = c.width(text, size, 500)
        x = cx - (tw + 22) / 2                                   # icon + words, centred as a pair
        icon(c, ico, x + 8, y, INK, 15)
        c.text(x + 22, y, text, size, 500, INK, "lm")


def view_face_land(c: Canvas, st: UiState, ctx: dict) -> None:
    """The face check on a 280 x 240 landscape mount: the camera across the full width."""
    from PIL import Image
    face = ctx.get("face") or {}
    frame = face.get("img")
    cam_h = 168
    if frame is not None:
        h, w = frame.shape[:2]
        ch = min(h, int(w * cam_h / H))
        cw = int(ch * H / cam_h)
        x0, y0 = (w - cw) // 2, (h - ch) // 2
        crop = frame[y0:y0 + ch, x0:x0 + cw, ::-1]                # centre crop, BGR -> RGB
        c.img.paste(Image.fromarray(crop.copy()).resize((H * S, cam_h * S)).transpose(Image.FLIP_LEFT_RIGHT), (0, 0))
    else:
        c.rect(0, 0, H, cam_h, fill=SURFACE)
        icon(c, "camera", H / 2, cam_h / 2, MUTED, 34)
    ok = bool(face.get("ok")) or face.get("calibrating")
    col = GREEN if ok else YELLOW
    c.d.ellipse(c._p(H / 2 - 40, cam_h / 2 - 56, H / 2 + 40, cam_h / 2 + 56), outline=col, width=3 * S)
    if face.get("calibrating"):
        c.text(H / 2, 188, "Look at the road", 16, 700, INK, "mm")
        p = max(0.0, min(1.0, face.get("progress") or 0.0))
        c.rrect(40, 210, H - 40, 222, 6, fill=TRACK)
        if p > 0:
            c.rrect(40, 210, 40 + max(12, (H - 80) * p), 222, 6, fill=ACCENT)
        return
    hint = face.get("hint") or "Look at the road"
    tw = c.width(hint, 16, 700)
    x = H / 2 - (tw + 24) / 2
    icon(c, "check" if ok else "warning", x + 9, 190, col, 18)
    c.text(x + 24, 190, hint, 16, 700, INK, "lm")
    c.text(H / 2, 220, "Keep your face in the oval", 12, 400, MUTED, "mm")


def _land_from_portrait(c: Canvas, portrait, has_header: bool) -> None:
    """Fit a portrait screen's body under the landscape bar (or the whole screen when it has
    no bar), centred on the background: the bar itself is drawn full width by the caller."""
    from PIL import Image
    top = 30 if has_header else 0
    body = portrait.crop((0, top * S, W * S, H * S)) if portrait.size == (W * S, H * S) else portrait
    area_h = (W - (LAND_BAR if has_header else 0)) * S
    area_w = H * S
    k = min(area_w / body.width, area_h / body.height)
    bw, bh = round(body.width * k), round(body.height * k)
    c.img.paste(body.resize((bw, bh), Image.LANCZOS),
                ((area_w - bw) // 2, (LAND_BAR * S if has_header else 0) + (area_h - bh) // 2))


def view_awake(c: Canvas, st: UiState, ctx: dict, now: float = 0.0) -> None:
    """The Level 3 check-in: the driver answers by voice ("I am awake")."""
    aw = ctx.get("awake") or {}
    if aw.get("confirmed"):
        _check(c, 100)
        c.text(120, 160, "Thank you", 20, 700, INK, "mm")
        c.text(120, 186, "Please take a break soon.", 13, 400, MUTED, "mm")
        return
    pulse = 0.5 + 0.5 * math.sin(now * 4.0)
    c.circle(120, 92, 40 + 6 * pulse, fill=mix(BG, RED, 0.18 + 0.1 * pulse))
    c.circle(120, 92, 32, fill=RED)
    icon(c, "mic", 120, 92, INK, 30, bg=RED)
    c.text(120, 154, "Awake Check", 17, 600, INK, "mm")
    c.text(120, 184, "Say", 15, 500, INK, "mm")
    c.text(120, 210, "“I am awake”", 24, 700, INK, "mm")
    left = aw.get("left")
    if left is not None and aw.get("window"):
        frac = max(0.0, min(1.0, left / aw["window"]))
        c.rrect(30, 236, 210, 242, 3, fill=TRACK)
        if frac > 0:
            c.rrect(30, 236, 30 + max(6, 180 * frac), 242, 3, fill=RED)
    footer(c, "Listening..." if aw.get("listening") else "Or press the side button", y=260)


def view_face(c: Canvas, st: UiState, ctx: dict) -> None:
    """The camera, mirrored, with an oval to put the face in; then the calibration."""
    from PIL import Image
    face = ctx.get("face") or {}
    frame = face.get("img")
    if frame is not None:
        h, w = frame.shape[:2]
        ch = min(h, int(w * 200 / 240))
        cw = int(ch * 240 / 200)
        x0, y0 = (w - cw) // 2, (h - ch) // 2
        crop = frame[y0:y0 + ch, x0:x0 + cw, ::-1]                # centre crop, BGR -> RGB
        c.img.paste(Image.fromarray(crop.copy()).resize((W * S, 200 * S)).transpose(Image.FLIP_LEFT_RIGHT), (0, 0))
    else:
        c.rect(0, 0, 240, 200, fill=SURFACE)
        icon(c, "camera", 120, 92, MUTED, 34)
    ok = bool(face.get("ok")) or face.get("calibrating")
    col = GREEN if ok else YELLOW
    c.d.ellipse(c._p(120 - 46, 100 - 62, 120 + 46, 100 + 62), outline=col, width=3 * S)
    c.rect(0, 200, 240, 280, fill=BG)
    if face.get("calibrating"):
        c.text(120, 222, "Look at the road", 16, 700, INK, "mm")
        p = max(0.0, min(1.0, face.get("progress") or 0.0))
        c.rrect(30, 246, 210, 258, 6, fill=TRACK)
        if p > 0:
            c.rrect(30, 246, 30 + max(12, 180 * p), 258, 6, fill=ACCENT)
        return
    icon(c, "check" if ok else "warning", 46, 226, col, 18)
    c.text(64, 226, face.get("hint") or "Look at the road", 16, 700, INK, "lm")
    c.text(120, 256, "Keep your face in the oval", 12, 400, MUTED, "mm")


def _menu_card(c: Canvas, x0: float, y0: float, x1: float, y1: float, ico: str, title: str,
               say: str, btn: str) -> None:
    cx = (x0 + x1) / 2
    c.rrect(x0, y0, x1, y1, 10, fill=SURFACE)
    icon(c, ico, cx, y0 + 20, ACCENT, 22, bg=SURFACE)
    c.text(cx, y0 + 46, title, _fit_size(c, title, x1 - x0 - 12, 16, 700), 700, INK, "mm")
    c.text(cx, y0 + 66, say, _fit_size(c, say, x1 - x0 - 10, 11, 600), 600, ACCENT, "mm")
    c.text(cx, y0 + 82, btn, _fit_size(c, btn, x1 - x0 - 10, 11, 400), 400, MUTED, "mm")


def view_menu(c: Canvas, st: UiState, ctx: dict) -> None:
    """The start menu, at either width (240 portrait, 280 landscape): two choices, said aloud,
    pressed on the button or tapped in the phone app."""
    m = ctx.get("menu") or {}
    w = c.size[0]
    land = w > W
    c.text(w / 2, 50 if land else 54, "Ready to drive?", 19, 700, INK, "mm")
    top, bot = (66, 160) if land else (72, 168)
    gap, pad = 10, 12
    mid = w / 2
    _menu_card(c, pad, top, mid - gap / 2, bot, "car", "Driving", "Say \u201cStart driving\u201d", "or press the button")
    _menu_card(c, mid + gap / 2, top, w - pad, bot, "target", "Calibration", "Say \u201cStart calibration\u201d",
               "or hold the button")
    if ctx.get("banner"):
        return
    y = bot + (20 if land else 24)
    line = "Listening\u2026 or use the DRIFTS app" if m.get("listening") else "or choose on the DRIFTS app"
    size = _fit_size(c, line, w - 50, 12, 500)
    tw = c.width(line, size, 500)
    x = w / 2 - (tw + 20) / 2
    icon(c, "mic" if m.get("listening") else "phone", x + 7, y, ACCENT if m.get("listening") else MUTED, 14)
    c.text(x + 20, y, line, size, 500, INK if m.get("listening") else MUTED, "lm")
    if m.get("auto_left") is not None:
        t = f"No answer: driving starts in {m['auto_left']} s"
        c.text(w / 2, y + 24, t, _fit_size(c, t, w - 30, 12, 600), 600, MUTED, "mm")


def view_start(c: Canvas, st: UiState, ctx: dict) -> None:
    """Parked: no alerts until the driver taps Start Driving in the phone app."""
    if ctx.get("menu"):
        return view_menu(c, st, ctx)
    c.circle(120, 104, 44, fill=SURFACE)
    c.rrect(104, 76, 136, 132, 6, outline=ACCENT, width=3)          # a smartphone
    c.rrect(110, 84, 130, 118, 2, fill=ACCENT)
    c.circle(120, 125, 2.4, fill=ACCENT)
    c.text(120, 172, "Hit Start Driving", 20, 700, INK, "mm")
    c.text(120, 198, "on the DRIFTS app", 15, 500, INK, "mm")
    c.text(120, 230, "Alerts start when you drive", 12, 400, MUTED, "mm")


def view_shutdown(c: Canvas, st: UiState, ctx: dict) -> None:
    """Holding the button 5 s: the Pi powers off safely."""
    cx, cy, r = 120, 100, 30
    c.arc(cx, cy, r, -60, 240, ACCENT, 6)                     # the power symbol
    c.line([(cx, cy - r - 6), (cx, cy - 4)], fill=ACCENT, width=6, joint=None)
    c.text(120, 160, "Shutting down", 22, 700, INK, "mm")
    c.text(120, 190, "Unplug when the screen", 13, 400, MUTED, "mm")
    c.text(120, 208, "goes dark (about 10 s)", 13, 400, MUTED, "mm")


DRAW = {"welcome": view_welcome, "calibration": view_calibration, "score": view_score,
        "shutdown": view_shutdown, "face": view_face, "start": view_start}


def render(st: UiState, now: float, page=0, booted: bool = True, banner: Optional[str] = None,
           ctx: Optional[dict] = None):
    """The 240 x 280 frame (a PIL image). page: a view name (VIEWS); a number means "score"."""
    ctx = dict(ctx or {})
    ctx["banner"] = banner
    view = page if isinstance(page, str) else "score"
    if not booted:
        view = "welcome"
    if view == "welcome" and ctx.get("landscape") and welcome_logo() is not None and not banner:
        return welcome_frame(ctx.get("boot_progress", 0.0), landscape=True)   # drawn sideways-native
    if ctx.get("landscape") and view != "welcome":
        return _render_land(st, now, view, banner, ctx)
    c = Canvas()
    if view not in ("welcome", "face"):   # full-screen: no header bar
        header(c, st)
    if view == "awake":
        view_awake(c, st, ctx, now)
    else:
        DRAW[view](c, st, ctx)
    if banner:
        c.rrect(14, 236, 226, 270, 12, fill=MAROON)
        c.text(120, 253, banner, 14, 600, ON_BAR, "mm")
    return c.done()


def _render_land(st: UiState, now: float, view: str, banner: Optional[str], ctx: dict):
    """The 280 x 240 landscape frame ([whisplay] rotate 90 / 270): the bar always full width."""
    has_header = view != "face"
    c = Canvas((H, W))
    if view == "score":
        view_score_land(c, st, ctx)
    elif view == "start" and ctx.get("menu"):
        view_menu(c, st, ctx)
    elif view == "face":
        view_face_land(c, st, ctx)
    else:
        p = Canvas()                                   # the portrait screen, drawn as usual
        if view == "awake":
            view_awake(p, st, ctx, now)
        else:
            DRAW[view](p, st, ctx)
        _land_from_portrait(c, p.img, has_header)
    if has_header:
        header(c, st)
    if banner:
        c.rrect(14, 200, H - 14, 232, 12, fill=MAROON)
        c.text(H / 2, 216, banner, 14, 600, ON_BAR, "mm")
    return c.done()


def rgb565(img) -> bytes:
    """Big-endian RGB565 bytes for WhisplayBoard.draw_image."""
    try:
        import numpy as np
        a = np.asarray(img.convert("RGB"), dtype=np.uint16)
        v = ((a[..., 0] & 0xF8) << 8) | ((a[..., 1] & 0xFC) << 3) | (a[..., 2] >> 3)
        return v.astype(">u2").tobytes()
    except ImportError:
        out = bytearray()
        for r, g, b in img.convert("RGB").getdata():
            v = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
            out += bytes(((v >> 8) & 0xFF, v & 0xFF))
        return bytes(out)


# ---------------------------------------------------------------- voice
PRIORITY = {"AWAKE": 5, "LEVEL2": 4, "LEVEL1": 3}


class VoiceDirector:
    """What to say, and when (same rules as Docs/voice.md):
    READY at start; LEVEL1 / LEVEL2 on entering a level (LEVEL2 again every
    repeat_s while it lasts, unless acknowledged); RECOVERED back to OK;
    OBD_LOST when the OBD-II link that was up drops for lost_s."""

    def __init__(self, repeat_s: float = 60.0, lost_s: float = 5.0, ready_after_s: float = 3.0,
                 ready_name: Optional[str] = "READY"):
        self.repeat_s, self.lost_s, self.ready_after_s = repeat_s, lost_s, ready_after_s
        self.ready_name = ready_name            # None: the start-up line is played elsewhere (the welcome screen)
        self.t0: Optional[float] = None
        self.ready = False
        self.tier = 0
        self.last_l2 = 0.0
        self.ack_until = 0.0
        self.pending: Optional[str] = None
        self._links = {"OBD_LOST": [False, None, False]}  # seen, down_since, said

    def queue(self, name: str) -> None:
        if PRIORITY.get(name, 2) >= PRIORITY.get(self.pending, 0 if self.pending is None else 2):
            self.pending = name

    def acknowledge(self, now: float) -> None:
        """Button press during an alert: no LEVEL2 repeats for repeat_s."""
        self.ack_until = now + self.repeat_s

    def _link(self, key: str, ok: bool, now: float) -> None:
        w = self._links[key]
        if ok:
            w[0], w[1], w[2] = True, None, False
            return
        if not w[0] or w[2]:
            return
        if w[1] is None:
            w[1] = now
        elif now - w[1] >= self.lost_s:
            w[2] = True
            self.queue(key)

    def update(self, st: UiState, now: float, playing: bool) -> Optional[str]:
        if self.t0 is None:
            self.t0 = now
        if not self.ready and now - self.t0 >= self.ready_after_s:
            self.ready = True
            if self.ready_name:
                self.queue(self.ready_name)
        tier = st.tier if st.score is not None else self.tier
        if tier != self.tier:
            if tier == 2:
                self.queue("LEVEL2")
                self.last_l2 = now
            elif tier == 1 and self.tier == 0:
                self.queue("LEVEL1")
            elif tier == 0:
                if self.pending in ("LEVEL1", "LEVEL2"):
                    self.pending = None
                self.queue("RECOVERED")
                self.ack_until = 0.0
            self.tier = tier
        elif tier == 2 and now - self.last_l2 >= self.repeat_s and now >= self.ack_until:
            self.queue("LEVEL2")
            self.last_l2 = now
        if st.esp_linked:
            self._link("OBD_LOST", st.obd_ok, now)
        if playing or self.pending is None:
            return None
        name, self.pending = self.pending, None
        return name


FALLBACK_DEVICE = "default"   # PiSugar's /etc/asound.conf: the HAT, resampled to 48 kHz stereo, shared (dmix)


class Speaker:
    """Plays Voice/clips/NN_NAME.wav with aplay on the HAT's sound card.

    The device is "default": PiSugar's installer points it at the HAT and
    converts to 48 kHz stereo. Opening the card directly (plughw:) fails on the
    ES8389 codec, which only runs 48 kHz-family rates and our clips are 22.05 kHz.
    If the configured device fails, it switches to "default" and says so."""

    def __init__(self, device: str = FALLBACK_DEVICE, clips: Path = CLIPS, sim: bool = False):
        self.device, self.sim = device, sim
        names = {p["name"]: p["id"] for p in json.loads(PHRASES.read_text())["phrases"]}
        self.files = {n: clips / f"{i:02d}_{n}.wav" for n, i in names.items()}
        self.ok = sim or bool(shutil.which("aplay"))
        self.last: Optional[str] = None
        self.played: list = []
        self._proc = None
        self._proc_clip: Optional[Path] = None
        self._until = 0.0

    def playing(self, now: float) -> bool:
        if self._proc is not None:
            rc = self._proc.poll()
            if rc is None:
                return True
            if rc != 0 and self.device != FALLBACK_DEVICE and self._proc_clip is not None:
                log.warning("[VOICE] aplay -D %s failed: switching to %s", self.device, FALLBACK_DEVICE)
                self.device = FALLBACK_DEVICE
                self._spawn(self._proc_clip)               # say it again on the working device
                return True
            self._proc = None
        return now < self._until

    def play_files(self, items: list, now: float) -> None:
        """Several clips one after another, e.g. ["HI", Path(".../kendra_name.wav")].
        A str is a phrase name from Voice/phrases.json, a Path a WAV file."""
        files = [self.files.get(i) if isinstance(i, str) else Path(i) for i in items]
        files = [f for f in files if f is not None and f.exists()]
        self.last = items[0] if items and isinstance(items[0], str) else None
        self.played.append((now, "+".join(i if isinstance(i, str) else Path(i).name for i in items)))
        length = 0.0
        for f in files:
            try:
                with wave.open(str(f), "rb") as w:
                    length += w.getnframes() / w.getframerate()
            except (OSError, wave.Error):
                length += 1.0
        self._until = now + length + 0.3
        if self.sim or not self.ok or not files:
            log.info("[VOICE] %s", self.played[-1][1])
            return
        cmd = " && ".join(f"aplay -q -D {shlex.quote(self.device)} {shlex.quote(str(f))}" for f in files)
        try:
            self._proc = subprocess.Popen(["sh", "-c", cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._proc_clip = None
        except OSError as exc:
            log.warning("aplay failed: %s", exc)

    def _spawn(self, f: Path) -> None:
        try:
            self._proc = subprocess.Popen(["aplay", "-q", "-D", self.device, str(f)],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._proc_clip = f
        except OSError as exc:
            log.warning("aplay failed: %s", exc)

    def play(self, name: str, now: float) -> None:
        f = self.files.get(name)
        self.last = name
        self.played.append((now, name))
        try:
            with wave.open(str(f), "rb") as w:
                length = w.getnframes() / w.getframerate()
        except (OSError, wave.Error, TypeError):
            length = 2.0
        self._until = now + length + 0.2
        if self.sim or not self.ok or f is None or not f.exists():
            log.info("[VOICE] %s%s", name, "" if self.sim else " (not played: aplay or clip missing)")
            return
        self._spawn(f)


# ---------------------------------------------------------------- button
class ButtonDecoder:
    """Press / release times -> "short", "long", "double" or "hold".

    long:   fires once the button has been held long_s (while still held, so
            the driver feels it trigger); the release then does nothing.
            With hold_s set, long fires on release instead (held long_s to
            hold_s), so holding on towards a hold doesn't fire it first.
    hold:   held hold_s (e.g. 5 s for shutdown), fires while still held.
    double: a second press within double_s of a short press. With
            double_s = 0 there is no double press and a short press fires on
            release at once; otherwise it waits double_s first.
    Callbacks come from the driver's thread, so this is locked.
    """

    def __init__(self, long_s: float = 1.5, double_s: float = 0.0, hold_s: Optional[float] = None):
        import threading
        self.long_s, self.double_s, self.hold_s = long_s, double_s, hold_s
        self._down: Optional[float] = None
        self._long_fired = False
        self._hold_fired = False
        self._short_at: Optional[float] = None       # a short press waiting for a possible second one
        self._out: list = []
        self._lock = threading.Lock()

    def _flush_short(self) -> None:
        if self._short_at is not None:
            self._short_at = None
            self._out.append("short")

    def press(self, now: float) -> None:
        with self._lock:
            if self._short_at is not None and now - self._short_at > self.double_s:
                self._flush_short()                  # too late to be a double press
            self._down, self._long_fired, self._hold_fired = now, False, False

    def release(self, now: float) -> Optional[str]:
        """Returns the event this release completes (also queued for poll)."""
        with self._lock:
            if self._down is None:
                return None
            held, self._down = now - self._down, None
            if self._long_fired or self._hold_fired:
                return None
            if self.hold_s and held >= self.hold_s:      # poll() missed it: still a hold
                self._flush_short()
                ev = "hold"
            elif held >= self.long_s:
                self._flush_short()
                ev = "long"
            elif self._short_at is not None:         # second press inside the window
                self._short_at, ev = None, "double"
            elif self.double_s <= 0:
                ev = "short"
            else:
                self._short_at = now                 # wait: a second press makes it a double
                return None
            self._out.append(ev)
            return ev

    def poll(self, now: float) -> list:
        """Events ready now (a held long press, a short press whose double window ran out)."""
        with self._lock:
            held = None if self._down is None else now - self._down
            if held is not None and self.hold_s and not self._hold_fired and held >= self.hold_s:
                self._flush_short()
                self._hold_fired = True
                self._out.append("hold")
            if held is not None and not self.hold_s and not self._long_fired and held >= self.long_s:
                self._flush_short()
                self._long_fired = True
                self._out.append("long")
            if self._short_at is not None and self._down is None and now - self._short_at > self.double_s:
                self._flush_short()
            out, self._out = self._out, []
            return out

    def held_for(self, now: float) -> float:
        """How long the button has been held down now (0 when it's up)."""
        with self._lock:
            return 0.0 if self._down is None or self._hold_fired else now - self._down


ACTIONS = ("brightness", "brightness_up", "brightness_down", "theme", "repeat_voice", "calibrate", "awake_check",
           "shutdown", "none")
SHUTDOWN_S = 3.0          # "Shutting down" on screen (and the voice) before the Pi powers off
MOVING_KMH = 5.0          # no shutdown above this speed (the alert would stop with it)


def power_off() -> Optional[str]:
    """sudo -n systemctl poweroff. None when it started, else why it couldn't."""
    cmd = ["sudo", "-n", shutil.which("systemctl") or "systemctl", "poweroff"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return None if r.returncode == 0 else (r.stderr.strip() or f"exit {r.returncode}")
# Older config.toml files: the page and assistant actions are gone with those screens.
RETIRED = ("next_page", "prev_page", "ai")


def check_action(name: str) -> str:
    if name in ACTIONS:
        return name
    if name in RETIRED or name.startswith("page:"):
        log.warning("[whisplay] button action %r is retired (the LCD has no pages now): using none", name)
        return "none"
    raise ValueError(f"[whisplay] button action {name!r}: use one of {', '.join(ACTIONS)}")


# ---------------------------------------------------------------- hardware
class SimBoard:
    """No HAT: keeps the last frame and LED colour (and can save PNGs)."""

    def __init__(self, out_dir: Optional[Path] = None):
        self.out_dir, self.frame, self.rgb, self.backlight = out_dir, None, (0, 0, 0), 0
        self._press = self._release = self._joy = None
        self.closed = False

    def show(self, img) -> None:
        self.frame = img

    def set_rgb(self, r, g, b) -> None:
        self.rgb = (r, g, b)

    def set_backlight(self, pct: int) -> None:
        self.backlight = pct

    def on_button(self, press: Callable, release: Callable) -> None:
        self._press, self._release = press, release

    def on_joystick(self, press: Callable) -> None:
        self._joy = press

    def close(self) -> None:
        self.closed = True


def hat_conflicts() -> list:
    """Other programs that take the HAT's screen and button for themselves."""
    found = []
    if Path("/tmp/whisplay-daemon.sock").exists():
        found.append("whisplay-daemon (PiSugar's app launcher)")
    if shutil.which("systemctl"):
        for svc, what in (("whisplay-daemon.service", "whisplay-daemon (PiSugar's app launcher)"),
                          ("chatbot.service", "whisplay-ai-chatbot")):
            try:
                r = subprocess.run(["systemctl", "is-active", "--quiet", svc], timeout=3,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                continue
            if r.returncode == 0 and what not in found:
                found.append(what)
    return found


def orient(img, rotate: int):
    """The 240 x 280 frame turned for the mount. rotate: degrees clockwise (0, 90, 180, 270).

    The panel is 240 x 280 portrait. At 90 / 270 it is read sideways (280 wide x
    240 tall), so the frame is scaled to fit that (about 14 % smaller), centred
    on the background colour, then turned onto the panel."""
    from PIL import Image
    rotate %= 360
    if rotate == 0:
        return img
    if img.size == (H, W) and rotate in (90, 270):          # already drawn landscape (the welcome screen)
        return img.rotate(-rotate, expand=True)
    if rotate == 180:
        return img.rotate(180)
    rgb = img.convert("RGB")
    edge = sorted((rgb.getpixel((0, y)) for y in range(H)), key=sum)[H // 2]   # the screen's edge colour
    land = Image.new("RGB", (H, W), edge)                    # what the driver sees: 280 x 240
    small = img.resize((round(W * W / H), W), Image.LANCZOS)  # 206 x 240
    land.paste(small, ((H - small.width) // 2, 0))
    return land.rotate(-rotate, expand=True)                 # PIL turns anticlockwise: -rotate is clockwise


def dim_image(img, pct: int):
    """The picture darkened to look like a backlight at pct %. The screen's gamma (about 2.2)
    makes a value scale of (pct/100)^(1/2.2) look like pct % of the light."""
    pct = max(1, min(100, int(pct)))
    if pct >= 100:
        return img
    f = (pct / 100) ** (1 / 2.2)
    lut = [round(i * f) for i in range(256)]
    return img.convert("RGB").point(lut * 3)


class SteadyBacklight:
    """The LCD backlight (GPIO 22, LOW = on) dimmed by lgpio's PWM.

    PiSugar's driver dims it with SoftPWM: a Python thread toggling the pin 1000 times a second
    with time.sleep. With the camera and face model in the same program the thread can't keep
    time and the screen flickers. lgpio times the PWM in C, outside Python, so it stays steady.
    100 % is a plain LOW (no PWM at all)."""

    PIN, HZ = 22, 2000

    def __init__(self, lg, chip: int = 0):
        self.lg, self.h = lg, lg.gpiochip_open(chip)
        self.pwm = False                                   # is lgpio's PWM running on the pin?
        lg.gpio_claim_output(self.h, self.PIN, 0)          # on, as the driver left it

    def _stop_pwm(self) -> None:
        # Only stop a PWM that is running: lgpio rejects tx_pwm(0, 0) on an idle pin with
        # "bad PWM micros", which used to stop the screen starting at 100 % (or 0 %).
        if self.pwm:
            self.pwm = False
            try:
                self.lg.tx_pwm(self.h, self.PIN, 0, 0)
            except Exception:
                pass                                       # already stopped: the write below sets the level

    def set(self, pct: int) -> None:
        pct = max(0, min(100, int(pct)))
        if pct in (0, 100):
            self._stop_pwm()
            self.lg.gpio_write(self.h, self.PIN, 0 if pct else 1)
        else:
            self.lg.tx_pwm(self.h, self.PIN, self.HZ, 100 - pct)   # duty = the time it's off (HIGH)
            self.pwm = True

    def close(self) -> None:
        try:
            self._stop_pwm()
            self.lg.gpio_write(self.h, self.PIN, 1)        # off
        finally:
            self.lg.gpiochip_close(self.h)


def take_backlight(board, lg=None) -> Optional[SteadyBacklight]:
    """Stop the driver's SoftPWM, release its GPIO 22 line and drive it with lgpio instead.
    None if that isn't possible (the driver then switches it plain on / off, which doesn't flicker)."""
    pwm = getattr(board, "backlight_pwm", None)
    if pwm is not None:
        if callable(getattr(pwm, "stop", None)):
            pwm.stop()                                    # ends the SoftPWM thread
        board.backlight_pwm = None
    board.backlight_mode = False                          # the driver won't start another one
    line = getattr(board, "_gpio_lines", {}).get(getattr(board, "LED_PIN", SteadyBacklight.PIN))
    for owner in (line, getattr(line, "request", None), getattr(line, "_request", None)):
        for name in ("release", "close"):
            if owner is not None and callable(getattr(owner, name, None)):
                try:
                    getattr(owner, name)()
                    break
                except Exception:
                    pass
    try:
        if lg is None:
            import lgpio as lg                            # apt: python3-lgpio
        return SteadyBacklight(lg)
    except Exception as e:                                # lgpio missing, or the driver still holds the pin
        print(f"[whisplay] backlight: steady PWM unavailable ({e}); using on / off", flush=True)
        return None


class HatBoard:
    """PiSugar's WhisplayBoard (github.com/PiSugar/Whisplay, runtime/whisplay.py)."""

    def __init__(self, driver_dir: str, rotate: int = 0, joystick: bool = False, dimming: str = "image"):
        if dimming not in ("image", "pwm"):
            raise ValueError(f'[whisplay] dimming = "{dimming}": use "image" or "pwm"')
        self.dimming, self.level, self._last = dimming, 100, None
        if rotate % 90:
            raise ValueError(f"[whisplay] rotate = {rotate}: use 0, 90, 180 or 270 (degrees clockwise)")
        others = hat_conflicts()
        if others:
            raise RuntimeError("the Whisplay HAT is in use by " + " and ".join(others) +
                               ". Stop it first: sudo systemctl disable --now whisplay-daemon chatbot")
        sys.path.insert(0, str(Path(driver_dir).expanduser()))
        from whisplay import WhisplayBoard            # noqa: E402  (PiSugar's driver)
        self.b = WhisplayBoard(enable_joystick=joystick) if joystick else WhisplayBoard()
        self.rotate = rotate % 360
        self.backlight = take_backlight(self.b)          # no flicker (SteadyBacklight)

    def show(self, img) -> None:
        self._last = img
        if self.dimming == "image" and self.level < 100:
            img = dim_image(img, self.level)
        self.b.draw_image(0, 0, W, H, rgb565(orient(img, self.rotate)))

    def set_rgb(self, r, g, b) -> None:
        self.b.set_rgb(r, g, b)

    def set_backlight(self, pct: int) -> None:
        if self.dimming == "image":
            # The backlight only switches on / off (no PWM to flicker); the brightness is in the picture
            old, self.level = self.level, max(0, min(100, int(pct)))
            self._backlight(100 if self.level > 0 else 0)
            if self.level != old and self.level > 0 and self._last is not None:
                self.show(self._last)                    # redraw at the new brightness
            return
        self._backlight(pct)

    def _backlight(self, pct: int) -> None:
        """Set the backlight with lgpio; if that fails, hand it back to the driver (on / off only:
        any level above 0 = full on) rather than lose the screen."""
        if self.backlight is not None:
            try:
                self.backlight.set(pct)
                return
            except Exception as e:
                print(f"[whisplay] backlight: lgpio failed ({e}); using the driver's on / off", flush=True)
                try:
                    self.backlight.close()
                except Exception:
                    pass
                self.backlight = None
        self.b.set_backlight(pct)

    def on_button(self, press: Callable, release: Callable) -> None:
        self.b.on_button_press(press)
        self.b.on_button_release(release)

    def on_joystick(self, press: Callable) -> None:
        if hasattr(self.b, "on_joystick_press"):
            self.b.on_joystick_press(press)

    def close(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._closed = True
        try:
            self.b.fill_screen(0)
            self.b.set_rgb(0, 0, 0)
            self.set_backlight(0)
        finally:
            if self.backlight is not None:
                self.backlight.close()
            try:
                self.b.cleanup()
            except Exception as e:                       # it may touch the backlight line we released
                print(f"[whisplay] driver cleanup: {e}", flush=True)


# ---------------------------------------------------------------- the UI
def wifi_ssid() -> Optional[str]:
    """The Wi-Fi network the Pi is on (None off the Pi or when not connected)."""
    if not shutil.which("iwgetid"):
        return None
    try:
        out = subprocess.run(["iwgetid", "-r"], capture_output=True, text=True, timeout=2).stdout.strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


BRIGHTNESS_STEPS = (10, 30, 50, 70, 100)      # % backlight; 10 is for night driving
STATE_FILE = REPO / "Raspberry" / "logs" / "whisplay_state.json"   # the last brightness, kept over restarts


def _read_state(path: Optional[Path]) -> dict:
    try:
        d = json.loads(Path(path).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_brightness(path: Optional[Path], default: int) -> int:
    try:
        return max(5, min(100, int(_read_state(path)["brightness"])))
    except (KeyError, ValueError, TypeError):
        return default


def load_theme(path: Optional[Path], default: str) -> str:
    t = _read_state(path).get("theme")
    return t if t in THEMES else (default if default in THEMES else "dark")


def save_state(path: Optional[Path], **values) -> None:
    """Merge values (brightness, theme) into the state file kept over restarts."""
    if path is None:
        return
    try:
        d = _read_state(path)
        d.update(values)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(d))
    except OSError as exc:
        log.warning("[UI] could not save the screen settings: %s", exc)


def save_brightness(path: Optional[Path], value: int) -> None:
    save_state(path, brightness=value)


class WhisplayUI:
    """The LCD, LED, speaker and button. The screen picks itself (view()): the
    driver sets things up in the phone app, not here."""

    def __init__(self, cfg: WhisplayConfig, board=None, sim: bool = False, hooks: Optional[dict] = None,
                 state_path: Optional[Path] = None):
        self.cfg = cfg
        self.sim = sim
        self.actions = {"short": check_action(cfg.button_short), "long": check_action(cfg.button_long),
                        "double": check_action(cfg.button_double), "hold": check_action(cfg.button_hold)}
        self.board = board or (SimBoard() if sim else HatBoard(cfg.driver_dir, cfg.rotate, cfg.joystick, cfg.dimming))
        self.speaker = Speaker(cfg.audio_device, sim=sim)
        # The welcome screen says "Welcome to Drifts." itself, so no separate "ready" line
        self.voice = VoiceDirector(repeat_s=cfg.repeat_s, ready_name=None)
        self._welcomed = False
        self.button = ButtonDecoder(cfg.long_s, 0.0 if self.actions["double"] == "none" else cfg.double_s,
                                    None if self.actions["hold"] == "none" else cfg.hold_s)
        self.shutdown_at: Optional[float] = None   # set by the shutdown hold: power off at this time
        self.shutdown_done = False
        # e.g. {"calibrate": pipeline.recalibrate}; later {"listen": <speech recogniser start>}
        self.hooks = dict(hooks or {})
        # The brightness set with the button is remembered (not in simulation, unless a path is given)
        self.state_path = state_path if state_path is not None else (None if sim else STATE_FILE)
        self.brightness = load_brightness(self.state_path, cfg.brightness) if cfg.remember_brightness else cfg.brightness
        # Light / dark screens: the last choice (button or phone app), else [whisplay] theme
        self.theme = apply_theme(load_theme(self.state_path, getattr(cfg, "theme", "dark")))
        self.t0: Optional[float] = None
        self.banner: Optional[str] = None
        self.banner_until = 0.0
        self.presses: list = []                 # (time, event, what it did): for the self-test and logs
        self._joy: list = []
        self._key = None
        self._frame = None
        self._drawn_at = -1e9                   # when the screen was last redrawn (redraw_hz)
        # calibration: what ran last tick, and the "complete" screen
        self._calib: Optional[str] = None
        self._calib_done: Optional[str] = None
        self._calib_done_until = 0.0
        # the awake check (Level 3)
        self._alert_since: Optional[float] = None
        self._next_awake = 0.0                  # earliest time for the next automatic check
        self.awake_until = 0.0                  # asking until
        self.awake_ok_until = 0.0               # "Thank you" until
        # The face check and the calibration (drifts/startup.py): needs the camera pipeline's
        # hooks (frame for the face check, calibrate). Who is driving is set in the phone app.
        # The start menu (Start calibration / Start driving): hooks["session"](on, by) starts the
        # drive, hooks["listener"] hears the spoken choice (drifts/voice_cmd.py)
        self.listener = self.hooks.get("listener") if getattr(cfg, "voice_commands", True) else None
        self.menu_on = False
        self._menu_first = True                 # the boot's menu: spoken prompt + auto start
        self.menu_auto_at: Optional[float] = None
        self._drive_after_calib: Optional[str] = None   # how the driver chose: drive once calibrated
        self.startup = None
        if cfg.face_check and "calibrate" in self.hooks:
            from drifts.startup import StartupFlow
            self.startup = StartupFlow(self.speaker, frame=self.hooks.get("frame"),
                                       calibrate=self.hooks.get("calibrate"), voice=cfg.voice,
                                       face_check=cfg.face_check)
        self.board.set_backlight(self.brightness)
        self.board.on_button(lambda: self.button.press(time.monotonic()),
                             lambda: self.button.release(time.monotonic()))
        if hasattr(self.board, "on_joystick"):
            self.board.on_joystick(lambda d: self._joy.append(d))

    SAY_ONCE_PER_S = {"LEVEL1": 60.0, "LEVEL2": 30.0}

    def say(self, name: str, now: float) -> bool:
        """Play a clip unless the same warning was said moments ago: the phone app (POST /say)
        and this screen's own levels can both ask for LEVEL1. True if it was played."""
        gap = self.SAY_ONCE_PER_S.get(name, 0.0)
        if gap and any(n == name and now - t < gap for t, n in self.speaker.played[-10:]):
            return False
        if not self.cfg.voice or name not in self.speaker.files:
            return False
        self.speaker.play(name, now)
        return True

    def _flash(self, text: str, now: float, s: float = 2.0) -> None:
        self.banner, self.banner_until = text, now + s

    # ------------------------------------------------------------ awake check
    def ask_awake(self, now: float) -> None:
        """Show "Say 'I am awake'" and say it. Called when an alert has lasted
        awake_after_s, or by the dev button (awake_check)."""
        self.awake_until = now + self.cfg.awake_window_s
        self.awake_ok_until = 0.0
        self.voice.queue("AWAKE")
        fn = self.hooks.get("listen")
        if fn is not None:
            fn()                                # a speech recogniser, when there is one
        log.info("[UI] Awake check: asking the driver")

    def confirm_awake(self, now: float, how: str = "voice") -> None:
        """The driver answered (by voice, or the button as a backup)."""
        self.awake_until = 0.0
        self.awake_ok_until = now + 2.5
        self.voice.acknowledge(now)
        log.info("[UI] Awake check: confirmed (%s)", how)

    def awake_active(self, now: float) -> bool:
        return now < self.awake_until

    def _awake_rules(self, st: UiState, now: float) -> None:
        if st.tier < 2:
            self._alert_since, self.awake_until = None, 0.0
            return
        if self._alert_since is None:
            self._alert_since = now
            self._next_awake = now + self.cfg.awake_after_s
        if (self.cfg.awake_after_s > 0 and not self.awake_active(now) and now >= self._next_awake
                and now >= self.awake_ok_until):
            self.ask_awake(now)
            self._next_awake = now + self.cfg.awake_window_s + self.cfg.awake_after_s

    # ------------------------------------------------------------ button
    def do(self, action: str, st: UiState, now: float) -> str:
        """Runs one (developer) button action. Returns what happened (for the log)."""
        if action == "repeat_voice":
            if self.speaker.last:
                self.speaker.play(self.speaker.last, now)
                self._flash("Repeating message", now)
                return f"repeat {self.speaker.last}"
            self._flash("Nothing to repeat", now)
            return "nothing to repeat"
        if action == "calibrate":
            fn = self.hooks.get("calibrate")
            if fn is None:
                self._flash("Calibrate: needs the camera", now)
                return "calibrate: no camera"
            fn()
            return "calibrate"
        if action == "awake_check":
            self.ask_awake(now)
            return "awake check"
        if action == "shutdown":
            return self.start_shutdown(st, now)
        if action in ("brightness", "brightness_up", "brightness_down"):
            return self.set_brightness(self._next_brightness(action), now)
        if action == "theme":
            return self.set_theme("light" if self.theme == "dark" else "dark", now)
        return "none"

    def set_theme(self, name: str, now: Optional[float] = None) -> str:
        """Light or dark screens (the button's long press, or the phone app). Remembered."""
        self.theme = apply_theme(name)
        self._key = None                                    # redraw now
        save_state(self.state_path, theme=self.theme)
        if now is not None:
            self._flash("Light screen" if self.theme == "light" else "Dark screen", now)
        log.info("[UI] Screen theme: %s", self.theme)
        return f"theme {self.theme}"

    def _next_brightness(self, action: str) -> int:
        b, steps = self.brightness, BRIGHTNESS_STEPS
        if action == "brightness_down":
            return max([v for v in steps if v < b] or [steps[0]])
        up = [v for v in steps if v > b]
        if action == "brightness_up":
            return up[0] if up else steps[-1]
        return up[0] if up else steps[0]                 # "brightness": cycles round

    def start_shutdown(self, st: UiState, now: float) -> str:
        """The 5 s hold: power the Pi off safely, unless it would drop an alert."""
        if st.tier >= 2:
            self._flash("Not during an alert", now)
            return "shutdown refused: alert"
        if st.speed is not None and st.speed > MOVING_KMH:
            self._flash("Stop the car first", now)
            return "shutdown refused: moving"
        self.shutdown_at = now + SHUTDOWN_S
        if self.cfg.voice:
            self.speaker.play("SHUTDOWN", now)
        log.info("[UI] Shutdown held: powering off in %.0f s", SHUTDOWN_S)
        return "shutdown"

    def _shutdown_rules(self, now: float) -> None:
        if self.shutdown_at is None or self.shutdown_done or now < self.shutdown_at:
            return
        self.shutdown_done = True
        fn = self.hooks.get("shutdown", power_off)
        why = fn()
        if why:                                    # not allowed (no sudo rule) or failed: back to normal
            log.warning("[UI] Shutdown failed: %s. Allow it with: WHISPLAY=1 bash deploy/install.sh", why)
            self.shutdown_at, self.shutdown_done = None, False
            self._flash("Shutdown not allowed", now, 4.0)

    def set_brightness(self, pct: int, now: float) -> str:
        """Backlight to pct %, shown for 2 s ("Brightness 70%") and remembered."""
        self.brightness = max(5, min(100, int(pct)))
        self.board.set_backlight(self.brightness)
        self._flash(f"Brightness {self.brightness}%", now)
        if self.cfg.remember_brightness:
            save_brightness(self.state_path, self.brightness)
        return f"brightness {self.brightness}"

    def handle(self, event: Optional[str], st: UiState, now: float) -> None:
        if event is None:
            return
        if self.startup is not None and self.startup.active and self.startup.button(event, now):
            self.presses.append((now, event, "startup"))
            return
        if self.menu_on and event in ("short", "long", "double"):
            did = self.menu_choose("drive" if event == "short" else "calibrate", "button", now)
            self.presses.append((now, event, did))
            log.info("[UI] button %s -> %s", event, did)
            return
        if self.awake_active(now) and event in ("short", "double", "long", "hold"):
            self.confirm_awake(now, "button")   # backup for the voice reply
            did = "awake confirmed"
        elif st.tier >= 1 and event in ("short", "double"):
            # Safety: during an alert a press acknowledges ("I'm awake"). It pauses
            # the voice repeat only; the buzzer and motors keep going.
            self.voice.acknowledge(now)
            log.info("[UI] Driver acknowledged the alert")
            self._flash("Acknowledged", now)
            did = "acknowledge"
        else:
            action = self.actions.get(event, "none")
            if st.tier >= 1 and action == "theme":
                action = "repeat_voice"         # during an alert a long press repeats the warning, not the colours
            did = self.do(action, st, now)
        self.presses.append((now, event, did))
        del self.presses[:-50]
        log.info("[UI] button %s -> %s", event, did)

    def _joystick(self, direction: str, st: UiState, now: float) -> None:
        if direction == "center":
            self.handle("short", st, now)
        elif direction in ("up", "down"):        # Joy version: up / down = brighter / dimmer
            self.handle_action("brightness_up" if direction == "up" else "brightness_down", st, now)

    def handle_action(self, action: str, st: UiState, now: float) -> None:
        did = self.do(action, st, now)
        self.presses.append((now, action, did))
        del self.presses[:-50]

    # ------------------------------------------------------------ start menu
    def _menu_wanted(self, st: UiState) -> bool:
        return bool(getattr(self.cfg, "start_menu", True)) and "session" in self.hooks and st.session is False

    def _menu_open(self, now: float) -> None:
        self.menu_on = True
        self.menu_auto_at = None
        if self.startup is not None and self.startup.phase == "off":
            self.startup.stop()                    # the face check runs only if "calibrate" is chosen
        if self._menu_first and self.cfg.voice:
            self.speaker.play("START_MENU", now)
        if self.listener is not None:
            self.listener.start(muted=lambda: self.speaker.playing(time.monotonic()))
        log.info("[UI] Start menu%s", " (spoken prompt, auto start)" if self._menu_first else "")

    def _menu_close(self, unload: bool = False) -> None:
        self.menu_on = False
        self.menu_auto_at = None
        self._menu_first = False
        if self.listener is not None:
            self.listener.unload() if unload else self.listener.stop()

    def menu_choose(self, choice: str, how: str, now: float) -> str:
        """The driver picked from the start menu: "drive", "calibrate" or "repeat".
        how: "voice", "button" or "auto" (no answer in time)."""
        if not self.menu_on:
            return "menu closed"
        log.info("[UI] Start menu: %s (%s)", choice, how)
        if choice == "repeat":
            if self.cfg.voice:
                self.speaker.play("START_MENU", now)
            if self.menu_auto_at is not None:
                self.menu_auto_at = None            # the countdown starts again after the prompt
            self._flash("Repeating the options", now)
            return "menu repeat"
        if choice == "calibrate":
            self._menu_close()
            if self.startup is not None:
                self.startup.begin(now)            # face check, then "Look at the road"
                self._drive_after_calib = how
            else:
                fn = self.hooks.get("calibrate")
                if fn is not None:
                    fn()
                self._start_drive(how, now)
            return "menu calibrate"
        self._start_drive(how, now)
        return "menu drive"

    def _start_drive(self, how: str, now: float) -> None:
        self._drive_after_calib = None
        if self.menu_on or self.listener is not None:
            self._menu_close(unload=True)          # the speech model's memory goes back to the camera
        self._menu_first = False
        fn = self.hooks.get("session")
        if fn is not None:
            fn(True, how)
        if self.cfg.voice:
            self.speaker.play("AUTO_DRIVE" if how == "auto" else "READY", now)
        self._flash("Driving: alerts on", now, 2.5)

    def _menu_rules(self, st: UiState, now: float, booted: bool, starting: bool) -> None:
        if self._drive_after_calib is not None and not starting:
            if st.session is False:                # calibrated: the drive starts now
                self._start_drive(self._drive_after_calib, now)
            else:
                self._drive_after_calib = None     # the phone app started it meanwhile
        want = (booted and self.shutdown_at is None and not starting and self._drive_after_calib is None
                and self._menu_wanted(st))
        if want and not self.menu_on:
            self._menu_open(now)
        elif not want and self.menu_on:
            self._menu_close(unload=st.session is True)
        if not self.menu_on:
            return
        auto_s = float(getattr(self.cfg, "start_menu_auto_s", 0) or 0)
        if self._menu_first and auto_s > 0 and self.menu_auto_at is None and not self.speaker.playing(now):
            self.menu_auto_at = now + auto_s       # counted from the end of the spoken prompt
        cmd = self.listener.poll() if self.listener is not None else None
        if cmd:
            self.menu_choose(cmd, "voice", now)
        elif self.menu_auto_at is not None and now >= self.menu_auto_at:
            self.menu_choose("drive", "auto", now)

    def menu_context(self, now: float) -> Optional[dict]:
        if not self.menu_on:
            return None
        left = None if self.menu_auto_at is None else max(0, math.ceil(self.menu_auto_at - now))
        return {"auto_left": left, "listening": bool(self.listener is not None and self.listener.listening),
                "first": self._menu_first}

    # ------------------------------------------------------------ screen
    def _calib_rules(self, st: UiState, now: float) -> None:
        if self._calib and not st.calibrating:           # just finished (or was cancelled)
            if self._calib != "test" and st.calibrated is not False:
                self.voice.queue("CALIBRATED")
            self._calib_done, self._calib_done_until = self._calib, now + DONE_S
        self._calib = st.calibrating

    def context(self, now: float) -> dict:
        aw = None
        if self.awake_active(now):
            aw = {"left": self.awake_until - now, "window": self.cfg.awake_window_s,
                  "listening": "listen" in self.hooks}
        elif now < self.awake_ok_until:
            aw = {"confirmed": True}
        return {"awake": aw, "calib_done": self._calib_done if now < self._calib_done_until else None,
                "menu": self.menu_context(now)}

    def view(self, st: UiState, booted: bool, now: Optional[float] = None):
        """welcome while starting; the awake check; a calibration from the app; else the score."""
        now = time.monotonic() if now is None else now
        if self.shutdown_at is not None:
            return "shutdown"
        if not booted:
            return "welcome"
        if self.startup is not None and self.startup.active and st.tier < 2:
            return self.startup.view() or "score"
        if self.awake_active(now) or now < self.awake_ok_until:
            return "awake"
        if st.tier >= 1:
            return "score"                          # an alert always shows the score
        if st.calibrating or now < self._calib_done_until:
            return "calibration"
        if st.session is False:
            return "start"                          # parked: "Hit Start Driving on the app"
        return "score"

    def tick(self, st: UiState, now: float):
        """One update: button events, voice, LED, screen. Returns the frame."""
        if self.t0 is None:
            self.t0 = now
        booted = now - self.t0 >= BOOT_S
        if not self._welcomed and self.cfg.voice:
            self._welcomed = True
            self.speaker.play("WELCOME", now)    # with the welcome screen
        for ev in self.button.poll(now):
            self.handle(ev, st, now)
        while self._joy:
            self._joystick(self._joy.pop(0), st, now)
        self._calib_rules(st, now)
        self._shutdown_rules(now)
        if self.actions["hold"] == "shutdown" and self.shutdown_at is None:
            held = self.button.held_for(now)
            if held >= self.cfg.long_s and self.cfg.hold_s:   # counting down to the shutdown
                left = max(1, math.ceil(self.cfg.hold_s - held))
                self.banner = f"Let go: calibrate · off in {left}" if self.menu_on else f"Hold to shut down: {left}"
                self.banner_until = now + 0.3
        if booted and self.startup is not None and self.shutdown_at is None:
            if self.startup.phase == "off":
                if not self._menu_wanted(st):      # with the start menu the driver chooses
                    self.startup.begin(now)
            elif self.startup.active:
                self.startup.tick(st, now)
        starting = self.startup is not None and self.startup.active
        self._menu_rules(st, now, booted, starting)
        if booted and self.shutdown_at is None:
            self._awake_rules(st, now)
        if self.cfg.voice and booted and self.shutdown_at is None and not starting:
            name = self.voice.update(st, now, self.speaker.playing(now))
            if name:
                self.say(name, now)
        self.board.set_rgb(*((60, 0, 0) if self.shutdown_at is not None else led_color(st, now, booted)))
        banner = self.banner if now < self.banner_until else None
        view = self.view(st, booted, now)
        ctx = self.context(now)
        ctx["landscape"] = self.cfg.rotate % 180 == 90     # every screen drawn 280 x 240 for a sideways mount
        if view == "welcome":                      # the three squares fill in over the start-up
            ctx["boot_step"] = min(2, int((now - self.t0) / (BOOT_S / 3)))
            ctx["boot_progress"] = (ctx["boot_step"] + 1) / 3      # fills in three steps: few redraws
        if view == "face":
            ctx.update(self.startup.context())
        anim = int(now * 8) if view == "awake" else 0
        key = (view, banner, anim, repr({k: v for k, v in st.__dict__.items() if k != "t"}),
               repr({k: v for k, v in ctx.items() if k != "face"}))
        if view == "face":                         # a new camera picture: redraw
            f = ctx.get("face") or {}
            key = key + (id(f.get("img")), f.get("hint"), f.get("ok"), round(f.get("progress") or 0, 2))
        if view == "awake":
            key = (view, banner, anim, round(ctx["awake"].get("left", 0) if ctx["awake"] else 0, 1))
        if key != self._key and not self._throttled(key, view, now):   # draw only when something changed
            self._key, self._frame = key, render(st, now, view, True, banner, ctx)
            self._drawn_at = now
            self.board.show(self._frame)
        return self._frame

    # Views that must follow every change: the camera face check, the awake check
    LIVE_VIEWS = ("face", "awake")

    def _throttled(self, key, view: str, now: float) -> bool:
        """True when this redraw should wait: only numbers changed on the same view and banner,
        and the last redraw was less than 1 / redraw_hz ago. Each redraw (render + SPI) costs the
        camera pipeline CPU on a Pi Zero, and the dashboard changed on almost every 0.1 s tick."""
        hz = getattr(self.cfg, "redraw_hz", 0) or 0
        if hz <= 0 or self._key is None or view in self.LIVE_VIEWS:
            return False
        if key[:2] != self._key[:2]:                 # another view or banner: show it now
            return False
        return now - self._drawn_at < 1.0 / hz

    def close(self) -> None:
        """Screen and LED off, driver released (on shutdown)."""
        if self.startup is not None:
            self.startup.stop()
        try:
            if hasattr(self.board, "close"):
                self.board.close()
        except Exception as exc:
            log.warning("[UI] close failed: %s", exc)

    async def run(self, get_state: Callable[[], UiState], period_s: float = 0.1) -> None:
        import asyncio
        log.info("[UI] Whisplay display running (font: %s; button %s)", font_name(), self.actions)
        try:
            while True:
                try:
                    self.tick(get_state(), time.monotonic())
                except Exception as exc:        # the display must never stop the app
                    log.warning("[UI] update failed: %s", exc)
                await asyncio.sleep(period_s)
        finally:
            self.close()

    def run_thread(self, get_state: Callable[[], UiState], stop, period_s: float = 0.1) -> None:
        """The same loop for a threaded program (drifts.live --whisplay)."""
        log.info("[UI] Whisplay display running (font: %s; button %s)", font_name(), self.actions)
        while not stop.is_set():
            try:
                self.tick(get_state(), time.monotonic())
            except Exception as exc:
                log.warning("[UI] update failed: %s", exc)
            stop.wait(period_s)
        self.close()


# ---------------------------------------------------------------- demo and gallery
def demo_state(score: Optional[float], **kw) -> UiState:
    """Example data for the demo and gallery: always labelled DEMO on screen."""
    lvl = "OK" if score is None or score >= 70 else "CAUTION" if score >= 50 else "LOW"
    base = dict(score=score, lvl=lvl, alert=score is not None and score < 50, obd="polling", drv_score=85,
                rpm=2340, spd=65, thr=18, fw="v21")
    vis = dict(vision=True, camera_ok=True, face_found=True, eyes="open", perclos=0.047, blink_rate=16,
               yaw=2, pitch=1, calibrated=True, calib_progress=1.0, demo=True)
    if score is not None and score < 70:
        vis.update(blink_rate=18, yaw=6, perclos=0.12)
    vis.update(kw)
    return state_from_status(base, linked=True, fresh=score is not None, **vis)


def _sample_face():
    """A camera frame for the gallery: a sample driver image if the repo has them, else grey."""
    import numpy as np
    sample = REPO / "Simuletic_DMS_Dataset" / "images" / "driver_no_sleep_f15.jpg"
    try:
        import cv2
        img = cv2.imread(str(sample))
        if img is not None:
            h, w = img.shape[:2]
            return img[int(h * 0.42):int(h * 0.92), :]           # the driver's face and shoulders
    except ImportError:
        pass
    return np.full((480, 640, 3), 60, np.uint8)


def gallery(out_dir: Path) -> Path:
    """Every screen as a PNG, plus one contact sheet (the design review image)."""
    from PIL import Image, ImageDraw
    out_dir.mkdir(parents=True, exist_ok=True)
    calib = dict(calibrated=False, calib_progress=0.68)
    shots = [
        ("01_welcome", demo_state(92), "welcome", {}),
        ("02_score_normal", demo_state(92), "score", {}),
        ("03_score_caution", demo_state(66), "score", {}),
        ("04_score_high", demo_state(34), "score", {}),
        ("05_score_unavailable", state_from_status({}, linked=False, fresh=False), "score", {}),
        ("06_calibration", demo_state(92, calibrating="quick", **calib), "calibration", {}),
        ("07_profile_step", demo_state(92, calibrating="profile", calib_prompt="Close your eyes", calib_step=2,
                                       calib_total=9, calib_progress=0.55), "calibration", {}),
        ("08_calibration_done", demo_state(92), "calibration", {"calib_done": "quick"}),
        ("09_awake_check", demo_state(30), "awake", {"awake": {"left": 7.0, "window": 10.0}}),
        ("10_awake_confirmed", demo_state(30), "awake", {"awake": {"confirmed": True}}),
        ("11_shutting_down", demo_state(92), "shutdown", {}),
        ("12_start_driving", demo_state(92, session=False), "start", {}),
        ("14_face_check", demo_state(92), "face", {"face": {"img": _sample_face(), "ok": False, "hint": "Move left"}}),
        ("15_face_calibrating", demo_state(92), "face",
         {"face": {"img": _sample_face(), "calibrating": True, "progress": 0.55}}),
    ]
    imgs = []
    for name, st, view, extra in shots:
        img = render(st, 0.3, view, True, None, extra)
        img.save(out_dir / f"whisplay_{name}.png")
        imgs.append((name[3:].replace("_", " "), img))
    cols, pad, cap = 4, 16, 22
    rows_n = math.ceil(len(imgs) / cols)
    sheet = Image.new("RGB", (cols * (W + pad) + pad, rows_n * (H + pad + cap) + pad), (246, 238, 240))
    d = ImageDraw.Draw(sheet)
    for i, (label, img) in enumerate(imgs):
        x, y = pad + (i % cols) * (W + pad), pad + (i // cols) * (H + pad + cap)
        sheet.paste(img, (x, y))
        d.text((x + W / 2, y + H + 11), label, fill=(60, 20, 30), anchor="mm", font=_label_font())
    path = out_dir / "whisplay_screens.png"
    sheet.save(path)
    return path


def _label_font():
    from PIL import ImageFont
    f = font(13, 600)
    try:
        return ImageFont.truetype(f.path, 13)
    except (AttributeError, OSError):
        return ImageFont.load_default()


def demo_config(driver_dir: Optional[str] = None) -> WhisplayConfig:
    """config.toml's [whisplay] for the demo tools: the mount's rotation, the sound
    device and the brightness. enabled is forced on (it's a demo)."""
    from drifts.config import load_config
    cfg = load_config().whisplay
    cfg.enabled = True
    if driver_dir:
        cfg.driver_dir = driver_dir
    return cfg


def demo(sim: bool, out_dir: Path, driver_dir: str) -> int:
    """OK -> Level 1 -> Level 2 -> OK on the HAT (or as PNGs with --sim), example data.
    Uses config.toml's [whisplay] (rotate, audio_device, brightness), like the car app."""
    cfg = demo_config(driver_dir)
    ui = WhisplayUI(cfg, sim=sim)
    script = [(0, None), (5, 92), (12, 66), (20, 34), (30, 88), (36, None)]
    t0 = time.monotonic()
    shots = {6: "1_ok", 14: "2_level1", 22: "3_level2", 33: "4_recovered"}
    if sim:
        out_dir.mkdir(parents=True, exist_ok=True)
    while True:
        t = time.monotonic() - t0
        score = next(sc for start, sc in reversed(script) if t >= start)
        if t >= script[-1][0]:
            break
        img = ui.tick(demo_state(score), time.monotonic())
        for at, name in list(shots.items()):
            if t >= at and sim:
                img.save(out_dir / f"whisplay_demo_{name}.png")
                shots.pop(at)
        time.sleep(0.1)
    print("demo done" + (f": screens in {out_dir}" if sim else ""))
    return 0


def browse(sim: bool, driver_dir: str, seconds: Optional[float] = None) -> int:
    """Example OK state (DEMO) on the HAT; every button press is printed."""
    cfg = demo_config(driver_dir)
    ui = WhisplayUI(cfg, sim=sim)
    print(f"Button: short={ui.actions['short']}  long={ui.actions['long']}  double={ui.actions['double']}"
          "  (change them under [whisplay] in config.toml).  Ctrl-C to stop.", flush=True)
    t0 = time.monotonic()
    try:
        while seconds is None or time.monotonic() - t0 < seconds:
            ui.tick(demo_state(92), time.monotonic())
            for at, ev, did in ui.presses:
                print(f"  {at - t0:6.1f} s  {ev:<6} -> {did}", flush=True)
            ui.presses.clear()
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        ui.close()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m drifts.whisplay_ui", description=__doc__.splitlines()[0])
    ap.add_argument("--demo", action="store_true", help="cycle OK -> Level 1 -> Level 2 -> OK (36 s)")
    ap.add_argument("--sim", action="store_true", help="no HAT: save the screens as PNGs")
    ap.add_argument("--gallery", action="store_true", help="write every screen as a PNG and a contact sheet")
    ap.add_argument("--browse", action="store_true",
                    help="hold an example OK state so you can try the button on every screen (Ctrl-C to stop)")
    ap.add_argument("--out", default="whisplay_screens", help="PNG folder for --sim and --gallery")
    ap.add_argument("--driver-dir", default=None, help="PiSugar driver folder (default: [whisplay] driver_dir in config.toml)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    if args.gallery:
        print(f"screens in {gallery(Path(args.out))}  (font: {font_name()})")
        return 0
    if args.browse:
        return browse(args.sim, args.driver_dir)
    if not args.demo:
        ap.print_help()
        return 0
    return demo(args.sim, Path(args.out), args.driver_dir)


if __name__ == "__main__":
    raise SystemExit(main())
