"""DRIFTS live dashboard: camera feed with eye tracking, ESP32 telemetry, and
training-frame capture, served as a web page.

    # Laptop + webcam + ESP32 on USB (no Pi needed):
    python -m drifts.live --esp serial --port COM5
    # Raspberry Pi in the car (Pi camera, ESP32 on the wire; auto = Bluetooth if the wire fails):
    sudo systemctl stop drifts && python -m drifts.live --esp auto
    # No hardware at all:
    python -m drifts.live --esp sim
    # All eight face signals (laptop webcam first, then the Pi):
    python -m drifts.live --face mesh --camera 0 --esp sim      # see Docs/face-signals.md

Then open http://localhost:8080 (or http://<pi-address>:8080 from a phone on
the same network).

What it does, once per camera frame:
  1. eyes.EyeTracker finds the face and eyes -> open / closed / no face
  2. PerclosWindow -> PERCLOS over the last N seconds -> eye score 0-100
  3. every --eye-every seconds the eye score is sent to the ESP32 as EYE:<n>,
     so the ESP32's alert score and alert outputs react to the camera live
The ESP32 link supplies OBD (rpm / speed / throttle), the alert score and
level, all shown next to the video.

Capture buttons save the raw frame plus a label in the Simuletic layout
(images/ + labels/<session>.json), so `training/train.py --data-dir captures`
can train on it directly.
"""

from __future__ import annotations

import argparse
import collections
import json
import logging
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from drifts.camera import Camera
from drifts.config import load_config
from drifts.esp_link import make_link
from drifts.eyes import CLOSED, NO_FACE, OPEN, ClearFade, EyeObservation, EyeTracker, PerclosWindow, eye_score
from drifts.headpose import AttentionTracker, Calibration, HeadPose, estimate
from drifts.perf import PerfMonitor, capability

log = logging.getLogger("drifts.live")

LABELS = {"open": "Open", "closed": "Closed", "drowsy": "Drowsy/Microsleep"}
TESTS = {"buzzer": "TEST:0:2000", "vibration": "TEST:2000:0"}   # phone Settings: 2 s each
# Rig mode: driving events the app detects on the Logitech G29 (js/wheel.js), relayed as EVT:<type>.
RIG_EVENTS = ("SWERVE", "JERK", "BRAKE", "WEAVE")
RIG_REASSERT_S = 5.0        # resend RIG ON this often, so an ESP32 that restarted rejoins rig mode


class VideoSource:
    """Camera stand-in: loops a video file or a folder of .jpg/.png images."""

    def __init__(self, path: str, fps: float = 8.0):
        self.path, self.period = Path(path), 1.0 / max(0.5, fps)
        self._cap = None
        self._files: list[Path] = []
        self._i = 0
        self._next = 0.0

    def start(self) -> None:
        import cv2
        if self.path.is_dir():
            self._files = sorted(f for f in self.path.iterdir() if f.suffix.lower() in (".jpg", ".jpeg", ".png"))
            if not self._files:
                raise FileNotFoundError(f"no images in {self.path}")
        else:
            self._cap = cv2.VideoCapture(str(self.path))
            if not self._cap.isOpened():
                raise FileNotFoundError(f"cannot open video {self.path}")
        log.info("Playing %s instead of a camera", self.path)

    def grab(self):
        import cv2
        wait = self._next - time.time()
        if wait > 0:
            time.sleep(wait)
        self._next = time.time() + self.period
        if self._files:
            img = cv2.imread(str(self._files[self._i % len(self._files)]))
            self._i += 1
            return img
        ok, frame = self._cap.read()
        if not ok:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = self._cap.read()
        return frame if ok else None

    def stop(self) -> None:
        if self._cap is not None:
            self._cap.release()


class Capture:
    """Saves labelled frames as images/<name>.jpg + labels/<session>.json."""

    def __init__(self, root: Path):
        self.root = root
        self.session = "drifts_live_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        self.samples: list[dict] = []
        self.counts = {k: 0 for k in LABELS}
        self._lock = threading.Lock()
        self._t0 = time.time()

    def save(self, frame, label: str, perclos: Optional[float]) -> str:
        import cv2
        with self._lock:
            (self.root / "images").mkdir(parents=True, exist_ok=True)
            (self.root / "labels").mkdir(parents=True, exist_ok=True)
            name = f"{self.session}_f{len(self.samples):05d}.jpg"
            cv2.imwrite(str(self.root / "images" / name), frame)
            self.samples.append({
                "image": name,
                "timestamp": round(time.time() - self._t0, 3),
                "attributes": {"eye_state": LABELS[label],
                               "perclos": None if perclos is None else round(perclos, 3)},
            })
            self.counts[label] += 1
            doc = {"info": {"source": "drifts.live webcam", "metadata": "DRIFTS capture"},
                   "samples": self.samples}
            (self.root / "labels" / f"{self.session}.json").write_text(json.dumps(doc, indent=1))
            return name


