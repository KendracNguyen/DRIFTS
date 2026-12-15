"""Camera-confirmed drowsiness -> DROWSY / NOT_DROWSY to the ESP32.

The ESP32's alert score is 0.7 x eye + 0.3 x driving. Parked, or with no
OBD dongle, driving sits near 100, so the eye part alone can only pull the
score to about 60 (CAUTION), never into Intervention 2, even with the eyes
closed. The design has the camera confirm drowsiness itself instead (the
"Pi reports DROWSY" path that starts the buzzer and motors). drifts.live
uses this to do that:

    DROWSY      once the face mesh's state has been "drowsy" (eyes closed
                >= 1 s, or drowsiness > 50) for `confirm_s`, then again
                every `repeat_s` while it lasts (an ESP32 alert is capped at
                20 s, so it would otherwise lapse)
    NOT_DROWSY  once the driver has been alert for `clear_s` after an alert

Pure logic: tests/test_drowsy_trigger.py.
"""

from __future__ import annotations

from typing import Optional


# The phone app's Alert Sensitivity (Profile, js/sensitivity.js): confirm_s / clear_s per level
SENSITIVITY = {"high": (1.5, 3.0), "normal": (2.0, 2.0), "low": (2.5, 1.5)}
DEFAULT_LEVEL = "low"         # the sim rig setting: the most accurate in testing; the phone can change it


class DrowsyTrigger:
    def set_sensitivity(self, level: str) -> str:
        """Low waits longer before alerting and stops sooner. Head-down stays immediate."""
        if level not in SENSITIVITY:
            raise ValueError(f"sensitivity must be one of {sorted(SENSITIVITY)}")
        self.confirm_s, self.clear_s = SENSITIVITY[level]
        self.level = level
        return level

    def __init__(self, confirm_s: float = SENSITIVITY[DEFAULT_LEVEL][0], repeat_s: float = 10.0,
                 clear_s: float = SENSITIVITY[DEFAULT_LEVEL][1]):
        self.confirm_s, self.repeat_s, self.clear_s = confirm_s, repeat_s, clear_s
        self.level = next((k for k, v in SENSITIVITY.items() if v == (confirm_s, clear_s)), None)
        self.drowsy_since: Optional[float] = None
        self.alert_since: Optional[float] = None
        self.last_sent: Optional[float] = None
        self.active = False          # DROWSY sent and not yet cleared
        self.sent = 0

    def reset(self) -> None:
        """A new drive (or the end of one): forget any episode, keep the sensitivity."""
        self.drowsy_since = self.alert_since = self.last_sent = None
        self.active = False

    def update(self, now: float, state: Optional[str], urgent: bool = False) -> Optional[str]:
        """state: the face's "drowsy" / "alert" / "no_face" (None = unknown).
        urgent: already confirmed (the head dropped down, HeadDown): no confirm_s wait.
        Returns the command to send now, or None."""
        if state == "drowsy":
            self.alert_since = None
            if self.drowsy_since is None:
                self.drowsy_since = now
            if now - self.drowsy_since < self.confirm_s and not urgent:
                return None
            if not self.active or now - (self.last_sent or 0) >= self.repeat_s:
                self.active, self.last_sent = True, now
                self.sent += 1
                return "DROWSY"
            return None
        self.drowsy_since = None
        if state == "alert" and self.active:
            if self.alert_since is None:
                self.alert_since = now
            if now - self.alert_since >= self.clear_s:
                self.active, self.alert_since = False, None
                return "NOT_DROWSY"
        return None


class HeadDown:
    """Head dropped forward: pitch at or past pitch_deg (relative to the calibrated road pose,
    + = down) for hold_s. Always an alert: a head falling forward is a microsleep sign, so it
    skips the usual confirm time (DrowsyTrigger.update(urgent=True)).

    A head that drops far enough loses the face. If the face disappears while the head was
    already going down (last pitch >= falling_deg), that still counts as head down, for up to
    lost_s; after that it is "no face" (the driver out of view), not an endless alarm.
    """

    def __init__(self, pitch_deg: float = 35.0, hold_s: float = 0.5, falling_deg: float = 20.0,
                 lost_s: float = 10.0):
        self.pitch_deg, self.hold_s, self.falling_deg, self.lost_s = pitch_deg, hold_s, falling_deg, lost_s
        self.since: Optional[float] = None       # pitch past pitch_deg since
        self.last_pitch: Optional[float] = None
        self.lost_at: Optional[float] = None     # the face disappeared at (while going down)
        self.down = False

    def update(self, now: float, found: bool, pitch: Optional[float]) -> bool:
        if found and pitch is not None:
            self.lost_at = None
            self.last_pitch = pitch
            if pitch >= self.pitch_deg:
                if self.since is None:
                    self.since = now
            else:
                self.since = None
            self.down = self.since is not None and now - self.since >= self.hold_s
            return self.down
        # no face (or no pose): still down if the head was going down when it was lost
        if self.last_pitch is not None and self.last_pitch >= self.falling_deg:
            if self.lost_at is None:
                self.lost_at = now
            self.down = now - self.lost_at <= self.lost_s
        else:
            self.down = False
        self.since = None
        return self.down
