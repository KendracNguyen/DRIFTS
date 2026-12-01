"""The LCD's start-up after the welcome screen: a face check and a calibration with the
camera on the screen. (Who is driving is set in the phone app's Profile, not here.)

    face     The camera on the LCD, mirrored, with an oval: "Move left", "Come
             closer"... until the face sits in the oval for a moment.
    calib    "Look at the road": the road pose is taken (Quick calibration).
    done     Normal screens (the score).

The camera picture is only shown on the LCD here, never saved. Everything the
flow needs comes in as functions (hooks), so it is tested without hardware.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

FACE_OK_S = 1.2          # face in the oval this long -> calibrate
FACE_GIVE_UP_S = 30.0    # no usable face: carry on (the road pose is taken automatically later)
CALIB_MAX_S = 15.0
PREVIEW_FPS = 6.0

def face_hint(landmarks, frame_w: int, frame_h: int) -> tuple:
    """Where the face is in the (mirrored) LCD preview: (ok, hint).
    The preview shows the frame mirrored, so a face drawn on the left needs
    the driver to move to their right, like a mirror."""
    if not landmarks:
        return False, "Look at the camera"
    xs = [frame_w - p[0] for p in landmarks]               # mirrored, as on the LCD
    ys = [p[1] for p in landmarks]
    cx = (min(xs) + max(xs)) / 2 / frame_w
    cy = (min(ys) + max(ys)) / 2 / frame_h
    size = (max(ys) - min(ys)) / frame_h
    if size < 0.22:
        return False, "Come closer"
    if size > 0.80:
        return False, "Move back a little"
    if cx < 0.36:
        return False, "Move right"
    if cx > 0.64:
        return False, "Move left"
    if cy < 0.34:
        return False, "Move down a little"
    if cy > 0.66:
        return False, "Move up a little"
    return True, "Face in frame"


class StartupFlow:
    def __init__(self, speaker=None, frame: Optional[Callable[[], tuple]] = None,
                 calibrate: Optional[Callable[[], None]] = None, voice: bool = True, face_check: bool = True):
        self.speaker, self.frame_fn, self.calibrate_fn = speaker, frame, calibrate
        self.voice, self.face_check = voice, face_check
        self.phase = "off"
        self.until = 0.0
        self._face_ok_since: Optional[float] = None
        self._face_since = 0.0
        self.face: dict = {}
        self._last_preview = 0.0

    @property
    def active(self) -> bool:
        return self.phase not in ("off", "done")

    def begin(self, now: float) -> None:
        """Straight after the welcome screen: the face check (or the calibration without a camera)."""
        if self.face_check and self.frame_fn is not None:
            self.phase, self._face_since, self._face_ok_since = "face", now, None
            if self.voice and self.speaker is not None:
                self.speaker.play("FACE", now)
        else:
            self._calibrate(now)

    def button(self, event: str, now: float) -> bool:
        """The start-up no longer uses the button (kept for the LCD's call)."""
        return False

    # ------------------------------------------------------------ each tick
    def tick(self, st, now: float) -> None:
        if self.phase == "face":
            self._update_preview(now, check=True)
            if self.face.get("ok"):
                self._face_ok_since = self._face_ok_since or now
                if now - self._face_ok_since >= FACE_OK_S:
                    self._calibrate(now)
            else:
                self._face_ok_since = None
            if now - self._face_since >= FACE_GIVE_UP_S:
                log.info("[UI] No usable face after %.0f s: carrying on", FACE_GIVE_UP_S)
                self.phase = "done"
        elif self.phase == "calib":
            self._update_preview(now, check=False)
            self.face["progress"] = st.calib_progress or 0.0
            started = now - self.until >= 0.8                       # the status needs a moment to show it
            if (started and not st.calibrating) or now - self.until >= CALIB_MAX_S:
                self.phase = "done"

    def _calibrate(self, now: float) -> None:
        if self.calibrate_fn is None:
            self.phase = "done"
            return
        self.calibrate_fn()
        self.phase, self.until = "calib", now
        self.face["hint"] = "Look at the road"

    def _update_preview(self, now: float, check: bool) -> None:
        if now - self._last_preview < 1.0 / PREVIEW_FPS:
            return
        self._last_preview = now
        got = self.frame_fn() if self.frame_fn else None
        frame, landmarks = got if got else (None, None)
        if frame is None:
            self.face.update(img=None, ok=False, hint="Starting the camera")
            return
        h, w = frame.shape[:2]
        if check:
            ok, hint = face_hint(landmarks, w, h)
            self.face.update(ok=ok, hint=hint)
        self.face["img"] = frame

    # ------------------------------------------------------------ for the screen
    def view(self) -> Optional[str]:
        return {"face": "face", "calib": "face"}.get(self.phase)

    def context(self) -> dict:
        return {"face": {k: v for k, v in self.face.items()} | {"calibrating": self.phase == "calib"}}

    def stop(self) -> None:
        self.phase = "done"


def _espeak(text: str) -> Optional[Path]:
    """A short word spoken by espeak-ng as a WAV (the Outputs card's voice test), or None."""
    if not shutil.which("espeak-ng"):
        return None
    out = Path(tempfile.gettempdir()) / f"drifts_say_{abs(hash(text))}.wav"
    try:
        subprocess.run(["espeak-ng", "-s", "150", "-w", str(out), text], check=True, timeout=10,
                       capture_output=True)
        return out
    except (OSError, subprocess.SubprocessError):
        return None
