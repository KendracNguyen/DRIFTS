"""Alert outputs on the Pi: the seat vibration motors and the buzzer, on two Pi GPIOs.

Moved here from the ESP32 (Hardware/pi-alert-outputs-plan.md). Three wires:
    motor data   Pi pin 32, GPIO 12 -> IN of the 4 motor modules (100 ohm; 10k IN-to-GND)
    buzzer data  Pi pin 33, GPIO 13 -> buzzer module signal (100 ohm; 10k pull-up to 3V3
                                       for the LOW-trigger module)
    ground       Pi pin 34          -> the modules' GND
The pins, the buzzer type and the motor strength are in config.toml [alert].

The Pi copies the ESP32 firmware's patterns (config.h), so the alert feels the same:
    DROWSY       motors 0.5 s on / 0.3 s off, buzzer 1 s on / 1 s off (or constant: the phone
                 app's Buzzer pattern, kept in logs/pi_outputs.json), until NOT_DROWSY;
                 never longer than max_alert_s after the last DROWSY (the camera repeats
                 DROWSY while the driver is still drowsy)
    NOT_DROWSY   stop
    the phone app's own alerts (POST /intervention?seat=1&audio=1, refreshed about once a
    second; off 3 s after it stops refreshing): the same patterns
    BEEP         one 1 s beep (ignored during an alert or a test)
    TEST:m:b     motors m ms, buzzer b ms (the phone app's Test buttons)
    STOP         stop everything
The ESP32 still gets every command (ActuatorLink forwards them): it keeps its score and its
status. Its own alert decision does not fire the Pi's motors unless [alert] follow_esp_alert
= true (then only after Start Driving). Every start is logged: "[OUT] Motors/buzzer ON: <why>".

Bench test, with the service stopped (sudo systemctl stop drifts):
    python -m drifts.actuators --test motor        # 2 s of motors
    python -m drifts.actuators --test buzzer       # 2 s of buzzer
    python -m drifts.actuators --test alert        # 5 s of the real alert pattern
    python -m drifts.actuators --off               # both off (drifts.service runs this on stop)
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger(__name__)

# The ESP32 firmware's patterns (Esp32/drifts_esp32/config.h)
VIB_ON_S, VIB_OFF_S = 0.5, 0.3           # DROWSY_VIB_ON_MS / DROWSY_VIB_OFF_MS
BUZZ_ON_S, BUZZ_OFF_S = 1.0, 1.0         # DROWSY_BUZZ_ON_MS / DROWSY_BUZZ_OFF_MS
BEEP_S = 1.0                             # BEEP_MS
MAX_TEST_S = 20.0                        # MAX_ALERT_MS caps a TEST too
ESP_ALERT_FRESH_S = 3.0                  # an ESP32 "alert" older than this is ignored
APP_HOLD_S = 3.0                         # the phone app's outputs stop if it doesn't refresh them
TICK_S = 0.02

BUZZER_KINDS = ("active_low", "active_high", "piezo")
BUZZER_PATTERNS = ("beeping", "constant")
STATE_FILE = Path(__file__).resolve().parent.parent / "logs" / "pi_outputs.json"
_TEST_RE = re.compile(r"^TEST:(\d+):(\d+)(?::DC)?$", re.I)


# -- pins ------------------------------------------------------------------------------------
class FakePins:
    """No hardware: records what would be written. Laptops, tests, and a Pi without lgpio."""

    def __init__(self):
        self.level: dict[int, int] = {}
        self.pwm: dict[int, tuple[float, float]] = {}
        self.writes = 0

    def output(self, pin: int, level: int) -> None:
        self.level[pin] = level

    def write(self, pin: int, level: int) -> None:
        self.pwm.pop(pin, None)
        self.level[pin] = level
        self.writes += 1

    def tone(self, pin: int, freq: float, duty: float) -> None:
        self.pwm[pin] = (freq, duty)
        self.writes += 1

    def close(self) -> None:
        pass


class LgpioPins:
    """The Pi's GPIO through lgpio (apt python3-lgpio; preinstalled on Raspberry Pi OS)."""

    def __init__(self, chip: int = 0):
        import lgpio
        self.lg = lgpio
        self.h = lgpio.gpiochip_open(chip)
        self._pwm: set[int] = set()

    def output(self, pin: int, level: int) -> None:
        self.lg.gpio_claim_output(self.h, pin, level)

    def write(self, pin: int, level: int) -> None:
        if pin in self._pwm:
            self.lg.tx_pwm(self.h, pin, 0, 0)
            self._pwm.discard(pin)
        self.lg.gpio_write(self.h, pin, level)

    def tone(self, pin: int, freq: float, duty: float) -> None:
        self.lg.tx_pwm(self.h, pin, freq, duty)
        self._pwm.add(pin)

    def close(self) -> None:
        try:
            self.lg.gpiochip_close(self.h)
        except Exception:
            pass


