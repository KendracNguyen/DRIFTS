"""Pi alert outputs (drifts/actuators.py): patterns, commands, safety, the link wrapper."""

import time

import pytest

from drifts.actuators import ActuatorLink, FakePins, PiActuators, wrap_link
from drifts.config import AlertConfig


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(**kw):
    cfg = AlertConfig(outputs="pi", **kw)
    clock, pins = Clock(), FakePins()
    return PiActuators(cfg, pins=pins, clock=clock, state_file=None), pins, clock


def test_boot_state_is_off():
    out, pins, _ = make()
    assert pins.level == {12: 0, 13: 1}          # motor LOW, LOW-trigger buzzer HIGH = quiet
    p = out.apply()
    assert (p.motor, p.buzzer) == (False, False)


def test_drowsy_follows_the_esp32_patterns():
    out, pins, clock = make()
    out.handle("DROWSY")
    expect = {0.0: (True, True), 0.4: (True, True), 0.6: (False, True), 0.85: (True, True),
              1.2: (True, False), 1.5: (False, False), 2.05: (True, True)}
    for dt, (motor, buzzer) in expect.items():
        p = out.plan(clock.t + dt)
        assert (p.motor, p.buzzer) == (motor, buzzer), dt
    out.apply()
    assert pins.level[12] == 1 and pins.level[13] == 0      # active-low buzzer sounds on LOW


def test_not_drowsy_and_stop_end_the_alert():
    out, pins, clock = make()
    out.handle("DROWSY")
    out.handle("NOT_DROWSY")
    assert out.apply().motor is False and pins.level == {12: 0, 13: 1}
    out.handle("TEST:3000:3000")
    out.handle("STOP")
    assert out.apply() == out.plan() and not out.plan().motor and not out.plan().buzzer


def test_alert_never_latches():
    out, _, clock = make(max_alert_s=20.0)
    out.handle("DROWSY")
    clock.t += 19.9
    assert out.snapshot()["alert"]
    clock.t += 0.2
    assert not out.snapshot()["alert"]
    assert out.plan().motor is False and out.plan().buzzer is False


def test_repeated_drowsy_keeps_the_pattern_phase():
    out, _, clock = make()
    out.handle("DROWSY")
    clock.t += 10.2                               # the camera repeats DROWSY every 10 s
    out.handle("DROWSY")
    assert out.plan().motor is False              # 10.2 s in = 0.6 s into a 0.8 s cycle: motor gap
    clock.t += 15.0
    assert out.snapshot()["alert"]                # extended 20 s from the repeat


def test_test_command_runs_each_output_for_its_time():
    out, _, clock = make()
    assert out.handle("TEST:2000:0")
    assert out.plan(clock.t + 1.9).motor and not out.plan(clock.t + 1.9).buzzer
    assert not out.plan(clock.t + 2.1).motor
    out.handle("test:0:500:DC")
    assert out.plan(clock.t + 0.4).buzzer and not out.plan(clock.t + 0.6).buzzer
    out.handle("TEST:999999:0")                    # capped at 20 s
    assert not out.plan(clock.t + 20.1).motor


def test_beep_is_one_second_and_ignored_while_busy():
    out, _, clock = make()
    out.handle("BEEP")
    assert out.plan(clock.t + 0.9).buzzer and not out.plan(clock.t + 1.1).buzzer
    out.handle("TEST:3000:0")
    clock.t += 1.5
    out.handle("BEEP")
    assert out.beep_until < clock.t               # ignored: a test is running


def test_other_commands_are_not_outputs():
    out, pins, _ = make()
    n = pins.writes
    for cmd in ("PING", "EYE:80", "RIG ON", "RIG:55", "EVT:SWERVE"):
        assert out.handle(cmd) is False
    assert pins.writes == n


def test_pins_written_only_on_change():
    out, pins, clock = make()
    out.apply()
    n = pins.writes
    for _ in range(10):
        out.apply()
    assert pins.writes == n


