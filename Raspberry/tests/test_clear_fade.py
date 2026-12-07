"""Fast recovery of the eye score (the LCD's number) once the driver shows no sign of fatigue."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from drifts.eyes import ClearFade


def test_history_fades_after_three_clear_seconds():
    cf = ClearFade()
    raw = 67                                       # PERCLOS 0.33: 20 s closed in the last minute
    seen = {t: ClearFade.apply(raw, cf.update(float(t), True)) for t in range(0, 17)}
    assert seen[0] == seen[3] == 67                # 3 s to be sure the driver is really back
    assert 67 < seen[9] < 100
    assert seen[15] == 100                         # about 15 s, not a minute


def test_any_sign_resets_it():
    cf = ClearFade()
    for t in range(0, 10):
        cf.update(float(t), True)
    assert cf.update(10.0, False) == 1.0           # eyes closed again: the full penalty
    assert cf.clear_for(10.0) == 0.0
    assert cf.update(11.0, True) == 1.0            # and the 3 s start over


def test_no_score_stays_none():
    assert ClearFade.apply(None, 0.5) is None