def open_pins(chip: int = 0):
    try:
        return LgpioPins(chip)
    except Exception as e:  # ImportError on a laptop, or no /dev/gpiochip
        log.warning("Pi alert outputs: no GPIO (%s). Nothing will buzz or vibrate.", e)
        return FakePins()


# -- outputs ---------------------------------------------------------------------------------
@dataclass
class Plan:
    """What the outputs should be at one moment."""
    motor: bool
    buzzer: bool


class PiActuators:
    """The motors and the buzzer, driven from the alert / test / beep state.

    `plan(now)` is pure (unit-tested); a thread applies it every TICK_S and writes a pin
    only when it changes.
    """

    def __init__(self, cfg, pins=None, clock: Callable[[], float] = time.monotonic,
                 state_file: Optional[Path] = STATE_FILE):
        if cfg.buzzer_kind not in BUZZER_KINDS:
            raise ValueError(f"[alert] buzzer_kind must be one of {', '.join(BUZZER_KINDS)}")
        self.cfg = cfg
        self.state_file = state_file
        self.buzzer_pattern = cfg.buzzer_pattern
        self._load_state()
        self.pins = pins if pins is not None else open_pins(cfg.gpiochip)
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.alert_since: Optional[float] = None     # camera DROWSY
        self.alert_until = 0.0
        self.esp_alert = False                       # the ESP32's own alert (OBD / driving)
        self.motor_until = self.buzzer_until = 0.0   # TEST
        self.beep_until = 0.0
        # The phone app's interventions (POST /intervention): kept on while it refreshes them
        self.app_since: dict = {"motor": None, "buzzer": None}
        self.app_until: dict = {"motor": 0.0, "buzzer": 0.0}
        self.applied: Optional[Plan] = None
        self.sources: tuple = ()                     # what is driving the outputs now (logged on change)
        self.last_on: Optional[dict] = None          # the last time they started: when and why
        self.pins.output(cfg.motor_pin, 0)
        self.pins.output(cfg.buzzer_pin, self._buzzer_level(False))

    # -- commands (the same words the ESP32 takes) --
    def handle(self, cmd: str) -> bool:
        """Act on one command; True if it was an output command."""
        c = cmd.strip().upper()
        now = self._clock()
        with self._lock:
            if c == "DROWSY":
                if self.alert_since is None or now >= self.alert_until:
                    self.alert_since = now           # a fresh alert: patterns start "on"
                self.alert_until = now + self.cfg.max_alert_s
                self.motor_until = self.buzzer_until = 0.0
            elif c == "NOT_DROWSY":
                self.alert_since, self.alert_until = None, 0.0
            elif c == "STOP":
                self.alert_since, self.alert_until = None, 0.0
                self.motor_until = self.buzzer_until = self.beep_until = 0.0
                self.app_until = {"motor": 0.0, "buzzer": 0.0}
            elif c == "BEEP":
                if not self._busy(now):
                    self.beep_until = now + BEEP_S
            elif m := _TEST_RE.match(c):
                self.alert_since, self.alert_until = None, 0.0
                self.motor_until = now + min(int(m[1]) / 1000, MAX_TEST_S)
                self.buzzer_until = now + min(int(m[2]) / 1000, MAX_TEST_S)
            else:
                return False
        self.apply()
        return True

    # -- the buzzer pattern (phone app: Sensors -> Interventions -> Audio alert) --
    def _load_state(self) -> None:
        try:
            saved = json.loads(self.state_file.read_text()) if self.state_file else {}
        except (OSError, ValueError):
            return
        if saved.get("buzzer_pattern") in BUZZER_PATTERNS:
            self.buzzer_pattern = saved["buzzer_pattern"]

    def set_buzzer_pattern(self, pattern: str) -> str:
        if pattern not in BUZZER_PATTERNS:
            raise ValueError(f"buzzer pattern must be one of {', '.join(BUZZER_PATTERNS)}")
        with self._lock:
            self.buzzer_pattern = pattern
        if self.state_file:
            try:
                self.state_file.parent.mkdir(parents=True, exist_ok=True)
                self.state_file.write_text(json.dumps({"buzzer_pattern": pattern}))
            except OSError as e:
                log.warning("Could not save the buzzer pattern: %s", e)
        log.info("Buzzer pattern: %s", pattern)
        self.apply()
        return pattern

    # -- the phone app (its own score, the full-screen alarm, the Sensors Test buttons) --
    def app_outputs(self, motor: bool, buzzer: bool, hold_s: float = APP_HOLD_S) -> None:
        """The app's seat / audio interventions. On while refreshed (about once a second)."""
        now = self._clock()
        with self._lock:
            for k, on in (("motor", motor), ("buzzer", buzzer)):
                if on:
                    if self.app_since[k] is None or now >= self.app_until[k]:
                        self.app_since[k] = now             # a fresh start: the pattern begins "on"
                    self.app_until[k] = now + hold_s
                else:
                    self.app_since[k], self.app_until[k] = None, 0.0
        self.apply()

    def _app_on(self, k: str, now: float) -> bool:
        return self.app_since[k] is not None and now < self.app_until[k]

    def set_esp_alert(self, on: bool) -> None:
        with self._lock:
            if on and not self.esp_alert and not self._camera_alert(self._clock()):
                self.alert_since = self._clock()
            self.esp_alert = bool(on)

    def _camera_alert(self, now: float) -> bool:
        return self.alert_since is not None and now < self.alert_until

    def active_sources(self, now: float) -> tuple:
        """Why the outputs are on now: camera (DROWSY), esp (the ESP32's own OBD / G29
        alert), app-seat / app-audio (the phone app), test, beep. Empty when quiet."""
        out = []
        if self._camera_alert(now):
            out.append("camera")
        if self.esp_alert:
            out.append("esp")
        if self._app_on("motor", now):
            out.append("app-seat")
        if self._app_on("buzzer", now):
            out.append("app-audio")
        if now < self.motor_until or now < self.buzzer_until:
            out.append("test")
        if now < self.beep_until:
            out.append("beep")
        return tuple(out)

    def _busy(self, now: float) -> bool:
        return (self._camera_alert(now) or self.esp_alert or self._app_on("motor", now)
                or self._app_on("buzzer", now) or now < self.motor_until or now < self.buzzer_until)

    # -- what the pins should be --
    def plan(self, now: Optional[float] = None) -> Plan:
        now = self._clock() if now is None else now
        with self._lock:
            if self._camera_alert(now) or self.esp_alert:
                t = now - (self.alert_since or now)
                motor = (t % (VIB_ON_S + VIB_OFF_S)) < VIB_ON_S
                buzzer = self.buzzer_pattern == "constant" or (t % (BUZZ_ON_S + BUZZ_OFF_S)) < BUZZ_ON_S
                return Plan(motor, buzzer)
            motor = now < self.motor_until
            buzzer = now < self.buzzer_until or now < self.beep_until
            if self._app_on("motor", now):
                motor = motor or ((now - self.app_since["motor"]) % (VIB_ON_S + VIB_OFF_S)) < VIB_ON_S
            if self._app_on("buzzer", now):
                buzzer = buzzer or self.buzzer_pattern == "constant" or \
                    ((now - self.app_since["buzzer"]) % (BUZZ_ON_S + BUZZ_OFF_S)) < BUZZ_ON_S
            return Plan(motor, buzzer)

    def _buzzer_level(self, on: bool) -> int:
        return int(on) if self.cfg.buzzer_kind != "active_low" else int(not on)

    def apply(self, now: Optional[float] = None) -> Plan:
        now = self._clock() if now is None else now
        p = self.plan(now)
        src = self.active_sources(now)
        if src != self.sources:                   # each start / stop is logged once, with its cause
            if src:
                log.info("[OUT] Motors/buzzer ON: %s", ", ".join(src))
                if not self.sources:
                    self.last_on = {"t": time.time(), "sources": list(src)}
            else:
                log.info("[OUT] Motors/buzzer off")
            self.sources = src
        last = self.applied
        if last is None or p.motor != last.motor:
            duty = max(0, min(100, self.cfg.motor_duty))
            if p.motor and duty < 100:
                self.pins.tone(self.cfg.motor_pin, self.cfg.motor_pwm_hz, duty)
            else:
                self.pins.write(self.cfg.motor_pin, int(p.motor))
        if last is None or p.buzzer != last.buzzer:
            if p.buzzer and self.cfg.buzzer_kind == "piezo":
                self.pins.tone(self.cfg.buzzer_pin, self.cfg.piezo_hz, 50)
            else:
                self.pins.write(self.cfg.buzzer_pin, self._buzzer_level(p.buzzer))
        self.applied = p
        return p

    def off(self) -> None:
        with self._lock:
            self.alert_since, self.alert_until, self.esp_alert = None, 0.0, False
            self.motor_until = self.buzzer_until = self.beep_until = 0.0
            self.app_since, self.app_until = {"motor": None, "buzzer": None}, {"motor": 0.0, "buzzer": 0.0}
        self.applied = None
        self.apply()

    # -- thread --
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="pi-outputs", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.apply()
            except Exception:
                log.exception("Pi alert outputs")

    def stop(self) -> None:
        self._stop.set()
        try:
            self.off()
        finally:
            self.pins.close()

    def snapshot(self) -> dict:
        now = self._clock()
        p = self.plan(now)
        return {"motor": p.motor, "buzzer": p.buzzer, "alert": self._camera_alert(now) or self.esp_alert,
                "buzzer_pattern": self.buzzer_pattern,
                "app": {"seat": self._app_on("motor", now), "audio": self._app_on("buzzer", now)},
                "esp_alert": self.esp_alert, "sources": list(self.active_sources(now)),
                "last_on": self.last_on, "pins": {"motor": self.cfg.motor_pin, "buzzer": self.cfg.buzzer_pin},
                "hardware": not isinstance(self.pins, FakePins)}


