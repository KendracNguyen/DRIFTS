"""The DRIFTS state every driver-facing screen shows, and the shared rules for
showing it: alertness bands, labels and colours.

One model, several renderers: the Whisplay LCD (drifts/whisplay_ui.py) now,
the phone app next. Neither screen scores anything itself. The score is the
Pi's own face score (drifts/live.py: 100 x (1 - PERCLOS)) and its drowsy alert,
which also drive the buzzer and motors on the Pi (drifts/actuators.py). With
the optional driving module linked (OBD-II), its combined score and level are
used instead (Esp32/drifts_esp32/alertness.h).

Bands, so the screen always agrees with the buzzer and motors:

    score >= 70          normal    green   ALERTNESS NORMAL
    50 <= score < 70     caution   yellow  CAUTION            (Intervention 1)
    score < 50 or alert  high      red     HIGH FATIGUE       (Intervention 2)
    no score / stale     unavailable grey  NO SCORE

The driving module adds 5 points of hysteresis, so a score just above 70 can
still be "caution" while it recovers. Without a level, the score alone decides.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Optional

# Same numbers as the driving module's AlertConfig (Esp32/drifts_esp32/alertness.h).
OK_ABOVE = 70.0
LOW_BELOW = 50.0

NORMAL, CAUTION, HIGH, UNAVAILABLE = "normal", "caution", "high", "unavailable"
LEVEL_OF = {"OK": 0, "CAUTION": 1, "LOW": 2}
BAND_OF_TIER = {0: NORMAL, 1: CAUTION, 2: HIGH}

# ------------------------------------------------------------------ design tokens
def _hex(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


COLORS = {
    "burgundy": "#86172C", "burgundy_deep": "#650E20", "burgundy_accent": "#A51E39",
    "button": "#B51F3B", "blush": "#FFF4F5", "blush_surface": "#FBE8EC", "card": "#FFFFFF",
    "lcd_bg": "#0B0B0D", "lcd_surface": "#18181B", "lcd_line": "#2A2A2F",
    "text": "#191919", "text_muted": "#66666B", "divider": "#E9DDE0",
    "lcd_text": "#FFFFFF", "lcd_muted": "#A1A1AA", "track": "#3A3A40",
    "green": "#39D353", "yellow": "#FFC83D", "red": "#FF5964", "grey": "#8E8E96",
}
RGB = {k: _hex(v) for k, v in COLORS.items()}

BANDS = {
    NORMAL: {"color": "green", "title": "ALERTNESS NORMAL", "subtitle": "High alertness", "icon": "check"},
    CAUTION: {"color": "yellow", "title": "CAUTION", "subtitle": "Elevated fatigue detected", "icon": "warning"},
    HIGH: {"color": "red", "title": "HIGH FATIGUE", "subtitle": "Pull over safely", "icon": "alert"},
    UNAVAILABLE: {"color": "grey", "title": "NO SCORE", "subtitle": "Waiting for the camera", "icon": "dash"},
}


def band_for(score: Optional[float], level: Optional[str] = None, alert: bool = False) -> str:
    """The alertness band for a score (and the driving module's level, when known)."""
    if score is None:
        return UNAVAILABLE
    if alert:
        return HIGH
    if level in LEVEL_OF:
        return BAND_OF_TIER[LEVEL_OF[level]]
    return NORMAL if score >= OK_ABOVE else CAUTION if score >= LOW_BELOW else HIGH


def band_color(band: str) -> tuple:
    return RGB[BANDS[band]["color"]]


# ------------------------------------------------------------------ state
@dataclass
class UiState:
    """Everything a driver-facing screen needs. None = not measured (shown as --)."""
    # The score: the Pi's own (face), or the driving module's 1 Hz status when linked
    score: Optional[float] = None       # alert score 0-100 (100 = alert)
    level: int = 0                      # 0 OK, 1 Intervention 1, 2 Intervention 2
    alert: bool = False                 # drowsy alert running
    partial: bool = False               # eye data missing: driving only
    driving: Optional[float] = None     # driving score 0-100
    obd: Optional[str] = None           # "polling" when the dongle is live
    rpm: Optional[float] = None
    speed: Optional[float] = None       # km/h
    throttle: Optional[float] = None    # %
    esp_linked: bool = False            # the optional driving module (OBD-II) linked and fresh
    fw: Optional[str] = None
    # From the camera pipeline (drifts.live); None in the car app, which has no live face data
    vision: bool = False                # a camera pipeline is feeding this state
    camera_ok: Optional[bool] = None
    face_found: Optional[bool] = None
    eyes: Optional[str] = None          # "open" / "closed"
    perclos: Optional[float] = None     # 0-1
    blink_rate: Optional[float] = None  # per minute
    yaw: Optional[float] = None         # degrees from the road pose, + = driver's right
    pitch: Optional[float] = None       # degrees, + = looking down
    calibrated: Optional[bool] = None
    calib_progress: Optional[float] = None   # 0-1
    # Calibration the driver started in the phone app (the LCD shows it; the
    # automatic road-pose pass at start-up does not take over the screen).
    calibrating: Optional[str] = None   # "quick", "profile" (9 poses) or "test" (accuracy test)
    calib_prompt: Optional[str] = None  # the current pose, e.g. "Close your eyes"
    calib_step: Optional[int] = None    # 1-based
    calib_total: Optional[int] = None
    # Driving session: False = waiting for Start Driving in the app (no alerts; the LCD says so),
    # True = driving, None = no Start Driving gate (alerts whenever the camera runs)
    session: Optional[bool] = None
    # Labelling
    demo: bool = False                  # example or simulated data: the screen says DEMO
    t: float = 0.0                      # wall-clock time of this state

    @property
    def obd_ok(self) -> bool:
        return self.obd == "polling"

    @property
    def tier(self) -> int:
        return 2 if self.alert else self.level

    @property
    def band(self) -> str:
        if self.score is None:
            return UNAVAILABLE
        return BAND_OF_TIER[self.tier]

    @property
    def outputs_on(self) -> bool:
        """The buzzer and motors run at Intervention 2 and during the drowsy alert."""
        return self.score is not None and self.tier >= 2

    @property
    def pose_label(self) -> Optional[str]:
        if self.yaw is None or self.pitch is None:
            return None
        if abs(self.yaw) <= 15 and abs(self.pitch) <= 12:
            return "Neutral"
        if abs(self.yaw) > abs(self.pitch):
            return "Turned right" if self.yaw > 0 else "Turned left"
        return "Looking down" if self.pitch > 0 else "Looking up"

    def to_dict(self) -> dict:
        """The normalized state, as the phone app will read it."""
        d = asdict(self)
        return {
            "timestamp": self.t, "demo": self.demo,
            "alertness": {"score": self.score, "state": self.band, "valid": self.score is not None,
                          "partial": self.partial, "level": self.tier},
            "vision": {"eyes": self.eyes, "headPose": self.pose_label, "blinkRatePerMinute": self.blink_rate,
                       "perclos": self.perclos, "yaw": self.yaw, "pitch": self.pitch,
                       "calibrated": self.calibrated, "calibProgress": self.calib_progress},
            "vehicle": {"speedKmh": self.speed, "rpm": self.rpm, "throttlePercent": self.throttle,
                        "drivingScore": self.driving, "obd": self.obd},
            "interventions": {"audioActive": self.outputs_on, "vibrationActive": self.outputs_on},
            "devices": {"module": "online" if self.esp_linked else "offline",
                        "obd": "online" if self.obd_ok else "offline",
                        "camera": None if self.camera_ok is None else ("online" if self.camera_ok else "offline")},
            "raw": d,
        }


def state_from_status(status: dict, linked: bool, fresh: bool = True, **extra) -> UiState:
    """UiState from esp_link.parse_phone_json() output (the car app's BLE status)."""
    lvl = status.get("lvl")
    return UiState(score=status.get("score") if fresh else None, level=LEVEL_OF.get(lvl, 0),
                   alert=bool(status.get("alert")) and fresh, partial=bool(status.get("part")),
                   driving=status.get("drv_score"), obd=status.get("obd") if fresh else None,
                   rpm=status.get("rpm"), speed=status.get("spd"), throttle=status.get("thr"),
                   esp_linked=linked and fresh, fw=status.get("fw"), t=time.time(), **extra)


EYE_SHARE, DRIVING_SHARE = 0.7, 0.3     # the alert score: 0.7 x face + 0.3 x driving (alertness.h)
RIG_STALE_S = 5.0                       # the G29 rig posts its driving score once a second


def rig_fresh(drive_mode: Optional[dict]) -> Optional[float]:
    """The G29 rig's driving score (0-100, 100 = smooth) if rig mode is on and it is recent."""
    d = drive_mode or {}
    if d.get("mode") != "rig" or d.get("score") is None:
        return None
    age = d.get("age_s")
    return float(d["score"]) if age is not None and age <= RIG_STALE_S else None


def pi_score(eye: Optional[float], drive_mode: Optional[dict] = None) -> Optional[float]:
    """The Pi's own alert score without the driving module: the face alone in a car, or
    0.7 x face + 0.3 x the G29 rig's driving score in rig mode (the same split the ESP32 uses)."""
    if eye is None:
        return None
    drv = rig_fresh(drive_mode)
    if drv is None:
        return eye
    return round(EYE_SHARE * eye + DRIVING_SHARE * drv, 1)


def calib_fields(c: Optional[dict]) -> dict:
    """UiState calibration fields from drifts.live's status["calib_ui"] (None = not calibrating)."""
    if not c:
        return {}
    return {"calibrating": c.get("mode"), "calib_prompt": c.get("prompt"), "calib_step": c.get("step"),
            "calib_total": c.get("total"), "calib_progress": c.get("progress")}


def state_from_live(status: dict, stale_s: float = 5.0, now: Optional[float] = None) -> UiState:
    """UiState from drifts.live's /status.json (camera pipeline, plus the driving module if linked)."""
    now = time.time() if now is None else now
    esp = status.get("esp") or {}
    updated = esp.get("updated")
    fresh = updated is not None and now - updated <= stale_s
    linked = esp.get("link") not in (None, "disconnected") and fresh
    eye = status.get("eye") or {}
    pose = status.get("pose") or {}
    face = status.get("face") or {}
    eyes = {"open": "open", "closed": "closed"}.get(eye.get("state"))
    pose_on = bool(pose.get("enabled")) or bool(status.get("face"))
    sess = status.get("session") or {}
    session = (bool(sess.get("driving")) if sess.get("required") else None) if sess else None
    if not linked:
        # No driving module: the Pi's own score, its own drowsy alert, which also runs the
        # Pi's buzzer and motors ([alert] outputs = "pi")
        pi_out = esp.get("pi_out") or {}
        score = pi_score(eye.get("score"), status.get("drive_mode"))
        alert = bool(status.get("drowsy_sent")) or bool(pi_out.get("alert"))
        band = band_for(score, alert=alert)
        if session is False:          # parked, before Start Driving: no alert level, no voice
            alert, band = False, NORMAL
        esp = {"score": score, "alert": alert,
               "lvl": {NORMAL: "OK", CAUTION: "CAUTION", HIGH: "LOW"}.get(band),
               "drv_score": rig_fresh(status.get("drive_mode"))}
        fresh = True
    st = state_from_status(esp, linked=linked, fresh=fresh,
                           vision=True, camera_ok=status.get("error") is None and not status.get("camera_note"),
                           face_found=eyes is not None or bool(pose.get("found")),
                           eyes=eyes, perclos=eye.get("perclos"), blink_rate=face.get("blink_rate"),
                           yaw=pose.get("yaw"), pitch=pose.get("pitch"),
                           calibrated=bool(pose.get("calibrated")) if pose_on else None,
                           **{"calib_progress": pose.get("calib_progress") if pose_on else None,
                              **calib_fields(status.get("calib_ui"))},
                           demo=(status.get("esp") or {}).get("link") == "simulated", session=session)
    st.t = now
    return st