class Pipeline:
    """Camera -> eye tracker -> PERCLOS -> annotated JPEG, plus EYE sending."""

    def __init__(self, camera: Camera, link, args):
        self.camera, self.link, self.args = camera, link, args
        # Pi 5 rig: the camera source itself delivers every face signal (dms-face).
        self.face_on = hasattr(camera, "face")
        # Haar eye tracker: not needed with the Pi 5 face backend; optional on the
        # Pi Zero with the AI Camera (CPU-bound).
        self.tracker = None if (args.no_eyes or self.face_on) else EyeTracker(work_width=args.work_width)
        # Head pose + road attention from camera keypoints (AI Camera or simulated),
        # or from the Pi 5 face backend.
        self.pose_on = args.pose != "off" or self.face_on
        self.backend = getattr(camera, "backend", "mediapipe") if self.face_on else args.pose
        # Dev view: the full-analysis overlay and close-ups are drawn only while
        # someone is watching them (they cost CPU on a Pi Zero).
        # Privacy: the preview JPEG is only made while a phone is watching it, and
        # every frame is analysed in memory and dropped (nothing is written unless
        # Training Capture is used). /privacy.json reports it.
        self.stream_until = 0.0
        # Symposium visitors (--viewers): one lighter stream, encoded once and shared by
        # every phone, only while someone watches it.
        self.viewer_until = 0.0
        self.viewer_jpeg: Optional[bytes] = None
        self.viewer_id = 0
        self._viewer_t = 0.0
        self.viewers = 0                          # phones watching the visitor stream now
        self.frames_analysed = 0
        self.sent_log: collections.deque = collections.deque(maxlen=12)   # (t, message) to the ESP32
        # Rig mode (symposium driving rig): CAR mode by default. In RIG mode the app sends the
        # G29 driving score and the Pi relays it to the ESP32 as RIG:<n> (see set_rig_mode).
        self.rig_mode = False
        self.rig_score: Optional[int] = None
        self.rig_at = 0.0
        self.rig_on_sent = 0.0
        self.rig_events: collections.deque = collections.deque(maxlen=8)    # (t, type)
        # Driving session: with session_required ([alert] wait_for_start, set by build()), no
        # drowsy alert runs until the phone app's Start Driving (POST /session?on=1).
        self.session_required = False
        self.session_by = "app"           # who started / ended the drive: app, voice, button, auto
        self.driving = False
        self.driving_since: Optional[float] = None
        self.perf = PerfMonitor()
        # Extension points (Tokyo uses them): per-frame callbacks f(pipe, now),
        # extra status fields, and fields overlaid on the ESP32 snapshot (e.g.
        # an alert score computed on this computer instead of the ESP32's).
        self.hooks: list = []
        self.extra_status: dict = {}
        self.esp_override: dict = {}
        self._perf, self._perf_t = self.perf.snapshot(), 0.0
        self.cal = Calibration(auto_samples=args.calib_frames)
        self.attn = AttentionTracker(yaw_limit=args.yaw_limit, pitch_down=args.pitch_limit,
                                     pitch_up=args.pitch_limit)
        self._prev_raw = None
        self.pose = {"enabled": self.pose_on, "source": args.pose, "found": False, "yaw": None,
                     "pitch": None, "roll": None, "profile": False, "quality": 0.0,
                     "attention": "unknown", "off_for": 0.0, "distracted": False, "glances": 0,
                     "calibrated": False, "calib_progress": 0.0, "people": 0, "inference_ms": None}
        self.window = PerclosWindow(args.window)
        self.capture = Capture(Path(args.capture_dir))
        self.send_eye = not args.no_eye
        from drifts.drowsy_trigger import DrowsyTrigger
        from drifts.drowsy_trigger import HeadDown
        self.drowsy_trigger = DrowsyTrigger()       # camera-confirmed DROWSY -> the alert (Pi outputs)
        self.head_down = HeadDown()                 # head dropped forward: always an alert
        self.jpeg: Optional[bytes] = None
        self.frame = None
        self.frame_id = 0
        self.clear_fade = ClearFade()
        self.eye = {"state": NO_FACE, "perclos": None, "score": None, "closed_for": 0.0,
                    "fps": 0.0, "last_sent": None, "warming": True}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._burst: list[str] = []
        self.started = time.time()
        self.error: Optional[str] = None          # why the camera thread stopped, for the page
        self.camera_note: Optional[str] = None    # e.g. "no webcam found: showing a blank image"
        # 1 Hz session history for the History tab: (t, alert score, eye score, rpm)
        self.history: list[tuple] = []
        from drifts.trips import TripLog
        self.trips = TripLog(Path(args.trips))     # the History tab's earlier drives
        self._trip_saved = 0.0
        self.whisplay = False                      # set when --whisplay drives the HAT
        self.whisplay_ui = None                    # that WhisplayUI (light / dark screens from the phone app)
        self.power_off_at: Optional[float] = None  # the phone's power button, with no LCD: off at this time
        from drifts.guided import Guided, load_profile
        self.guided = Guided(name=args.profile)
        self.calib_asked: Optional[float] = None   # when the phone (or the dev button) asked for a quick calibration
        self.profile = load_profile(args.profile) if self.face_on else None
        if self.profile:
            self.apply_profile(self.profile)
        self.driver: Optional[str] = (self.profile or {}).get("name")     # the profile in use (--profile)
        self._wifi = (-1e9, None)

    def face_fit(self) -> Optional[dict]:
        """Is the face in the oval? The LCD's start-up check, for the phone app's camera
        calibration card: {"ok", "hint", "mirror"}, or None without the face mesh."""
        if not self.face_on:
            return None
        from drifts.startup import face_hint
        frame = getattr(self.camera, "last_frame", None)
        if frame is None:
            return {"ok": False, "hint": "Starting the camera", "mirror": bool(self.args.mirror)}
        h, w = frame.shape[:2]
        ok, hint = face_hint(getattr(self.camera, "landmarks", None), w, h)
        return {"ok": ok, "hint": hint, "mirror": bool(self.args.mirror)}

    def frame_for_lcd(self):
        """(the last analysed frame, its face landmarks) for the LCD's face check, or None."""
        frame = getattr(self.camera, "last_frame", None)
        return None if frame is None else (frame, getattr(self.camera, "landmarks", None))

    def start(self) -> None:
        threading.Thread(target=self._run, name="camera", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def apply_profile(self, prof: dict) -> None:
        """A guided-calibration profile: road pose, off-road limits, eye and mouth scale."""
        if hasattr(self.camera, "apply_profile"):
            self.camera.apply_profile(prof)
        road = prof.get("road") or {}
        if road.get("yaw") is not None and road.get("pitch") is not None:
            self.cal.yaw0, self.cal.pitch0 = road["yaw"], road["pitch"]
            self.cal.roll0, self.cal.done = road.get("roll") or 0.0, True
        if prof.get("yaw_limit"):
            self.attn.yaw_limit = prof["yaw_limit"]
        if prof.get("pitch_limit"):
            self.attn.pitch_down = self.attn.pitch_up = prof["pitch_limit"]
        log.info("Driver profile %s: road pose, limits yaw %s / pitch %s, eye scale %s%s",
                 prof.get("name"), prof.get("yaw_limit"), prof.get("pitch_limit"),
                 "on" if prof.get("ear_open") else "off",
                 f" (skipped: {', '.join(prof['skipped'])}; re-run the calibration)" if prof.get("skipped") else "")

    def _guided_step(self, now: float) -> None:
        g = self.guided
        if not g.active:
            return
        # Camera-relative angles from the face mesh: the sequence measures its own road pose.
        g.update(now, dict(self.camera.face), dict(self.pose))
        if not g.active and g.profile and not g.profile.get("_saved"):
            from drifts.guided import save_profile
            path = save_profile(g.profile)
            g.profile["_saved"] = str(path)
            self.profile = g.profile
            self.apply_profile(g.profile)
            log.info("Calibration saved: %s", path)
        if not g.active and g.report and not g.report.get("_saved"):
            from drifts.guided import save_report
            path = save_report(g.report, Path(self.args.trips).parent)
            g.report["_saved"] = str(path)
            log.info("Accuracy test: overall %s, report %s", g.report.get("overall"), path)

    def start_guided(self, mode: str, name: Optional[str] = None) -> None:
        yawn = getattr(getattr(self.camera, "yawns", None), "open_thr", 0.5)
        self.guided.start(time.time(), mode=mode, name=name or self.args.profile, yawn_mar=yawn)

    def recalibrate(self) -> None:
        """Driver looks at the road; the next ~3 s become the neutral pose."""
        self.calib_asked = time.time()            # the LCD shows it (the start-up pass does not)
        self.cal.restart(self.args.calib_frames)
        if hasattr(self.camera, "calibrate"):
            self.camera.calibrate(self.args.calib_frames)

    def _update_pose(self, now: float) -> None:
        if self.face_on:
            return self._update_face_pose(now)
        kps = getattr(self.camera, "keypoints", None)
        raw = estimate(kps, prev=self._prev_raw) if kps is not None else None
        if raw is not None and raw.found:
            self._prev_raw = raw if not raw.profile else self._prev_raw
            self.cal.add(raw)
            pose = self.cal.apply(raw)
        else:
            self._prev_raw, pose = None, None
        from drifts.headpose import HeadPose
        state = self.attn.update(now, pose or HeadPose(found=False))
        prog = 1.0 if self.cal.done else len(self.cal._y) / max(1, self.cal.auto_samples)
        self.pose.update(found=bool(pose), yaw=pose.yaw if pose else None,
                         pitch=pose.pitch if pose else None, roll=pose.roll if pose else None,
                         profile=bool(pose and pose.profile), quality=pose.quality if pose else 0.0,
                         attention=state, off_for=self.attn.off_for(now),
                         distracted=self.attn.distracted(now), glances=self.attn.events,
                         calibrated=self.cal.done, calib_progress=prog,
                         people=getattr(self.camera, "people", 0),
                         inference_ms=getattr(self.camera, "inference_ms", None))

    def _update_face_pose(self, now: float) -> None:
        """Pi 5: head angles and iris gaze come from dms-face. With a driver
        profile they are already relative to the calibrated road pose; without
        one, the same auto-calibration as the AI Camera rig is applied."""
        f = self.camera.face
        raw = (HeadPose(found=True, yaw=f["yaw"], pitch=f["pitch"], roll=f["roll"], quality=1.0)
               if f.get("found") and f.get("yaw") is not None else None)
        if raw is not None and not getattr(self.camera, "profile_loaded", False):
            # Only learn the road pose from frames with the eyes open: a head
            # that droops while the eyes close must not become "normal".
            if f.get("eye_state", "open") == "open":
                self.cal.add(raw)
            raw = self.cal.apply(raw)
        calibrated = getattr(self.camera, "profile_loaded", False) or self.cal.done
        gd = f.get("gaze_dev")
        gaze_off = (gd is not None and gd > self.args.gaze_dev) or bool(f.get("eyes_closed"))
        state = self.attn.update(now, raw or HeadPose(found=False), gaze_off=gaze_off)
        prog = 1.0 if calibrated else len(self.cal._y) / max(1, self.cal.auto_samples)
        self.pose.update(found=bool(raw), yaw=raw.yaw if raw else None, pitch=raw.pitch if raw else None,
                         roll=raw.roll if raw else None, profile=False, quality=1.0 if raw else 0.0,
                         attention=state, off_for=self.attn.off_for(now), distracted=self.attn.distracted(now),
                         glances=self.attn.events, calibrated=calibrated, calib_progress=prog,
                         gaze_off=gaze_off, people=getattr(self.camera, "people", 0),
                         inference_ms=getattr(self.camera, "inference_ms", None))

    # ------------------------------------------------------------------ preview
    # The phone's camera card. The numbers are on the page, so the picture only
    # carries a light outline of what is measured: face, brows, eyes (green open,
    # red closed), irises, lips (amber on a yawn) and a short head-direction
    # arrow. No text, no banners.
    _OK = (120, 210, 90)          # BGR: green
    _BAD = (70, 70, 235)          # red
    _WARN = (40, 180, 250)        # amber
    _SOFT = (245, 240, 240)       # white

    def _draw_face(self, img, px, mirrored: bool) -> None:
        """A light outline from the 478-point mesh, drawn anti-aliased and blended."""
        import cv2
        import numpy as np
        from drifts.face_mediapipe import (BROWS, EYE_OUTLINES, FACE_OVAL, IRIS_CENTRES, LIPS_OUTER, NOSE_TIP)
        if px is None or len(px) < 468:
            return
        w = img.shape[1]
        P = np.array([[w - x if mirrored else x, y] for x, y in px], np.float32)
        span = float(np.ptp(P[list(FACE_OVAL), 0])) or 1.0
        t = max(1, int(round(span / 110)))                    # line weight follows face size
        f = self.camera.face
        closed = f.get("eye_state") in ("closed", "closing") or bool(f.get("eyes_closed"))

        def pts(idx):
            return (P[list(idx)] * 4).astype(np.int32)        # 2 bits of sub-pixel precision

        layer = img.copy()
        cv2.polylines(layer, [pts(FACE_OVAL)], True, self._SOFT, t, cv2.LINE_AA, shift=2)
        for br in BROWS:
            cv2.polylines(layer, [pts(br)], False, self._SOFT, t, cv2.LINE_AA, shift=2)
        cv2.addWeighted(layer, 0.35, img, 0.65, 0, img)       # face and brows: faint

        eye = self._BAD if closed else self._OK
        layer = img.copy()
        for e in EYE_OUTLINES:
            cv2.fillPoly(layer, [pts(e)], eye, cv2.LINE_AA, shift=2)
        cv2.addWeighted(layer, 0.22, img, 0.78, 0, img)       # a tint inside each eye
        for e in EYE_OUTLINES:
            cv2.polylines(img, [pts(e)], True, eye, t, cv2.LINE_AA, shift=2)
        if not closed and len(P) > max(IRIS_CENTRES):
            r = max(2, int(span / 70))
            for i in IRIS_CENTRES:
                cv2.circle(img, tuple(int(v) for v in P[i]), r, self._SOFT, -1, cv2.LINE_AA)
        layer = img.copy()
        cv2.polylines(layer, [pts(LIPS_OUTER)], True, self._WARN if f.get("yawning") else self._SOFT, t,
                      cv2.LINE_AA, shift=2)
        cv2.addWeighted(layer, 0.7, img, 0.3, 0, img)
        self._draw_heading(img, tuple(P[NOSE_TIP]), span * 0.35, mirrored, t + 1)

    def _draw_heading(self, img, nose, length: float, mirrored: bool, thickness: int) -> None:
        """A short arrow from the nose: where the head points. Green on the road, red off it."""
        import cv2
        import math
        if self.pose["yaw"] is None or self.pose["profile"]:
            return
        dx = math.sin(math.radians(self.pose["yaw"])) * length
        dx = dx if mirrored else -dx          # the driver's right shows on the image left
        dy = math.sin(math.radians(self.pose["pitch"])) * length
        if math.hypot(dx, dy) < length * 0.15:
            return                            # looking ahead: no arrow, nothing to see
        start = (int(nose[0]), int(nose[1]))
        end = (int(nose[0] + dx), int(nose[1] + dy))
        colour = self._OK if self.pose["attention"] == "on_road" else self._BAD
        cv2.arrowedLine(img, start, end, colour, thickness, cv2.LINE_AA, tipLength=0.3)

    def _draw_pose(self, img, kps, mirrored: bool) -> None:
        """Rigs with 5 keypoints and no mesh (AI Camera, sim): small eye dots + the arrow."""
        import cv2
        if kps is None or getattr(self.camera, "landmarks", None) is not None:
            return
        w = img.shape[1]
        pts = {}
        for i in range(5):
            x, y, c = float(kps[i][0]), float(kps[i][1]), float(kps[i][2])
            if c >= 0.3:
                pts[i] = (int(w - x if mirrored else x), int(y))
        span = abs(pts[1][0] - pts[2][0]) * 2.5 if 1 in pts and 2 in pts else 120.0
        for i in (1, 2):
            if i in pts:
                cv2.circle(img, pts[i], max(3, int(span / 40)), self._OK, -1, cv2.LINE_AA)
        if 0 in pts:
            self._draw_heading(img, pts[0], span * 0.35, mirrored, max(2, int(span / 90)))

    def request_capture(self, label: str, n: int) -> None:
        with self._lock:
            self._burst += [label] * max(1, min(n, 50))

    def _annotate(self, frame, obs, perclos, score, closed_for):
        """Eye-tracker rigs (no mesh): thin face and eye boxes. The numbers are on the page."""
        import cv2
        img = frame.copy()
        if self.face_on:
            return img
        colour = {OPEN: self._OK, CLOSED: self._BAD, NO_FACE: self._WARN}[obs.state]
        if obs.face:
            x, y, w, h = obs.face
            cv2.rectangle(img, (x, y), (x + w, y + h), colour, 2, cv2.LINE_AA)
        for x, y, w, h in obs.eyes:
            cv2.rectangle(img, (x, y), (x + w, y + h), self._SOFT, 1, cv2.LINE_AA)
        return img

    def _preview_crop(self, img):
        """Crop the preview to the phone card's 16:10, centred on the face (smoothed)."""
        h, w = img.shape[:2]
        px = getattr(self.camera, "landmarks", None) if self.face_on else None
        if px is not None and len(px) > 1:
            cx = sum(p[0] for p in px) / len(px)
            cx = w - cx if self.args.mirror else cx
            cy = sum(p[1] for p in px) / len(px)
            prev = getattr(self, "_crop_c", None)
            self._crop_c = (cx, cy) if prev is None else (prev[0] * 0.8 + cx * 0.2, prev[1] * 0.8 + cy * 0.2)
        cx, cy = getattr(self, "_crop_c", None) or (w / 2, h / 2)
        if w / h > 1.6:                                       # wider than the card: trim the sides
            cw, ch = int(h * 1.6), h
        else:                                                 # taller: trim top and bottom
            cw, ch = w, int(w / 1.6)
        x0 = int(min(max(cx - cw / 2, 0), w - cw))
        y0 = int(min(max(cy - ch / 2, 0), h - ch))
        return img[y0:y0 + ch, x0:x0 + cw]

    def _run(self) -> None:
        try:
            self._loop()
        except Exception as exc:
            # Without this the camera thread dies silently and the page just
            # shows a black feed at 0 fps. Say why, in the log and on the page.
            log.exception("Camera pipeline stopped")
            self.error = f"{type(exc).__name__}: {exc}"

    def _loop(self) -> None:
        import cv2
        self.camera.start()
        self.camera_note = describe_camera(self.camera)
        self._last_frame_t = time.time()
        last_send = 0.0
        t_fps, n_fps = time.time(), 0
        try:
            while not self._stop.is_set():
                frame = self.camera.grab()
                if frame is None:
                    if time.time() - self._last_frame_t > 5.0:
                        self.camera_note = ("The camera sends no frames. Another program probably has it: close other "
                                            "DRIFTS windows (check Task Manager for python), Zoom, Teams or the Camera "
                                            "app, then restart. Or try --camera 1.")
                    time.sleep(0.05)
                    continue
                self._last_frame_t = time.time()
                if self.camera_note and self.camera_note.startswith("The camera sends no frames"):
                    self.camera_note = None
                if self.args.mirror:
                    frame = cv2.flip(frame, 1)
                now = time.time()
                if self.face_on:
                    es = self.camera.face.get("eye_state") if self.camera.face.get("found") else None
                    obs = EyeObservation(CLOSED if es in ("closed", "closing") else
                                         OPEN if es in ("open", "opening") else NO_FACE)
                else:
                    obs = self.tracker.process(frame) if self.tracker else EyeObservation(NO_FACE)
                if self.pose_on:
                    self._update_pose(now)
                self.window.add(now, obs.state)
                perclos = self.window.perclos()
                score = eye_score(perclos)
                if self.face_on:      # dms-face PERCLOS: P80 over 60 s, invalid frames excluded
                    perclos = self.camera.face.get("perclos")
                    score = self.camera.eye_score()
                closed_for = self.window.closed_for(now)
                warming = self.window.coverage(now) < min(3.0, self.args.window)
                if self.face_on:
                    warming = self.camera.face.get("perclos") is None
                    # Fast recovery: no sign of fatigue for a few seconds -> the 60 s eye-closure
                    # history fades out of the score (the LCD's number), as in the phone app
                    f = self.camera.face
                    clear = (bool(f.get("found")) and f.get("eye_state") in ("open", "opening")
                             and not f.get("yawning") and f.get("state") != "drowsy" and not self.head_down.down)
                    score = ClearFade.apply(score, self.clear_fade.update(now, clear))

                if self.send_eye and score is not None and not warming and now - last_send >= self.args.eye_every:
                    last_send = now
                    self.link.send_eye(score)
                    self.eye["last_sent"] = score
                    self.sent_log.append((round(now, 1), f"EYE:{int(score)}"))
                # The eye score alone can't reach Intervention 2 (0.7 x eye + 0.3 x driving),
                # so a drowsy face is confirmed to the ESP32 as DROWSY: buzzer + motors.
                if (self.send_eye and self.face_on and not getattr(self.args, "no_drowsy", False)
                        and self.alerts_armed()):
                    f = self.camera.face
                    state = f.get("state") if f.get("found") else "no_face"
                    # Head dropped forward: always an alert, no confirm wait (drifts/drowsy_trigger.py)
                    pitch = self.pose.get("pitch") if self.pose.get("calibrated") else f.get("pitch")
                    head_down = self.head_down.update(now, bool(f.get("found")), pitch)
                    if head_down:
                        state = "drowsy"
                    cmd = self.drowsy_trigger.update(now, state, urgent=head_down)
                    if cmd:
                        self.link.send_command(cmd)
                        self.sent_log.append((round(now, 1), cmd))
                        log.info("[ALERT] Face %s%s -> %s", f.get("state"), " (head down)" if head_down else "", cmd)

                with self._lock:
                    burst = self._burst.pop(0) if self._burst else None
                if burst:
                    self.capture.save(frame, burst, perclos)

                img = self._annotate(frame, obs, perclos, score, closed_for)
                if self.face_on:
                    self._draw_face(img, getattr(self.camera, "landmarks", None), self.args.mirror)
                if self.pose_on:
                    self._draw_pose(img, getattr(self.camera, "keypoints", None), self.args.mirror)
                for hook in self.hooks:
                    try:
                        hook(self, now)
                    except Exception as exc:          # a bad hook must not stop the camera
                        log.warning("hook %s failed: %s", getattr(hook, "__name__", hook), exc)
                if now - self._perf_t >= 2.0:
                    self._perf, self._perf_t = self.perf.snapshot(), now
                self.frames_analysed += 1
                # The preview is only encoded while a phone has it open (/stream.mjpg).
                jpeg = (cv2.imencode(".jpg", self._preview_crop(img), [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
                        if now < self.stream_until else None)
                if now < self.viewer_until and now - self._viewer_t >= 1.0 / VIEWER_FPS:
                    self._viewer_t = now
                    crop = self._preview_crop(img)
                    h, w = crop.shape[:2]
                    if w > VIEWER_WIDTH:
                        crop = cv2.resize(crop, (VIEWER_WIDTH, int(h * VIEWER_WIDTH / w)), interpolation=cv2.INTER_AREA)
                    vj = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, VIEWER_QUALITY])[1].tobytes()
                    with self._lock:
                        self.viewer_jpeg, self.viewer_id = vj, self.viewer_id + 1
                if self.face_on and hasattr(self.camera, "apply_profile"):
                    self._guided_step(now)
                if not self.history or now - self.history[-1][0] >= 1.0:
                    esp = {**self.link.snapshot(), **self.esp_override}
                    self.history.append((round(now, 1), esp["score"], score, esp["rpm"], self.pose["yaw"]))
                    del self.history[:-3600]          # keep the last hour
                    if now - self._trip_saved >= 30:
                        self._trip_saved = now
                        self.save_trip()
                n_fps += 1
                if now - t_fps >= 2.0:
                    self.eye["fps"] = n_fps / (now - t_fps)
                    t_fps, n_fps = now, 0
                with self._lock:
                    self.jpeg, self.frame, self.frame_id = jpeg, frame, self.frame_id + 1
                    self.eye.update(state=obs.state, perclos=perclos, score=score,
                                    closed_for=closed_for, warming=warming)
        finally:
            self.camera.stop()

    def save_trip(self) -> None:
        from drifts.trips import summarize
        esp = self.link.snapshot()
        self.trips.save(summarize(list(self.history), self.started, demo=esp.get("link") == "simulated"))

    def wifi(self) -> Optional[str]:
        if time.time() - self._wifi[0] > 30:
            from drifts.whisplay_ui import wifi_ssid
            self._wifi = (time.time(), wifi_ssid())
        return self._wifi[1]

    def status(self) -> dict:
        st = self._status()
        st["calib_ui"] = self.calib_ui(st, time.time())
        st["face_fit"] = self.face_fit()
        # The alertness band, label and colour, from the same rules as the LCD (drifts/ui_model.py)
        from drifts.ui_model import BANDS, COLORS, state_from_live
        ui = state_from_live(st)
        b = BANDS[ui.band]
        st["ui"] = {"band": ui.band, "title": b["title"], "subtitle": b["subtitle"], "icon": b["icon"],
                    "color": COLORS[b["color"]], "pose": ui.pose_label, "demo": ui.demo,
                    "outputs_on": ui.outputs_on}
        st["wifi"] = self.wifi()
        st["whisplay"] = self.whisplay
        st["lcd_theme"] = getattr(self.whisplay_ui, "theme", None)
        st["power"] = self.power_state()
        out = getattr(self.link, "outputs", None)             # [alert] outputs = "pi"
        st["buzzer_pattern"] = getattr(out, "buzzer_pattern", None)
        st["sensitivity"] = self.drowsy_trigger.level
        st["guided"] = self.guided.snapshot(time.time())
        st["profile"] = (self.profile or {}).get("name")
        st["driver"] = self.driver
        pr = self.profile or {}
        st["profile_info"] = ({k: pr.get(k) for k in ("name", "created", "ear_open", "ear_closed", "mar_closed",
                                                     "mar_open", "yawn_mar", "yaw_limit", "pitch_limit")}
                              if pr else None)
        st["guided_capable"] = bool(self.face_on and hasattr(self.camera, "apply_profile"))
        st["mirror"] = bool(self.args.mirror)
        st["viewers"] = self.viewers
        return st

    def power_state(self) -> str:
        """For the phone's power button: "stopping" (shutting down), "booting" (camera not up yet) or "on"."""
        if self.power_off_at is not None or getattr(self.whisplay_ui, "shutdown_at", None) is not None:
            return "stopping"
        if self.face_on and self.frame_id == 0:
            return "booting"
        return "on"

    def request_power_off(self) -> Optional[str]:
        """The phone app's power button: the Pi powers off safely in a few seconds, by the same
        rules as the LCD button's hold (not during an alert, not while moving). None = started, else why not."""
        from drifts.ui_model import state_from_live
        from drifts.whisplay_ui import MOVING_KMH, SHUTDOWN_S, power_off
        st = state_from_live(self._status())
        ui = self.whisplay_ui
        if ui is not None:                              # the LCD shows "Shutting down" and says it
            r = ui.start_shutdown(st, time.monotonic())
            return None if r == "shutdown" else r.split(": ", 1)[-1]
        if st.tier >= 2:
            return "alert"
        if st.speed is not None and st.speed > MOVING_KMH:
            return "moving"
        if self.power_off_at is not None:
            return None
        self.power_off_at = time.time() + SHUTDOWN_S

        def go():
            why = power_off()
            if why:                                     # no sudo rule, or it failed: stay on
                log.warning("Shutdown failed: %s. Allow it with: WHISPLAY=1 bash deploy/install.sh", why)
                self.power_off_at = None
        t = threading.Timer(SHUTDOWN_S, go)
        t.daemon = True
        t.start()
        return None

    def calib_ui(self, st: dict, now: float) -> Optional[dict]:
        """A calibration the driver started, for the LCD: None when there is none."""
        g = self.guided
        if g.active:
            snap = g.snapshot(now)
            return {"mode": "profile" if g.mode == "calibrate" else "test", "prompt": snap["prompt"],
                    "step": snap["index"] + 1, "total": snap["total"], "progress": snap["hold"]}
        if self.calib_asked is None:
            return None
        # Done once the road pose is taken again, or given up after 30 s.
        if self.cal.done or now - self.calib_asked > 30:
            self.calib_asked = None
            return None
        prog = len(self.cal._y) / max(1, self.cal.auto_samples)
        return {"mode": "quick", "prompt": "Look at the road", "step": None, "total": None,
                "progress": round(min(1.0, prog), 2)}

    def privacy(self) -> dict:
        """What the camera produces, for the phone's privacy panel: the numbers
        it measures, the face points it works from, what is sent and what is kept."""
        f = dict(getattr(self.camera, "face", {}) or {}) if self.face_on else {}
        px = getattr(self.camera, "landmarks", None) if self.face_on else None
        w, h = getattr(self.camera, "frame_size", (0, 0)) if self.face_on else (0, 0)
        pts = []
        if px and w and h:          # 478 points, 0-1000 of the frame: what the analysis works from
            pts = [v for x, y in px for v in (round(1000 * x / w), round(1000 * y / h))]
        keys = ("found", "ear", "mar", "yaw", "pitch", "roll", "blink_rate", "perclos", "eye_state",
                "yawns", "drowsiness", "state", "inference_ms")
        saved = sum(self.capture.counts.values())
        return {
            "measures": {k: (round(f[k], 3) if isinstance(f.get(k), float) else f.get(k)) for k in keys},
            "points": pts, "mirror": bool(self.args.mirror),
            "sent": [{"t": t, "msg": m} for t, m in list(self.sent_log)],
            "frames_analysed": self.frames_analysed,
            "frames_saved": saved, "saved_dir": str(self.capture.root.resolve()) if saved else None,
            "uploads": 0,
            "preview_open": time.time() < self.stream_until,
            "fps": self.eye.get("fps"), "time": time.time(),
        }

    def _send_esp(self, cmd: str) -> None:
        self.link.send_command(cmd)
        self.sent_log.append((round(time.time(), 1), cmd))

    def set_rig_mode(self, on: bool) -> None:
        """RIG ON / RIG OFF to the ESP32. CAR mode (off) is the default."""
        self.rig_mode = bool(on)
        if not on:
            self.rig_score = None
        self._send_esp("RIG ON" if on else "RIG OFF")
        self.rig_on_sent = time.time()

    def set_session(self, on: bool, by: str = "app") -> None:
        """Start Driving / I have arrived in the phone app, or the LCD's start menu (by "voice",
        "button" or "auto"). Ending a drive stops a running alert."""
        on = bool(on)
        if on != self.driving:
            self.session_by = by
        if on and not self.driving:
            self.driving_since = time.time()
        if not on and self.driving:
            self.driving_since = None
            if self.drowsy_trigger.active:
                self._send_esp("NOT_DROWSY")
        if on != self.driving:
            self.drowsy_trigger.reset()
            self.head_down.since = self.head_down.lost_at = None
            self.head_down.down = False
        self.driving = on
        log.info("[SESSION] %s", "Start Driving: alerts on" if on else "Arrived: alerts off until Start Driving")

    def alerts_armed(self) -> bool:
        """Drowsy alerts run: always without the Start Driving gate, else only while driving."""
        return self.driving or not self.session_required

    def session_status(self) -> dict:
        return {"driving": self.driving, "required": self.session_required, "since": self.driving_since,
                "by": self.session_by}

    def rig_drive(self, score: Optional[int], evt: Optional[str]) -> bool:
        """A driving score (0-100, 100 = smooth) and/or event from the G29 rig. Relayed only in RIG mode."""
        if not self.rig_mode:
            return False
        now = time.time()
        if now - self.rig_on_sent >= RIG_REASSERT_S:
            self.link.send_command("RIG ON")
            self.rig_on_sent = now
        if score is not None:
            self.rig_score, self.rig_at = score, now
            self.link.send_command(f"RIG:{score}")       # once a second: kept out of sent_log
        if evt is not None:
            self.rig_events.append((round(now, 1), evt))
            self._send_esp(f"EVT:{evt}")
        return True

    def rig_status(self) -> dict:
        age = round(time.time() - self.rig_at, 1) if self.rig_score is not None else None
        return {"mode": "rig" if self.rig_mode else "car", "score": self.rig_score, "age_s": age,
                "events": [{"t": t, "type": e} for t, e in self.rig_events]}

    def _status(self) -> dict:
        with self._lock:
            eye = dict(self.eye)
        return {
            "eye": eye, "eye_sending": self.send_eye, "eyes_sent": self.link.eyes_sent,
            "drowsy_sent": self.drowsy_trigger.active, "head_down": self.head_down.down,
            "eye_tracker": self.tracker is not None or self.face_on, "pose": dict(self.pose),
            "face": dict(self.camera.face) if self.face_on else None,
            "rig": {"name": self.args.rig_name or self._perf["model"], "backend": self.backend,
                    "fps": eye["fps"], "inference_ms": getattr(self.camera, "inference_ms", None),
                    "perf": self._perf, **capability(self.backend)},
            "esp": {**self.link.snapshot(), **self.esp_override}, "log": list(self.link.log_lines)[-12:],
            "drive_mode": self.rig_status(),
            "session": self.session_status(),
            **self.extra_status,
            "capture": {"session": self.capture.session, "counts": self.capture.counts,
                        "dir": str(self.capture.root.resolve()), "pending": len(self._burst)},
            "window_s": self.args.window, "time": time.time(), "started": self.started,
            "error": self.error, "camera_note": self.camera_note,
        }


def describe_camera(cam) -> Optional[str]:
    """A warning for the page when there is no real camera behind the source."""
    inner = getattr(cam, "camera", cam)
    if getattr(inner, "_picam2", None) is None and getattr(inner, "_cv_cap", "n/a") is None:
        return ("No webcam opened, so this is a blank test image. Close other apps using the camera "
                "(Zoom, Teams, the Windows Camera app, another browser tab), or try --camera 1.")
    return None


def make_handler(pipe: Pipeline):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):   # keep the console for the app's own log
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            try:
                self._send_now(code, body, ctype)
            except ConnectionError:      # the browser closed or refreshed the page mid-reply: harmless
                pass

        def _send_now(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            # Lets the comparison page on the other rig read this one.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                # The DRIFTS app is the Pi's home page (the same app as app.driftsdriver.com)
                self.send_response(302)
                self.send_header("Location", "/app/")
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif path == "/dashboard":
                # The old developer dashboard. Read per request: edits show on refresh.
                self._send(200, PAGE_FILE.read_bytes(), "text/html; charset=utf-8")
            elif path == "/history.json":
                h = list(pipe.history)
                self._send(200, json.dumps({"t": [r[0] for r in h], "score": [r[1] for r in h],
                                            "eye": [r[2] for r in h], "rpm": [r[3] for r in h],
                                            "yaw": [r[4] for r in h]}).encode(),
                           "application/json")
            elif path == "/drivers.json" and self._viewer():
                self._send(200, json.dumps({"drivers": [], "driver": None}).encode(), "application/json")
            elif path == "/drivers.json":
                from drifts import drivers as dv
                names = dv.list_drivers()
                self._send(200, json.dumps({"drivers": [{"name": n} for n in names], "driver": pipe.driver}).encode(),
                           "application/json")
            elif path == "/privacy.json":
                self._send(200, json.dumps(pipe.privacy()).encode(), "application/json")
            elif path == "/trips.json":
                self._send(200, json.dumps(pipe.trips.load()).encode(), "application/json")
            elif path.startswith("/static/icons/") and path.endswith(".png"):
                f = ICON_DIR / Path(path).name                 # name only: no way out of the folder
                if f.exists():
                    body = f.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._send(404, b"not found", "text/plain")
            elif path in ("/manifest.webmanifest", "/favicon.ico"):
                if path == "/favicon.ico":
                    self.send_response(301)
                    self.send_header("Location", "/static/icons/icon-32.png")
                    self.end_headers()
                else:
                    self._send(200, json.dumps(WEB_MANIFEST).encode(), "application/manifest+json")
            elif path.startswith("/static/fonts/") and path.endswith(".woff2"):
                f = FONT_DIR / Path(path).name
                if f.exists():
                    self.send_response(200)
                    body = f.read_bytes()
                    self.send_header("Content-Type", "font/woff2")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "max-age=86400")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._send(404, b"no such font", "text/plain")
            elif path == "/app":
                self.send_response(301)
                self.send_header("Location", "/app/")
                self.end_headers()
            elif path.startswith("/app/"):
                self._app_file(path[len("/app/"):] or "index.html")
            elif path == "/compare":
                self._send(200, PAGE_FILE.with_name("compare.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/status.json":
                st = pipe.status()
                if self._viewer():
                    st["viewer"] = True
                    st["viewer_video"] = not pipe.args.no_video_for_viewers
                    st.pop("profile_info", None)
                self._send(200, json.dumps(st).encode(), "application/json")
            elif path == "/stream.mjpg" and self._viewer():
                self._viewer_stream()
            elif path == "/stream.mjpg":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                last = -1
                try:
                    while True:
                        pipe.stream_until = time.time() + 3.0     # encode frames only while watched
                        with pipe._lock:
                            jpeg, fid = pipe.jpeg, pipe.frame_id
                        if jpeg is not None and fid != last:
                            last = fid
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                             + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                        time.sleep(0.03)
                except ConnectionError:      # viewer left (broken pipe / reset / aborted on Windows)
                    pass
            else:
                self._send(404, b"not found", "text/plain")

        def _app_file(self, rel: str):
            """A file of the phone app (drifts/app/). Only files inside that folder, known types."""
            f = (APP_DIR / rel).resolve()
            if APP_DIR.resolve() not in f.parents or not f.is_file() or f.suffix not in APP_TYPES:
                self._send(404, b"not found", "text/plain")
                return
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", APP_TYPES[f.suffix])
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            if f.name == "sw.js":
                self.send_header("Service-Worker-Allowed", "/app/")
            self.end_headers()
            self.wfile.write(body)

        def _viewer(self) -> bool:
            """--viewers: everyone except this computer itself is a view-only visitor."""
            if not getattr(pipe.args, "viewers", False):
                return False
            ip = self.client_address[0]
            presenters = getattr(pipe.args, "presenter", None) or []
            return ip not in LOCAL_ADDRS and ip not in presenters and ip.removeprefix("::ffff:") not in presenters

        def _viewer_stream(self):
            """The visitors' stream: ~VIEWER_FPS, smaller and lighter, shared by all phones; capped."""
            if pipe.args.no_video_for_viewers:
                self._send(403, b"video is off for visitors", "text/plain")
                return
            with pipe._lock:
                if pipe.viewers >= pipe.args.max_viewers:
                    full = True
                else:
                    full = False
                    pipe.viewers += 1
            if full:
                self._send(503, b"Too many viewers: try again in a minute", "text/plain")
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = -1
                while True:
                    pipe.viewer_until = time.time() + 3.0
                    with pipe._lock:
                        jpeg, vid = pipe.viewer_jpeg, pipe.viewer_id
                    if jpeg is not None and vid != last:
                        last = vid
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                    time.sleep(0.05)
            except ConnectionError:
                pass
            finally:
                with pipe._lock:
                    pipe.viewers -= 1

        def do_POST(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if self._viewer():                    # visitors can look, never control
                self._send(403, b"view only", "text/plain")
                return
            if u.path == "/capture" and q.get("label", [""])[0] in LABELS:
                pipe.request_capture(q["label"][0], int(q.get("n", ["1"])[0]))
                self._send(200, b"ok", "text/plain")
            elif u.path == "/calibrate":
                pipe.recalibrate()
                self._send(200, b"ok", "text/plain")
            elif u.path == "/guided":
                act = q.get("action", ["start"])[0]
                if act == "cancel":
                    pipe.guided.cancel()
                elif q.get("mode", ["calibrate"])[0] in ("calibrate", "test") and pipe.face_on:
                    name = "".join(ch for ch in q.get("name", [pipe.args.profile])[0] if ch.isalnum() or ch in "-_")
                    pipe.start_guided(q.get("mode", ["calibrate"])[0], name or pipe.args.profile)
                self._send(200, b"ok", "text/plain")
            elif u.path == "/beep":
                pipe.link.send_command("BEEP")      # ESP32 firmware v15+: one 1 s beep
                self._send(200, b"ok", "text/plain")
            elif u.path == "/test" and q.get("what", [""])[0] in TESTS:
                cmd = TESTS[q["what"][0]]           # the ESP32's pin test: TEST:<motor ms>:<buzzer ms>
                ms = q.get("ms", [""])[0]
                if ms.isdigit():                    # Outputs card: ?ms=3000 (0.5-5 s)
                    ms = max(500, min(5000, int(ms)))
                    cmd = "TEST:%d:%d" % ((ms, 0) if q["what"][0] == "vibration" else (0, ms))
                pipe.link.send_command(cmd)
                pipe.sent_log.append((round(time.time(), 1), cmd))
                self._send(200, b"ok", "text/plain")
            elif u.path == "/session" and q.get("on", [""])[0] in ("0", "1"):
                pipe.set_session(q["on"][0] == "1")        # Start Driving / I have arrived (phone app)
                self._send(200, json.dumps(pipe.session_status()).encode(), "application/json")
            elif u.path == "/rig" and q.get("on", [""])[0] in ("0", "1"):
                pipe.set_rig_mode(q["on"][0] == "1")       # RIG mode (G29 rig) or CAR mode
                self._send(200, json.dumps(pipe.rig_status()).encode(), "application/json")
            elif u.path == "/drive":
                raw, evt = q.get("score", [None])[0], q.get("evt", [None])[0]
                score = int(raw) if raw is not None and raw.isdigit() and int(raw) <= 100 else None
                evt = evt.upper() if evt and evt.upper() in RIG_EVENTS else None
                if score is None and evt is None:
                    self._send(400, b"score 0-100 and/or evt SWERVE|JERK|BRAKE|WEAVE", "text/plain")
                    return
                if not pipe.rig_drive(score, evt):
                    self._send(409, b"car mode: turn on rig mode first (POST /rig?on=1)", "text/plain")
                    return
                self._send(200, b"ok", "text/plain")
            elif u.path == "/voice_test":
                ok, why = speak_test(load_config().whisplay.audio_device)   # the LCD's speaker says "Test"
                pipe.sent_log.append((round(time.time(), 1), "VOICE TEST"))
                self._send(200, json.dumps({"ok": ok, "why": why}).encode(), "application/json")
            elif u.path == "/power" and q.get("action", [""])[0] == "off":
                why = pipe.request_power_off()
                self._send(200 if why is None else 409, json.dumps({"ok": why is None, "why": why}).encode(),
                           "application/json")
            elif u.path == "/lcd_theme" and q.get("mode", [""])[0] in ("dark", "light", "toggle"):
                ui = pipe.whisplay_ui
                if ui is None:
                    self._send(409, b"no LCD: start with --whisplay", "text/plain")
                    return
                mode = q["mode"][0]
                if mode == "toggle":
                    mode = "light" if ui.theme == "dark" else "dark"
                ui.set_theme(mode)                  # no banner: the change shows on the screen itself
                self._send(200, json.dumps({"theme": ui.theme}).encode(), "application/json")
            elif u.path == "/sensitivity" and q.get("level", [""])[0] in ("low", "normal", "high"):
                # The phone's Alert Sensitivity (Profile): how long the camera waits / clears
                level = pipe.drowsy_trigger.set_sensitivity(q["level"][0])
                self._send(200, json.dumps({"sensitivity": level}).encode(), "application/json")
            elif u.path == "/buzzer_pattern" and q.get("mode", [""])[0] in ("beeping", "constant"):
                out = getattr(pipe.link, "outputs", None)
                if out is None:
                    self._send(409, b'the Pi does not drive the buzzer: set [alert] outputs = "pi"', "text/plain")
                    return
                pattern = out.set_buzzer_pattern(q["mode"][0])
                self._send(200, json.dumps({"buzzer_pattern": pattern}).encode(), "application/json")
            elif u.path == "/say":
                # The phone app's spoken warnings on the LCD speaker (Voice/phrases.json names)
                ui = pipe.whisplay_ui
                name = q.get("name", [""])[0].upper()
                if ui is None:
                    self._send(409, b"no LCD speaker", "text/plain")
                    return
                if name not in ("LEVEL1", "LEVEL2", "RECOVERED"):
                    self._send(400, b"unknown phrase", "text/plain")
                    return
                said = ui.say(name, time.monotonic())
                self._send(200, json.dumps({"said": said}).encode(), "application/json")
            elif u.path == "/intervention":
                # The phone app's own seat / audio interventions (its score, the full-screen alarm,
                # the Sensors Test buttons): refreshed about once a second, off 3 s after it stops
                out = getattr(pipe.link, "outputs", None)
                if out is None:
                    self._send(409, b'the Pi does not drive the buzzer: set [alert] outputs = "pi"', "text/plain")
                    return
                out.app_outputs(q.get("seat", ["0"])[0] == "1", q.get("audio", ["0"])[0] == "1")
                self._send(200, json.dumps(out.snapshot()).encode(), "application/json")
            elif u.path == "/glasses" and hasattr(pipe.camera, "set_glasses_mode"):
                pipe.camera.set_glasses_mode(q.get("mode", ["auto"])[0])
                self._send(200, b"ok", "text/plain")
            elif u.path == "/eye_send":
                pipe.send_eye = q.get("on", ["1"])[0] == "1"
                self._send(200, b"ok", "text/plain")
            else:
                self._send(400, b"bad request", "text/plain")

    return Handler


def build_parser(prog: str = "python -m drifts.live") -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=prog, description="DRIFTS live dashboard")
    p.add_argument("--esp", choices=["serial", "uart", "ble", "auto", "sim"], default="sim",
                   help="ESP32 link: serial (USB console), uart (the wired Pi link, /dev/serial0), "
                        "ble, auto (the wire, with Bluetooth as the fallback), or sim (no hardware)")
    p.add_argument("--port", default="COM5", help="serial port for --esp serial (COM5, /dev/ttyACM0)")
    p.add_argument("--camera", type=int, default=0, help="webcam index (laptop)")
    p.add_argument("--camera-fps", type=int, default=None, help="camera frame rate (default: config.toml)")
    p.add_argument("--video", help="play a video file or a folder of images instead of a camera (loops)")
    p.add_argument("--pose", choices=["off", "imx500", "sim"], default="off",
                   help="head pose: imx500 = Raspberry Pi AI Camera, sim = scripted head on any camera")
    p.add_argument("--pose-model", default=None, help="AI Camera .rpk (default: HigherHRNet COCO)")
    p.add_argument("--pose-fps", type=int, default=15, help="AI Camera frame rate")
    p.add_argument("--yaw-limit", type=float, default=30.0, help="off road beyond this yaw (deg)")
    p.add_argument("--pitch-limit", type=float, default=20.0, help="off road beyond this pitch (deg)")
    p.add_argument("--calib-frames", type=int, default=30, help="frames averaged for the road pose")
    p.add_argument("--no-eyes", action="store_true", help="skip the Haar eye tracker (saves CPU on a Pi Zero)")
    p.add_argument("--face", choices=["off", "mesh", "mediapipe"], default="off",
                   help="mesh = all eight signals from MediaPipe's face landmarker (laptop, Pi Zero 2 W, Pi 5), "
                        "(Docs/face-signals.md); mediapipe = Pi 5 rig via dms-face")
    p.add_argument("--face-model", default=None, help="face_landmarker.task (default: downloaded to Raspberry/models)")
    p.add_argument("--whisplay", action="store_true",
                   help="also drive the Whisplay HAT screen with the live face data (Pi Zero; [whisplay] in config.toml)")
    p.add_argument("--whisplay-sim", action="store_true", help="--whisplay without the HAT (for testing)")
    p.add_argument("--glasses", choices=["auto", "on", "off"], default="auto",
                   help="--face mesh: glasses detection (on = always lean on head pose)")
    p.add_argument("--dms-dir", default=None, help="dms-face checkout (default ~/dms-face or $DMS_FACE_DIR)")
    p.add_argument("--profile", default="default",
                   help="driver profile: Raspberry/profiles/<name>.json from the phone app's guided "
                        "calibration (--face mesh), or the dms-face profile (--face mediapipe)")
    p.add_argument("--face-engine", choices=["auto", "mediapipe", "opencv"], default="auto",
                   help="--face mesh runs on MediaPipe, or on OpenCV (same models; for CPUs without AES such as "
                        "the Pi Zero 2 W, where MediaPipe 1.x crashes). auto picks")
    p.add_argument("--face-delegate", choices=["cpu", "gpu"], default="cpu",
                   help="MediaPipe delegate for --face mesh (gpu: Linux / macOS; falls back to the CPU)")
    p.add_argument("--ir", choices=["auto", "on", "off"], default="auto",
                   help="IR contrast enhancement: auto = when the image looks like night/IR")
    p.add_argument("--sim-night", choices=["off", "ir", "dark"], default="off",
                   help="simulate the NoIR camera at night on any camera (e.g. a laptop webcam): "
                        "ir = lit by the 850 nm board, dark = no IR light")
    p.add_argument("--sim-night-side", choices=["right", "left"], default="right",
                   help="side of the picture the simulated IR board lights from")
    p.add_argument("--yaw-sign", type=int, choices=[-1, 1], default=1, help="flip if yaw reads backwards")
    p.add_argument("--gaze-dev", type=float, default=0.16, help="iris deviation counted as off road")
    p.add_argument("--rig-name", default=None, help="label for the comparison page")
    p.add_argument("--video-fps", type=float, default=8.0, help="playback rate for --video")
    p.add_argument("--no-picamera", action="store_true", help="skip the Pi camera even if present")
    p.add_argument("--http-port", type=int, default=8080)
    p.add_argument("--viewers", action="store_true",
                   help="symposium: other devices get a view-only page (no controls) and a lighter shared stream; "
                        "only this computer can control the demo")
    p.add_argument("--presenter", action="append", metavar="IP",
                   help="--viewers: also let this device control the demo (e.g. the laptop running the G29 "
                        "rig app); repeatable")
    p.add_argument("--max-viewers", type=int, default=20, help="--viewers: phones watching the video at once")
    p.add_argument("--no-video-for-viewers", action="store_true",
                   help="--viewers: visitors see the signals and scores but not the camera")
    p.add_argument("--window", type=float, default=10.0, help="PERCLOS window, seconds")
    p.add_argument("--eye-every", type=float, default=2.0, help="seconds between EYE:<n> sends")
    p.add_argument("--no-drowsy", action="store_true",
                   help="don't send DROWSY when the face mesh sees drowsiness (score only)")
    p.add_argument("--no-eye", action="store_true", help="show eye tracking but do not send EYE scores")
    p.add_argument("--no-start-gate", action="store_true",
                   help="alert whenever the camera runs, without waiting for Start Driving in the app "
                        "(overrides [alert] wait_for_start)")
    p.add_argument("--work-width", type=int, default=320, help="detection resolution (lower = faster)")
    p.add_argument("--mirror", action="store_true", help="mirror the image (selfie view)")
    p.add_argument("--capture-dir", default="captures", help="where training frames are saved")
    p.add_argument("--trips", default="logs/trips.json", help="trip summaries for the History tab")
    p.add_argument("--debug", action="store_true")
    p.add_argument("--listen-only", action="store_true",
                   help="BLE: read ESP32 telemetry only, never write (leaves the ESP32 to its own Pi)")
    return p


def build(args) -> Pipeline:
    """Link + camera source + Pipeline, started. Used by main() and by Tokyo."""
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S")

    cfg = load_config()
    if args.camera_fps:
        cfg.camera.fps = args.camera_fps
    link = make_link(args.esp, port=args.port, ble_name=cfg.ble.device_name, ble_address=cfg.ble.address,
                     listen_only=args.listen_only)
    from drifts.actuators import wrap_link
    link = wrap_link(link, cfg.alert)          # [alert] outputs = "pi": the Pi drives the motors / buzzer
    link.start()

    if args.pose == "imx500":
        from drifts.imx500_pose import DEFAULT_MODEL, Imx500PoseSource
        camera = Imx500PoseSource(args.pose_model or DEFAULT_MODEL, fps=args.pose_fps)
    else:
        if args.video:
            camera = VideoSource(args.video, fps=args.video_fps)
        else:
            camera = Camera(cfg.camera, device=args.camera, use_picamera=not args.no_picamera)
        if getattr(args, "sim_night", "off") != "off":
            from drifts.night import SimNightCamera
            camera = SimNightCamera(camera, mode=args.sim_night, side=args.sim_night_side)
            log.info("Simulated night vision: %s (IR board on the %s)", args.sim_night, args.sim_night_side)
        if args.face == "mesh":
            from drifts.facemesh import FaceMeshSource
            camera = FaceMeshSource(camera=camera, model=args.face_model, ir=args.ir, yaw_sign=args.yaw_sign,
                                    glasses=args.glasses, delegate=args.face_delegate,
                                    engine=args.face_engine)
        elif args.face == "mediapipe":
            from drifts.face_mediapipe import DEFAULT_DMS_DIR, Pi5FaceSource
            camera = Pi5FaceSource(dms_dir=args.dms_dir or DEFAULT_DMS_DIR, profile=args.profile,
                                   camera=camera, ir=args.ir, yaw_sign=args.yaw_sign)
        elif args.pose == "sim":
            from drifts.imx500_pose import SimPoseSource
            camera = SimPoseSource(inner=camera)
    pipe = Pipeline(camera, link, args)
    pipe.session_required = bool(cfg.alert.wait_for_start) and not getattr(args, "no_start_gate", False)
    if hasattr(link, "armed"):
        link.armed = pipe.alerts_armed       # the ESP32's own alert waits for Start Driving too
    pipe.start()
    return pipe


def speak_test(device: str, text: str = "Test") -> tuple:
    """Voice test for the Outputs card: the Whisplay (LCD) speaker says the word. (ok, reason)."""
    import shutil
    if not shutil.which("espeak-ng"):
        return False, "espeak-ng is not installed (sudo apt install espeak-ng)"
    from drifts.startup import _espeak
    wav = _espeak(text)
    if wav is None:
        return False, "espeak-ng could not make the clip"
    return (True, "") if play_wav(wav, device) else (False, f"aplay could not play on {device}")


def play_wav(path: Path, device: str) -> bool:
    import shutil
    import subprocess
    if not path.exists() or not shutil.which("aplay"):
        return False
    try:
        return subprocess.run(["aplay", "-q", "-D", device, str(path)], timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def start_whisplay(pipe: Pipeline, args):
    """The Whisplay screen, fed from /status.json's data (ESP32 link + face). Returns its stop event."""
    if not (getattr(args, "whisplay", False) or getattr(args, "whisplay_sim", False)):
        return None
    try:
        from drifts.ui_model import state_from_live
        from drifts.whisplay_ui import WhisplayUI
        cfg = load_config().whisplay
        hooks = {"calibrate": pipe.recalibrate,               # double press, and the start-up's calibration
                 "session": pipe.set_session}                 # the start menu's Start driving
        if pipe.face_on:
            hooks["frame"] = pipe.frame_for_lcd
        if cfg.voice_commands and cfg.start_menu and pipe.session_required and not args.whisplay_sim:
            from drifts.voice_cmd import CommandListener
            hooks["listener"] = CommandListener(device=cfg.audio_device)   # "Start calibration" / "Start driving"
        ui = WhisplayUI(cfg, sim=args.whisplay_sim, hooks=hooks)
    except Exception as exc:              # no HAT or driver: the dashboard still runs
        log.warning("Whisplay HAT not available (%s): running without the screen", exc)
        return None
    stop = threading.Event()
    pipe.whisplay = True
    pipe.whisplay_ui = ui
    threading.Thread(target=ui.run_thread, args=(lambda: state_from_live(pipe.status()), stop),
                     name="whisplay", daemon=True).start()
    return stop


def serve(pipe: Pipeline, args) -> int:
    link = pipe.link
    server = ThreadingHTTPServer(("0.0.0.0", args.http_port), make_handler(pipe))
    log.info("Dashboard: http://localhost:%d   (from another device: http://<this-ip>:%d)",
             args.http_port, args.http_port)
    log.info("ESP32 link: %s   PERCLOS window %.0f s   EYE every %.0f s%s",
             args.esp, args.window, args.eye_every, "  (sending OFF)" if args.no_eye else "")
    ui_stop = start_whisplay(pipe, args)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("Stopping.")
    finally:
        if ui_stop is not None:
            ui_stop.set()
        pipe.save_trip()
        pipe.stop()
        link.stop()
        server.server_close()
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return serve(build(args), args)


PAGE_FILE = Path(__file__).with_name("dashboard.html")
LOCAL_ADDRS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
VIEWER_FPS, VIEWER_WIDTH, VIEWER_QUALITY = 5.0, 480, 55     # the visitors' stream (--viewers)
FONT_DIR = Path(__file__).with_name("static") / "fonts"
APP_DIR = Path(__file__).with_name("app")     # the phone app (tabs, camera, Garage), served at /app/
APP_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css", ".js": "text/javascript",
             ".png": "image/png", ".webp": "image/webp", ".webmanifest": "application/manifest+json",
             ".json": "application/json", ".md": "text/plain; charset=utf-8",
             # the phone-camera face check (vendored MediaPipe runtime and model)
             ".mjs": "text/javascript", ".wasm": "application/wasm", ".task": "application/octet-stream"}
ICON_DIR = Path(__file__).with_name("static") / "icons"
# "Add to Home Screen": the DRIFTS icon and name, full screen like an app
WEB_MANIFEST = {
    "name": "DRIFTS", "short_name": "DRIFTS", "start_url": "/app/", "display": "standalone",
    "background_color": "#3B0008", "theme_color": "#650E20",
    "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
              {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"}],
}


if __name__ == "__main__":
    raise SystemExit(main())