# -- the link wrapper live.py uses ------------------------------------------------------------
class ActuatorLink:
    """An ESP32 link whose output commands also drive the Pi's own motors and buzzer.

    Every command still goes on to the ESP32 (it keeps its score and status; its old output
    pins are simply not wired). With no ESP32 at all, use --esp sim or any link: the Pi
    outputs work either way.
    """

    def __init__(self, inner, outputs: PiActuators, clock: Callable[[], float] = time.time):
        self.inner, self.outputs, self._clock = inner, outputs, clock
        self._stop = threading.Event()
        # The ESP32's own alert (OBD / G29 driving) fires the motors only while this says so:
        # live.py sets it to the Start Driving gate, so a parked car stays quiet.
        self.armed: Callable[[], bool] = lambda: True
        self.follow_esp = True                 # [alert] follow_esp_alert (wrap_link): off by default

    def start(self) -> None:
        self.inner.start()
        self.outputs.start()
        threading.Thread(target=self._watch_esp, name="pi-outputs-esp", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.outputs.stop()
        self.inner.stop()

    def send_command(self, text: str) -> None:
        self.outputs.handle(text)
        self.inner.send_command(text)

    def send_eye(self, score: int) -> None:
        self.inner.send_eye(score)

    def snapshot(self) -> dict:
        snap = self.inner.snapshot()
        snap["pi_out"] = self.outputs.snapshot()
        return snap

    def esp_alerting(self, snap: Optional[dict] = None) -> bool:
        """The ESP32 reports its own alert, and that report is recent."""
        snap = self.inner.snapshot() if snap is None else snap
        upd = snap.get("updated")
        return bool(snap.get("alert")) and upd is not None and self._clock() - upd <= ESP_ALERT_FRESH_S

    def _watch_esp(self) -> None:
        while not self._stop.wait(0.25):
            try:
                self.outputs.set_esp_alert(self.follow_esp and self.esp_alerting() and self.armed())
            except Exception:
                log.exception("Pi alert outputs: ESP32 alert watch")

    def __getattr__(self, name):          # eyes_sent, log_lines, last_rx, ... from the ESP32 link
        return getattr(self.inner, name)


def wrap_link(link, cfg):
    """live.py: add the Pi outputs when config.toml [alert] outputs = "pi"."""
    if cfg.outputs != "pi":
        return link
    log.info("Alert outputs on the Pi: motors GPIO %d, buzzer GPIO %d (%s)",
             cfg.motor_pin, cfg.buzzer_pin, cfg.buzzer_kind)
    out = ActuatorLink(link, PiActuators(cfg))
    if not cfg.follow_esp_alert:
        out.follow_esp = False
    return out


# -- bench tool ------------------------------------------------------------------------------
def main(argv=None) -> int:
    from drifts.config import load_config
    p = argparse.ArgumentParser(description="Test the Pi's alert outputs (stop the drifts service first)")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--test", choices=("motor", "buzzer", "both", "alert", "beep"))
    p.add_argument("--pattern", choices=BUZZER_PATTERNS, help="buzzer pattern for --test alert "
                   "(default: the one the phone app saved)")
    g.add_argument("--off", action="store_true", help="both outputs off, then exit")
    p.add_argument("--seconds", type=float, default=2.0)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    cfg = load_config().alert
    if args.off:
        pins = open_pins(cfg.gpiochip)
        pins.output(cfg.motor_pin, 0)
        pins.output(cfg.buzzer_pin, 1 if cfg.buzzer_kind == "active_low" else 0)
        pins.close()
        print(f"Off: GPIO {cfg.motor_pin} (motors) and GPIO {cfg.buzzer_pin} (buzzer)")
        return 0
    out = PiActuators(cfg)
    if args.pattern:
        out.buzzer_pattern = args.pattern           # this run only: the app's saved choice stays
    if isinstance(out.pins, FakePins):
        print("No GPIO here: is this a Pi, and is python3-lgpio installed?")
        return 1
    ms = int(args.seconds * 1000)
    cmd = {"motor": f"TEST:{ms}:0", "buzzer": f"TEST:0:{ms}", "both": f"TEST:{ms}:{ms}",
           "alert": "DROWSY", "beep": "BEEP"}[args.test]
    secs = {"alert": max(args.seconds, 5.0), "beep": BEEP_S}.get(args.test, args.seconds)
    print(f"{args.test}: motors GPIO {cfg.motor_pin}, buzzer GPIO {cfg.buzzer_pin} ({cfg.buzzer_kind}, "
          f"{out.buzzer_pattern}) "
          f"for {secs:.1f} s")
    out.start()
    out.handle(cmd)
    try:
        time.sleep(secs + 0.1)
    except KeyboardInterrupt:
        pass
    out.stop()
    print("Done: both off")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