@pytest.mark.parametrize("kind,on_level,off_level", [("active_low", 0, 1), ("active_high", 1, 0)])
def test_buzzer_kinds(kind, on_level, off_level):
    out, pins, _ = make(buzzer_kind=kind)
    out.handle("TEST:0:1000")
    assert pins.level[13] == on_level
    out.handle("STOP")
    assert pins.level[13] == off_level


def test_piezo_gets_a_tone_and_motor_duty_uses_pwm():
    out, pins, _ = make(buzzer_kind="piezo", piezo_hz=4000, motor_duty=60)
    out.handle("TEST:1000:1000")
    assert pins.pwm[13] == (4000, 50) and pins.pwm[12] == (200, 60)
    out.handle("STOP")
    assert pins.pwm == {} and pins.level[12] == 0 and pins.level[13] == 0


def test_bad_buzzer_kind_and_outputs_rejected():
    with pytest.raises(ValueError):
        make(buzzer_kind="loud")
    with pytest.raises(ValueError):
        AlertConfig(outputs="both")


def test_esp_alert_drives_the_outputs():
    out, _, clock = make()
    out.set_esp_alert(True)
    assert out.plan().motor and out.plan().buzzer
    out.set_esp_alert(False)
    assert not out.plan().motor


def test_stop_turns_everything_off():
    out, pins, _ = make()
    out.handle("DROWSY")
    out.stop()
    assert pins.level == {12: 0, 13: 1}


class FakeLink:
    def __init__(self):
        self.sent, self.state = [], {"link": "uart", "alert": False, "updated": None}
        self.eyes_sent, self.log_lines, self.started = 0, [], False

    def start(self): self.started = True
    def stop(self): pass
    def send_command(self, t): self.sent.append(t)
    def send_eye(self, s): self.eyes_sent += 1
    def snapshot(self): return dict(self.state)


def test_link_wrapper_forwards_everything_and_drives_pins():
    out, pins, _ = make()
    inner = FakeLink()
    link = ActuatorLink(inner, out)
    link.send_command("DROWSY")
    link.send_command("PING")
    assert inner.sent == ["DROWSY", "PING"]          # the ESP32 still gets every command
    assert out.apply().motor
    link.send_eye(70)
    assert link.eyes_sent == 1 and link.log_lines == []   # the rest comes from the ESP32 link
    snap = link.snapshot()
    assert snap["link"] == "uart" and snap["pi_out"]["alert"] and snap["pi_out"]["hardware"] is False


def test_esp_alert_must_be_recent():
    out, _, _ = make()
    inner = FakeLink()
    now = time.time()
    link = ActuatorLink(inner, out, clock=lambda: now)
    inner.state.update(alert=True, updated=now - 1)
    assert link.esp_alerting()
    inner.state.update(updated=now - 10)              # ESP32 went quiet with alert=True
    assert not link.esp_alerting()


def test_wrap_link_only_when_outputs_on_pi():
    inner = FakeLink()
    assert wrap_link(inner, AlertConfig(outputs="esp")) is inner


def test_constant_buzzer_pattern():
    out, _, clock = make(buzzer_pattern="constant")
    out.handle("DROWSY")
    for dt in (0.0, 1.2, 1.9, 5.5):
        assert out.plan(clock.t + dt).buzzer, dt     # never gaps
    assert not out.plan(clock.t + 0.6).motor         # the motors still pulse
    out.handle("NOT_DROWSY")
    assert not out.plan().buzzer


