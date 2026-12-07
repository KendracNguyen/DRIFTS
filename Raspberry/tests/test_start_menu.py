"""The LCD's start menu: "Start calibration" / "Start driving" by voice, button, phone app,
or by itself after 30 s with no answer (drifts/whisplay_ui.py, drifts/voice_cmd.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from drifts.config import WhisplayConfig
from drifts.ui_model import state_from_live
from drifts.voice_cmd import FakeListener, match_command
from drifts.whisplay_ui import BOOT_S, H, W, SimBoard, WhisplayUI, render
from test_privacy import make


def _live(driving, required=True):
    return {"esp": {"link": "disconnected"}, "eye": {"score": 90, "state": "open"}, "pose": {},
            "face": None, "session": {"driving": driving, "required": required}}


class Drive:
    """Stands in for the pipeline: the session hook and the calibration."""

    def __init__(self):
        self.driving, self.by, self.calibrations = False, None, 0

    def session(self, on, by="app"):
        self.driving, self.by = on, by

    def calibrate(self):
        self.calibrations += 1

    def st(self):
        return state_from_live(_live(self.driving))


def ui_with(drive, listener=None, **cfg):
    cfg = WhisplayConfig(**{"voice": True, "face_check": True, **cfg})
    hooks = {"session": drive.session, "calibrate": drive.calibrate}
    if listener is not None:
        hooks["listener"] = listener
    return WhisplayUI(cfg, board=SimBoard(), sim=True, hooks=hooks, state_path=None)


def run(ui, drive, t0, t1, step=0.1):
    t = t0
    while t < t1:
        ui.tick(drive.st(), t)
        t += step
    return t


def booted(ui, drive, extra=0.5):
    return run(ui, drive, 0.0, BOOT_S + extra)


# ---------------------------------------------------------------- words
def test_match_command():
    words = lambda *ws: {"result": [{"word": w, "conf": 0.9} for w in ws], "text": " ".join(ws)}
    assert match_command(words("start", "calibration")) == "calibrate"
    assert match_command(words("start", "driving")) == "drive"
    assert match_command(words("drive")) == "drive"
    assert match_command(words("repeat")) == "repeat"
    assert match_command(words("say", "again")) == "repeat"
    assert match_command(words("start")) is None                       # half a phrase: ask again
    assert match_command(words("start", "driving", "calibration")) is None   # both: not sure
    assert match_command({"result": [{"word": "driving", "conf": 0.3}]}) is None   # mumbled
    assert match_command({"text": "start driving"}) == "drive"         # no word confidences
    assert match_command({}) is None


# ---------------------------------------------------------------- the menu
def test_menu_after_welcome_with_spoken_prompt_and_listening():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    t = booted(ui, d)
    assert ui.menu_on and ui.view(d.st(), True, t) == "start"
    assert [n for _, n in ui.speaker.played] == ["WELCOME", "START_MENU"]
    assert li.listening
    assert ui.startup.phase == "done"                   # no face check unless calibration is chosen
    assert ui.context(t)["menu"]["listening"] is True


def test_say_start_driving():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    t = booted(ui, d)
    li.say("drive")
    run(ui, d, t, t + 0.3)
    assert d.driving and d.by == "voice"
    assert not ui.menu_on and li.unloaded               # the model's memory is freed
    assert ui.speaker.played[-1][1] == "READY"
    assert ui.view(d.st(), True, t + 0.3) == "score"
    assert ui.startup.phase == "done"                   # and no face check afterwards


def test_say_start_calibration_then_driving_starts():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    ui.startup.frame_fn = None                          # no camera picture: straight to "Look at the road"
    t = booted(ui, d)
    li.say("calibrate")
    t = run(ui, d, t, t + 0.3)
    assert d.calibrations == 1 and not d.driving        # alerts wait for the calibration
    assert ui.startup.active and not ui.menu_on
    t = run(ui, d, t, t + 16)                           # calibration ends (or times out)
    assert d.driving and d.by == "voice"
    assert ui.speaker.played[-1][1] == "READY"


def test_repeat_says_the_options_again():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    t = booted(ui, d)
    li.say("repeat")
    run(ui, d, t, t + 0.3)
    assert [n for _, n in ui.speaker.played].count("START_MENU") == 2
    assert ui.menu_on and not d.driving


def test_no_answer_starts_driving_after_30_s():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    t = booted(ui, d)
    t = run(ui, d, t, t + 8)                            # the prompt (~5 s) ends, the countdown runs
    left = ui.context(t)["menu"]["auto_left"]
    assert left is not None and 20 < left <= 30
    assert not d.driving
    run(ui, d, t, t + 31)
    assert d.driving and d.by == "auto"
    assert ui.speaker.played[-1][1] == "AUTO_DRIVE"


def test_auto_start_can_be_turned_off():
    d = Drive()
    ui = ui_with(d, start_menu_auto_s=0)
    t = booted(ui, d)
    run(ui, d, t, t + 60)
    assert ui.menu_on and not d.driving


def test_button_press_drives_and_long_press_calibrates():
    d = Drive()
    ui = ui_with(d)
    t = booted(ui, d)
    ui.handle("short", d.st(), t)
    assert d.driving and d.by == "button"

    d2 = Drive()
    ui2 = ui_with(d2)
    t = booted(ui2, d2)
    ui2.handle("long", d2.st(), t)
    assert ui2.startup.active and not d2.driving        # calibrating first (no camera here: no face check)


def test_phone_app_start_closes_the_menu():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    t = booted(ui, d)
    d.session(True, "app")                              # Start Driving tapped in the app
    run(ui, d, t, t + 0.3)
    assert not ui.menu_on and li.unloaded
    assert ui.speaker.played[-1][1] == "START_MENU"     # the Pi doesn't announce the app's drive


def test_after_arriving_the_menu_returns_quietly():
    d, li = Drive(), FakeListener()
    ui = ui_with(d, li)
    t = booted(ui, d)
    li.say("drive")
    t = run(ui, d, t, t + 0.3)
    n = len(ui.speaker.played)
    d.session(False, "app")                             # I have arrived
    t = run(ui, d, t, t + 40)
    assert ui.menu_on and li.listening
    assert len(ui.speaker.played) == n                  # no spoken prompt
    assert ui.context(t)["menu"]["auto_left"] is None and not d.driving   # no auto start


def test_without_the_session_gate_the_old_start_up_runs():
    d = Drive()
    ui = ui_with(d)
    st = state_from_live(_live(False, required=False))
    t = 0.0
    while t < BOOT_S + 0.5:
        ui.tick(st, t)
        t += 0.1
    assert not ui.menu_on and ui.startup.active          # face check straight away, as before


def test_menu_off_in_config_shows_the_plain_start_screen():
    d = Drive()
    ui = ui_with(d, start_menu=False)
    t = booted(ui, d)
    assert not ui.menu_on and ui.context(t)["menu"] is None
    assert ui.startup.active                             # the old start-up: calibration straight away
    t = run(ui, d, t, t + 16)
    assert ui.view(d.st(), True, t) == "start" and not d.driving


def test_menu_screens_render_both_ways():
    d, li = Drive(), FakeListener()
    st = d.st()
    ctx = {"menu": {"auto_left": 23, "listening": True, "first": True}}
    assert render(st, 0, "start", True, None, ctx).size == (W, H)
    land = render(st, 0, "start", True, None, dict(ctx, landscape=True))
    assert land.size == (H, W)


def test_session_by_in_status(tmp_path):
    p = make(tmp_path)
    p.session_required = True
    p.set_session(True, "voice")
    assert p.session_status()["by"] == "voice" and p.driving
    p.set_session(True, "app")                         # already driving: who started it stays
    assert p.session_status()["by"] == "voice"
    p.set_session(False)
    assert p.session_status()["by"] == "app"


def test_say_once_per_minute():
    d = Drive()
    ui = ui_with(d)
    assert ui.say("LEVEL1", 100.0) is True
    assert ui.say("LEVEL1", 130.0) is False            # the app and the screen both asked: said once
    assert ui.say("LEVEL1", 161.0) is True
    assert ui.say("NOPE", 200.0) is False


def test_say_endpoint(tmp_path):
    import json
    from test_viewers import post, serve
    p = make(tmp_path)
    srv, base = serve(p)
    try:
        assert post(base + "/say?name=LEVEL1") == 409   # no LCD speaker
        d = Drive()
        p.whisplay_ui = ui_with(d)
        assert post(base + "/say?name=LEVEL1") == 200
        assert post(base + "/say?name=rm") == 400
        assert p.whisplay_ui.speaker.played[-1][1] == "LEVEL1"
    finally:
        srv.shutdown()
