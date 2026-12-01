"""Light / dark LCD screens: the button's long press, the phone app (POST /lcd_theme), remembered."""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

import drifts.whisplay_ui as wu
from drifts.config import WhisplayConfig
from drifts.ui_model import state_from_status
from drifts.whisplay_ui import H, W, SimBoard, WhisplayUI, render


@pytest.fixture(autouse=True)
def back_to_dark():
    yield
    wu.apply_theme("dark")


def st():
    return state_from_status({"score": 90, "lvl": "OK", "obd": "polling"}, linked=True)


def test_light_screens_render_light():
    wu.apply_theme("dark")
    dark = render(st(), 0, "score")
    wu.apply_theme("light")
    light = render(st(), 0, "score")
    assert sum(dark.getpixel((6, 270))) < 60 and sum(light.getpixel((6, 270))) > 600      # the background
    assert dark.getpixel((120, 8)) == light.getpixel((120, 8))                           # same maroon bar
    assert wu.apply_theme("nonsense") == "dark"


def test_long_press_toggles_and_is_remembered(tmp_path):
    state = tmp_path / "whisplay_state.json"
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True, state_path=state)
    assert ui.theme == "dark" and ui.actions["long"] == "theme"
    assert ui.do("theme", st(), 1.0) == "theme light" and wu.THEME == "light"
    assert ui.banner == "Light screen"
    ui.set_brightness(50, 2.0)                                     # both kept in the same file
    assert json.loads(state.read_text()) == {"theme": "light", "brightness": 50}
    again = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True, state_path=state)
    assert again.theme == "light" and again.brightness == 50       # after a restart
    assert again.do("theme", st(), 3.0) == "theme dark"


def test_config_default_light():
    ui = WhisplayUI(WhisplayConfig(enabled=True, theme="light"), board=SimBoard(), sim=True)
    assert ui.theme == "light"


def test_phone_app_route(tmp_path):
    from test_privacy import make
    from test_viewers import post, serve
    p = make(tmp_path)
    srv, base = serve(p)
    try:
        assert post(base + "/lcd_theme?mode=light") == 409          # no LCD
        p.whisplay_ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
        r = urllib.request.urlopen(urllib.request.Request(base + "/lcd_theme?mode=light", method="POST"))
        assert json.loads(r.read()) == {"theme": "light"}
        st_ = json.loads(urllib.request.urlopen(base + "/status.json").read())
        assert st_["lcd_theme"] == "light"
        assert post(base + "/lcd_theme?mode=toggle") == 200 and p.whisplay_ui.theme == "dark"
        assert post(base + "/lcd_theme?mode=blue") == 400
    finally:
        srv.shutdown()


def test_long_press_during_an_alert_repeats_instead():
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
    alert = state_from_status({"score": 30, "lvl": "LOW", "alert": True, "obd": "polling"}, linked=True)
    assert alert.tier >= 1
    ui.speaker.last = "LEVEL3"
    ui.handle("long", alert, 1.0)
    assert ui.theme == "dark" and ui.presses[-1][2].startswith("repeat")
    ui.handle("long", st(), 2.0)                                     # no alert: switches
    assert ui.theme == "light"
