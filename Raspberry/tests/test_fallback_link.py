"""--esp auto: the wire first, Bluetooth when the wire goes quiet, back to the wire when it returns."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from drifts.esp_link import BleLink, FallbackLink, UartLink, make_link


class FakeLink:
    def __init__(self, link=""):
        self.sent, self.started, self.eyes_sent, self.last_rx = [], False, 0, 0.0
        self.log_lines, self.link = [], link

    def start(self): self.started = True
    def stop(self): pass
    def send_command(self, t): self.sent.append(t)
    def send_eye(self, s): self.sent.append(f"EYE:{s}"); self.eyes_sent += 1
    def snapshot(self): return {"link": self.link, "score": 80}


def _fb():
    wire, ble = FakeLink("wired /dev/serial0"), FakeLink("scanning")
    fb = FallbackLink(wire, ble, clock=lambda: 0.0)
    fb._started = 0.0
    return fb, wire, ble


def test_wire_used_while_it_talks():
    fb, wire, ble = _fb()
    wire.last_rx = 10.0
    assert fb.tick(11.0) == "wire" and not fb.ble_started
    fb.send_command("RIG ON"); fb.send_eye(70)
    assert wire.sent == ["RIG ON", "EYE:70"] and ble.sent == []


def test_ble_takes_over_when_wire_silent_then_wire_returns():
    fb, wire, ble = _fb()
    wire.last_rx = 10.0
    assert fb.tick(12.0) == "wire" and not fb.ble_started          # 2 s quiet: still fine
    assert fb.tick(13.5) == "wire" and ble.started                  # 3.5 s: BLE starts, not yet connected
    fb.send_command("RIG:40")
    assert wire.sent == ["RIG:40"]                                   # keeps trying the wire meanwhile
    ble.link = "BLE AA:BB"
    assert fb.tick(14.0) == "ble"
    fb.send_command("RIG:30")
    assert ble.sent == ["RIG:30"]
    assert fb.snapshot()["via"] == "ble" and "fallback" in fb.snapshot()["link"]
    wire.last_rx = 20.0                                              # wire plugged back in
    assert fb.tick(20.5) == "wire" and fb.switches == 2
    fb.send_command("RIG:90")
    assert wire.sent[-1] == "RIG:90" and ble.sent == ["RIG:30"]      # never sent twice


def test_never_heard_wire_falls_back_after_start():
    fb, wire, ble = _fb()
    assert fb.tick(2.0) == "wire" and not ble.started
    fb.tick(3.1)
    assert ble.started


def test_make_link_auto():
    link = make_link("auto", port="/dev/serial0")
    assert isinstance(link, FallbackLink)
    assert isinstance(link.wire, UartLink) and isinstance(link.ble, BleLink)


def test_uart_marks_last_rx():
    u = UartLink("/dev/null")
    u.handle_line('STATUS {"score":70}')
    assert u.last_rx > 0
