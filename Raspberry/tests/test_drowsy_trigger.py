"""Camera-confirmed DROWSY / NOT_DROWSY (drifts/drowsy_trigger.py)."""

import sys

import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from drifts.drowsy_trigger import DrowsyTrigger


def feed(t, states, start=0.0, dt=0.1):
    out, now = [], start
    for st in states:
        c = t.update(now, st)
        if c:
            out.append((round(now, 1), c))
        now += dt
    return out, now


def test_confirms_after_a_short_hold_and_clears_after_alert():
    t = DrowsyTrigger(confirm_s=1.5, repeat_s=10, clear_s=3)
    out, now = feed(t, ["drowsy"] * 20)
    assert out == [(1.5, "DROWSY")]
    out, now = feed(t, ["alert"] * 40, start=now)
    assert [c for _, c in out] == ["NOT_DROWSY"] and not t.active


def test_a_blink_does_not_trigger():
    t = DrowsyTrigger(confirm_s=1.5)
    out, _ = feed(t, (["drowsy"] * 5 + ["alert"] * 5) * 6)
    assert out == []


def test_repeats_while_drowsy_so_the_20_s_alert_cap_cannot_lapse():
    t = DrowsyTrigger(confirm_s=1.5, repeat_s=10)
    out, _ = feed(t, ["drowsy"] * 260)                      # 26 s
    assert [c for _, c in out] == ["DROWSY"] * 3            # at 1.5, 11.5, 21.5 s


def test_no_face_neither_triggers_nor_clears():
    t = DrowsyTrigger(confirm_s=1.0, clear_s=2)
    feed(t, ["drowsy"] * 15)
    out, _ = feed(t, ["no_face"] * 50, start=2.0)
    assert out == [] and t.active                          # stays "sent" until the driver is seen alert


def test_head_down_alerts_at_once():
    from drifts.drowsy_trigger import DrowsyTrigger, HeadDown
    hd, tr = HeadDown(), DrowsyTrigger()
    assert not hd.update(0.0, True, 40.0)                 # just dropped
    assert hd.update(0.6, True, 42.0)                     # held 0.5 s: down
    assert tr.update(0.6, "drowsy", urgent=True) == "DROWSY"   # no 1.5 s confirm
    assert not hd.update(1.0, True, 10.0)                 # head back up


def test_head_down_glances_and_nods_below_the_limit_do_not_count():
    from drifts.drowsy_trigger import HeadDown
    hd = HeadDown()
    assert not hd.update(0.0, True, 30.0) and not hd.update(5.0, True, 30.0)   # looking at the dash
    hd.update(6.0, True, 40.0)
    assert not hd.update(6.3, True, 10.0)                  # a quick dip, back within 0.5 s


def test_face_lost_while_the_head_drops_counts_for_a_while():
    from drifts.drowsy_trigger import HeadDown
    hd = HeadDown(lost_s=10.0)
    hd.update(0.0, True, 28.0)                             # going down...
    assert hd.update(0.2, False, None)                     # ...and the face is gone: head down
    assert hd.update(9.0, False, None)
    assert not hd.update(10.5, False, None)                # 10 s: treated as out of view
    hd2 = HeadDown()
    hd2.update(0.0, True, 2.0)                             # looking ahead, then lost: not head down
    assert not hd2.update(0.2, False, None)


def test_default_sensitivity_is_low():
    t = DrowsyTrigger()
    assert t.level == "low" and (t.confirm_s, t.clear_s) == (2.5, 1.5)


def test_sensitivity_levels_change_confirm_and_clear():
    t = DrowsyTrigger()
    t.set_sensitivity("high")
    assert t.level == "high"
    t.set_sensitivity("low")
    assert (t.confirm_s, t.clear_s) == (2.5, 1.5)
    assert t.update(0.0, "drowsy") is None
    assert t.update(2.0, "drowsy") is None           # high would have alerted at 1.5 s
    assert t.update(2.6, "drowsy") == "DROWSY"
    assert t.update(3.0, "alert") is None
    assert t.update(4.6, "alert") == "NOT_DROWSY"    # clears after 1.5 s
    with pytest.raises(ValueError):
        t.set_sensitivity("max")


def test_head_down_ignores_low_sensitivity_wait():
    t = DrowsyTrigger()
    t.set_sensitivity("low")
    assert t.update(0.0, "drowsy", urgent=True) == "DROWSY"
