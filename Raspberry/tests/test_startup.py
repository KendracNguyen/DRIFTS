"""The LCD's start-up after the welcome screen: the face check and the calibration
(drifts/startup.py, and its place in WhisplayUI / drifts.live). The spoken
"Who's driving?" step was removed: the driver's name is set in the phone app."""

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pytest

from drifts import drivers as dv
from drifts.config import WhisplayConfig, load_config
from drifts.startup import FACE_OK_S, StartupFlow, face_hint
from drifts.ui_model import state_from_status
from drifts.whisplay_ui import H, VIEWS, W, SimBoard, Speaker, WhisplayUI, render


def st(**kw):
    return state_from_status({"score": 90, "lvl": "OK", "obd": "polling"}, linked=True, **kw)


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    for n in ("kendra", "trevor"):
        (d / f"{n}.json").write_text('{"name": "%s"}' % n)
    monkeypatch.setattr(dv, "PROFILE_DIR", d)
    return d


def face_points(cx, cy, size, w=640, h=480):
    """A fake 478-point face: a box centred at (cx, cy) (0-1, as on the mirrored LCD), size = height 0-1."""
    x = w - cx * w                                        # stored unmirrored
    half = size * h / 2
    return [(x - half * 0.75, cy * h - half), (x + half * 0.75, cy * h + half)] * 239


# ---------------------------------------------------------------- face position hints
def test_face_hints():
    assert face_hint(None, 640, 480) == (False, "Look at the camera")
    assert face_hint(face_points(0.5, 0.5, 0.45), 640, 480) == (True, "Face in frame")
    assert face_hint(face_points(0.5, 0.5, 0.12), 640, 480)[1] == "Come closer"
    assert face_hint(face_points(0.5, 0.5, 0.9), 640, 480)[1] == "Move back a little"
    assert face_hint(face_points(0.25, 0.5, 0.45), 640, 480)[1] == "Move right"     # drawn on the left
    assert face_hint(face_points(0.75, 0.5, 0.45), 640, 480)[1] == "Move left"
    assert face_hint(face_points(0.5, 0.25, 0.45), 640, 480)[1] == "Move down a little"


# ---------------------------------------------------------------- the flow
def make_flow(frame=None, **kw):
    calibrated = []
    sp = Speaker(sim=True)
    flow = StartupFlow(sp, frame=frame, calibrate=lambda: calibrated.append(1), **kw)
    return flow, sp, calibrated


def run(flow, s, t0, t1, step=0.1, until=None):
    t = t0
    while t <= t1:
        flow.tick(s, t)
        if until and flow.phase == until:
            return t
        t = round(t + step, 3)
    return t


def test_face_check_then_calibration_no_name_step():
    frame = (np.zeros((480, 640, 3), np.uint8), face_points(0.5, 0.5, 0.45))
    flow, sp, calibrated = make_flow(frame=lambda: frame)
    flow.begin(0.0)
    assert flow.phase == "face" and [n for _, n in sp.played] == ["FACE"]     # no "Who's driving?"
    t = run(flow, st(), 0.1, 0.1 + FACE_OK_S + 0.4, until="calib")   # face in the oval long enough -> calibrate
    assert calibrated == [1] and flow.phase == "calib" and flow.view() == "face"
    run(flow, st(calibrating="quick", calib_progress=0.5), t + 0.1, t + 0.5)
    assert flow.phase == "calib" and flow.face["progress"] == 0.5
    run(flow, st(calibrated=True), t + 0.6, t + 1.6)           # calibration finished -> normal screens
    assert flow.phase == "done" and not flow.active
    assert not flow.button("long", t + 2)                       # the button is never taken by the start-up


def test_no_camera_goes_straight_to_calibration():
    flow, sp, calibrated = make_flow(frame=None)
    flow.begin(0.0)
    assert calibrated == [1] and flow.phase == "calib" and sp.played == []


# ---------------------------------------------------------------- on the LCD
def test_lcd_runs_the_face_check_after_the_welcome():
    frame = (np.zeros((480, 640, 3), np.uint8), face_points(0.5, 0.5, 0.45))
    hooks = {"frame": lambda: frame, "calibrate": lambda: None}
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True, hooks=hooks)
    ui.tick(st(), 0.0)
    assert ui.view(st(), False, 0.1) == "welcome"
    ui.tick(st(), 4.1)                                          # welcome over: straight to the face check
    assert ui.startup.phase == "face" and ui.view(st(), True, 4.1) == "face"
    assert ui.board.frame.size == (W, H)
    assert "select" not in VIEWS
    off = WhisplayUI(WhisplayConfig(enabled=True, face_check=False), board=SimBoard(), sim=True, hooks=hooks)
    assert off.startup is None                                  # turned off in config.toml


def test_face_screen_renders():
    img = np.full((480, 640, 3), 90, np.uint8)
    for f in ({"img": img, "ok": True, "hint": "Face in frame"}, {"img": None, "hint": "Starting the camera"},
              {"img": img, "calibrating": True, "progress": 0.4}):
        assert render(st(), 0, "face", ctx={"face": f}).size == (W, H)


def test_old_config_keys_still_load(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("[whisplay]\nselect_driver = true\nselect_timeout_s = 15.0\nface_check = true\n")
    assert load_config(p).whisplay.face_check is True           # retired keys are ignored, not an error


# ---------------------------------------------------------------- the dashboard's side
def test_drivers_list_and_name_routes_gone(profiles, tmp_path):
    from drifts.live import make_handler
    from test_privacy import make
    p = make(tmp_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(p))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        d = json.loads(urllib.request.urlopen(f"{base}/drivers.json").read())
        assert d["drivers"] == [{"name": "kendra"}, {"name": "trevor"}]
        for path in ("/name/record?name=kendra", "/name/play?name=kendra", "/name/delete?name=kendra"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(urllib.request.Request(base + path, method="POST"))
            assert e.value.code == 400, path
    finally:
        srv.shutdown()
    assert "name_recordings" not in p.privacy()


def test_status_face_fit_for_the_app_calibration(tmp_path):
    from test_privacy import make
    p = make(tmp_path)
    if not p.face_on:
        assert p.face_fit() is None
        return
    p.camera.last_frame = np.zeros((480, 640, 3), np.uint8)
    p.camera.landmarks = face_points(0.5, 0.5, 0.45)
    assert p.face_fit() == {"ok": True, "hint": "Face in frame", "mirror": bool(p.args.mirror)}
    p.camera.landmarks = face_points(0.25, 0.5, 0.45)
    assert p.face_fit()["ok"] is False and p.face_fit()["hint"] == "Move right"
    p.camera.landmarks = None
    assert p.face_fit()["hint"] == "Look at the camera"
    assert "face_fit" in p.status()