def test_buzzer_pattern_is_saved_and_reloaded(tmp_path):
    f = tmp_path / "pi_outputs.json"
    cfg = AlertConfig(outputs="pi")
    out = PiActuators(cfg, pins=FakePins(), clock=Clock(), state_file=f)
    assert out.buzzer_pattern == "beeping"
    out.set_buzzer_pattern("constant")
    again = PiActuators(cfg, pins=FakePins(), clock=Clock(), state_file=f)
    assert again.buzzer_pattern == "constant"
    with pytest.raises(ValueError):
        out.set_buzzer_pattern("loud")
    with pytest.raises(ValueError):
        AlertConfig(buzzer_pattern="loud")


def test_pattern_change_takes_effect_during_an_alert():
    out, pins, clock = make()
    out.handle("DROWSY")
    clock.t += 1.5                                    # beeping: a buzzer gap
    out.apply()
    assert pins.level[13] == 1
    out.set_buzzer_pattern("constant")
    assert pins.level[13] == 0                        # sounding at once


def test_app_interventions_follow_the_patterns_and_time_out():
    out, pins, clock = make()
    out.app_outputs(motor=True, buzzer=False)
    assert out.plan().motor and not out.plan().buzzer
    assert not out.plan(clock.t + 0.6).motor               # the motor pattern: 0.5 s on / 0.3 s off
    clock.t += 2.0
    out.app_outputs(motor=True, buzzer=True)               # refreshed: the motor pattern carries on
    assert out.plan().buzzer and out.app_since["motor"] == clock.t - 2.0
    clock.t += 3.1                                          # the phone stopped refreshing
    assert not out.plan().motor and not out.plan().buzzer
    out.app_outputs(motor=False, buzzer=True)
    out.app_outputs(motor=False, buzzer=False)              # switched off at once
    assert not out.plan().buzzer


def test_app_buzzer_constant_and_stop():
    out, _, clock = make(buzzer_pattern="constant")
    out.app_outputs(motor=False, buzzer=True)
    assert all(out.plan(clock.t + dt).buzzer for dt in (0.0, 1.2, 1.9))
    out.handle("STOP")
    assert not out.plan().buzzer
    out.app_outputs(motor=True, buzzer=True)
    out.handle("BEEP")
    assert out.beep_until < clock.t                         # busy: no beep on top


def test_esp_alert_waits_for_start_driving():
    out, _, _ = make()
    inner = FakeLink()
    now = time.time()
    link = ActuatorLink(inner, out, clock=lambda: now)
    driving = {"on": False}
    link.armed = lambda: driving["on"]
    inner.state.update(alert=True, updated=now)
    link.outputs.set_esp_alert(link.esp_alerting() and link.armed())   # what the watch thread does
    assert not out.esp_alert and not out.apply().motor   # parked: the ESP32's alert is ignored
    driving["on"] = True
    link.outputs.set_esp_alert(link.esp_alerting() and link.armed())
    assert out.esp_alert and out.apply().motor


def test_each_start_is_logged_with_its_cause(caplog):
    out, _, clock = make()
    with caplog.at_level("INFO", logger="drifts.actuators"):
        out.app_outputs(True, False)
        out.apply()
        out.apply()
        clock.t += 4                                    # the app stopped refreshing
        out.apply()
    msgs = [r.getMessage() for r in caplog.records if "[OUT]" in r.getMessage()]
    assert msgs == ["[OUT] Motors/buzzer ON: app-seat", "[OUT] Motors/buzzer off"]
    snap = out.snapshot()
    assert snap["last_on"]["sources"] == ["app-seat"] and snap["sources"] == []


def test_live_gates_the_esp_alert_with_the_session(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_privacy import make as make_pipe
    p = make_pipe(tmp_path)
    p.session_required = True
    assert p.alerts_armed() is False
    p.set_session(True)
    assert p.alerts_armed() is True


def test_esp_alert_not_followed_by_default():
    inner = FakeLink()
    link = wrap_link(inner, AlertConfig(outputs="pi"))
    try:
        assert link.follow_esp is False
        assert wrap_link(FakeLink(), AlertConfig(outputs="pi", follow_esp_alert=True)).follow_esp is True
    finally:
        pass
