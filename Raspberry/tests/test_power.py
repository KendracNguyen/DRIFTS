"""The phone app's power button: POST /power?action=off, and "power" in /status.json."""

import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import drifts.whisplay_ui as wu
from drifts.config import WhisplayConfig
from drifts.whisplay_ui import SimBoard, WhisplayUI


def status(base):
    return json.loads(urllib.request.urlopen(base + "/status.json").read())


def test_power_off_without_lcd(tmp_path, monkeypatch):
    from test_privacy import make
    from test_viewers import post, serve
    calls = []
    monkeypatch.setattr(wu, "power_off", lambda: calls.append(1))
    monkeypatch.setattr(wu, "SHUTDOWN_S", 0.05)
    p = make(tmp_path)
    srv, base = serve(p)
    try:
        assert status(base)["power"] in ("on", "booting")
        assert post(base + "/power?action=reboot") == 400
        assert post(base + "/power?action=off") == 200
        assert status(base)["power"] == "stopping"
        time.sleep(0.3)
        assert calls == [1]
    finally:
        srv.shutdown()


def test_power_off_refused_when_not_allowed_comes_back_on(tmp_path, monkeypatch):
    from test_privacy import make
    monkeypatch.setattr(wu, "power_off", lambda: "sudo: a password is required")
    monkeypatch.setattr(wu, "SHUTDOWN_S", 0.05)
    p = make(tmp_path)
    assert p.request_power_off() is None and p.power_state() == "stopping"
    time.sleep(0.3)
    assert p.power_state() != "stopping"


def test_power_off_goes_through_the_lcd(tmp_path):
    from test_privacy import make
    p = make(tmp_path)
    p.whisplay_ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
    assert p.request_power_off() is None
    assert p.whisplay_ui.shutdown_at is not None and p.power_state() == "stopping"


def test_booting_until_the_camera_has_a_frame(tmp_path):
    from test_privacy import make
    p = make(tmp_path)
    p.face_on, p.frame_id = True, 0
    assert p.power_state() == "booting"
    p.frame_id = 1
    assert p.power_state() == "on"
