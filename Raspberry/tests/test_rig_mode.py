"""Rig mode: the app's G29 driving score reaches the ESP32 over the existing UART (RIG:<n>).

CAR mode is the default; /drive is refused until /rig?on=1.
"""

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import drifts.live as live
from drifts.live import build_parser
from test_privacy import make
from test_viewers import post, serve


def _rig_pipe(tmp_path):
    p = make(tmp_path)
    sent = []
    p.link.send_command = sent.append
    return p, sent


def test_car_mode_is_default(tmp_path):
    p, sent = _rig_pipe(tmp_path)
    assert p.rig_status()["mode"] == "car"
    assert p.rig_drive(40, None) is False and sent == []       # nothing relayed in car mode


def test_rig_mode_relays_score_and_events(tmp_path):
    p, sent = _rig_pipe(tmp_path)
    srv, base = serve(p)
    try:
        assert post(base + "/drive?score=40") == 409            # car mode: refused
        assert post(base + "/rig?on=1") == 200
        assert post(base + "/drive?score=35") == 200
        assert post(base + "/drive?evt=swerve") == 200
        assert post(base + "/drive?score=35&evt=BRAKE") == 200
        st = json.loads(urllib.request.urlopen(base + "/status.json").read())
        assert st["drive_mode"]["mode"] == "rig" and st["drive_mode"]["score"] == 35
        assert [e["type"] for e in st["drive_mode"]["events"]] == ["SWERVE", "BRAKE"]
        assert post(base + "/rig?on=0") == 200
        assert post(base + "/drive?score=10") == 409
    finally:
        srv.shutdown()
    assert sent == ["RIG ON", "RIG:35", "EVT:SWERVE", "RIG:35", "EVT:BRAKE", "RIG OFF"]
    assert p.rig_status()["mode"] == "car" and p.rig_status()["score"] is None


def test_bad_drive_values_rejected(tmp_path):
    p, sent = _rig_pipe(tmp_path)
    p.set_rig_mode(True)
    srv, base = serve(p)
    try:
        for q in ("", "?score=101", "?score=-1", "?score=4.5", "?evt=CRASH", "?score=abc"):
            assert post(base + "/drive" + q) == 400, q
        assert post(base + "/rig?on=yes") == 400
    finally:
        srv.shutdown()
    assert sent == ["RIG ON"]


def test_rig_on_reasserted(tmp_path, monkeypatch):
    p, sent = _rig_pipe(tmp_path)
    t = [1000.0]
    monkeypatch.setattr(live.time, "time", lambda: t[0])
    p.set_rig_mode(True)
    p.rig_drive(80, None)
    t[0] += live.RIG_REASSERT_S
    p.rig_drive(70, None)
    assert sent == ["RIG ON", "RIG:80", "RIG ON", "RIG:70"]      # an ESP32 that restarted rejoins


def test_presenter_can_control_under_viewers(tmp_path, monkeypatch):
    p, sent = _rig_pipe(tmp_path)
    p.args.viewers, p.args.max_viewers, p.args.no_video_for_viewers = True, 20, False
    monkeypatch.setattr(live, "LOCAL_ADDRS", ())                # 127.0.0.1 now counts as a visitor
    p.args.presenter = None
    srv, base = serve(p)
    try:
        assert post(base + "/rig?on=1") == 403                  # visitors cannot switch modes
        p.args.presenter = ["127.0.0.1"]                        # ... the presenter laptop can
        assert post(base + "/rig?on=1") == 200
        assert post(base + "/drive?score=50") == 200
    finally:
        srv.shutdown()
    assert sent == ["RIG ON", "RIG:50"]


def test_presenter_flag():
    a = build_parser().parse_args(["--viewers", "--presenter", "10.0.0.231", "--presenter", "10.0.0.5"])
    assert a.presenter == ["10.0.0.231", "10.0.0.5"]
    assert build_parser().parse_args([]).presenter is None


def test_output_tests_three_seconds(tmp_path, monkeypatch):
    p, sent = _rig_pipe(tmp_path)
    monkeypatch.setattr(live, "speak_test", lambda dev, text="Test": (True, ""))
    srv, base = serve(p)
    try:
        assert post(base + "/test?what=buzzer&ms=3000") == 200
        assert post(base + "/test?what=vibration&ms=3000") == 200
        assert post(base + "/test?what=buzzer&ms=99999") == 200          # clamped to 5 s
        assert post(base + "/test?what=buzzer") == 200                   # phone Settings: 2 s as before
        r = urllib.request.urlopen(urllib.request.Request(base + "/voice_test", method="POST"))
        assert json.loads(r.read()) == {"ok": True, "why": ""}
    finally:
        srv.shutdown()
    assert sent == ["TEST:0:3000", "TEST:3000:0", "TEST:0:5000", "TEST:0:2000"]
