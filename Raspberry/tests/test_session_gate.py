"""Start Driving gate ([alert] wait_for_start) and the G29 rig's 30 % share of the Pi's score.

No drowsy alert until the phone app's Start Driving (POST /session?on=1); the LCD says
"Hit Start Driving on the app" until then. In rig mode without the driving module, the Pi's
score is 0.7 x face + 0.3 x the G29 driving score.
"""

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from drifts.config import AlertConfig
from drifts.ui_model import NORMAL, CAUTION, pi_score, rig_fresh, state_from_live
from drifts.whisplay_ui import SimBoard, WhisplayUI
from drifts.config import WhisplayConfig
from test_privacy import make
from test_viewers import post, serve


def test_wait_for_start_is_on_by_default():
    assert AlertConfig().wait_for_start is True


def test_alerts_wait_for_start_driving(tmp_path):
    p = make(tmp_path)
    p.session_required = True
    assert not p.alerts_armed()
    p.set_session(True)
    assert p.alerts_armed() and p.driving_since is not None
    p.set_session(False)
    assert not p.alerts_armed()
    p.session_required = False               # the gate off: alerts whenever the camera runs
    assert p.alerts_armed()


def test_arriving_stops_a_running_alert(tmp_path):
    p = make(tmp_path)
    sent = []
    p.link.send_command = sent.append
    p.session_required = True
    p.set_session(True)
    p.drowsy_trigger.update(0.0, "drowsy")
    assert p.drowsy_trigger.update(5.0, "drowsy") == "DROWSY" and p.drowsy_trigger.active
    p.drowsy_trigger.set_sensitivity("high")
    p.set_session(False)
    assert sent == ["NOT_DROWSY"] and not p.drowsy_trigger.active
    assert p.drowsy_trigger.level == "high"          # the reset keeps the sensitivity


def test_session_endpoint(tmp_path):
    p = make(tmp_path)
    p.session_required = True
    srv, base = serve(p)
    try:
        st = json.loads(urllib.request.urlopen(base + "/status.json").read())
        assert st["session"] == {"driving": False, "required": True, "since": None, "by": "app"}
        assert post(base + "/session?on=1") == 200
        st = json.loads(urllib.request.urlopen(base + "/status.json").read())
        assert st["session"]["driving"] is True
        assert post(base + "/session?on=yes") == 400
        assert post(base + "/session?on=0") == 200
    finally:
        srv.shutdown()
    assert p.driving is False


def _live(eye_score, session=None, drive_mode=None):
    return {"esp": {"link": "disconnected"}, "eye": {"score": eye_score, "state": "open"},
            "pose": {}, "face": None, "session": session, "drive_mode": drive_mode}


def test_lcd_waits_for_start_driving():
    st = state_from_live(_live(40, {"driving": False, "required": True}))
    assert st.session is False and st.band == NORMAL and not st.alert     # no alert level parked
    ui = WhisplayUI(WhisplayConfig(voice=False), board=SimBoard(), sim=True)
    assert ui.view(st, booted=True, now=100.0) == "start"
    st = state_from_live(_live(40, {"driving": True, "required": True}))
    assert st.session is True and st.band != NORMAL
    assert ui.view(st, booted=True, now=100.0) == "score"
    st = state_from_live(_live(40, {"driving": False, "required": False}))
    assert st.session is None                                    # no gate: as before


def test_rig_driving_is_30_percent_of_the_pi_score():
    rig = lambda score, age=0.5: {"mode": "rig", "score": score, "age_s": age}
    assert pi_score(100, rig(100)) == 100
    assert pi_score(100, rig(0)) == 70            # the worst driving takes 30 points, no more
    assert pi_score(0, rig(100)) == 30
    assert pi_score(80, rig(50)) == 0.7 * 80 + 0.3 * 50
    assert pi_score(80, rig(0, age=9)) == 80      # stale rig score: the face alone
    assert pi_score(80, {"mode": "car", "score": 0, "age_s": 0}) == 80
    assert pi_score(None, rig(0)) is None
    assert rig_fresh(rig(42)) == 42


def test_bad_driving_alone_never_reaches_caution():
    # Alert face + the worst rig driving = 70: still NORMAL. Driving lowers the score but
    # cannot raise an alert by itself.
    st = state_from_live(_live(100, drive_mode={"mode": "rig", "score": 0, "age_s": 0.3}))
    assert st.score == 70 and st.band == NORMAL and st.driving == 0
    st = state_from_live(_live(80, drive_mode={"mode": "rig", "score": 20, "age_s": 0.3}))
    assert st.score == 62 and st.band == CAUTION
