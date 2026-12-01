"""Parsing of ESP32 serial log lines and phone telemetry JSON."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from drifts.esp_link import SimLink, parse_phone_json, parse_serial_line

# Real lines from firmware v14 (Oct 29 2026 bench session)
STATUS = ("[STATUS] obd=scanning layout=none 0.0 Hz | rpm 0 (sd 0, n 0) spd 0 (sd 0.0, n 0) "
          "thr 0 (sd 0.0, n 0) | brakes 0 accel=0 steer 0 yaw +0.0 | gate=BENCH | pi=0 phone=0 | "
          "nodata 0 err 0 ovf 0")
SCORE = ("[SCORE] alert 100 (OK) = eye 90 (est.) x0.7 + driving 100 x0.3 | PARTIAL: no eye data, "
         "driving only | system issue: bench mode")
SCORE_V27 = ("[SCORE] alert 65 (CAUTION) = face 50 x0.7 + driving 100 x0.3 | system issue: none")


def test_score_line_face_wording():                 # firmware v27 says "face", older "eye"
    d = parse_serial_line(SCORE_V27)
    assert d["score"] == 65.0 and d["eye"] == 50.0 and d["drv_score"] == 100.0 and d["part"] is False


def test_firmware_version():
    assert parse_serial_line("[STATUS] firmware v14") == {"fw": "v14"}


def test_status_line():
    d = parse_serial_line(STATUS)
    assert d == {"obd": "scanning", "hz": 0.0, "rpm": 0.0, "spd": 0.0, "thr": 0.0}


def test_status_line_polling():
    line = ("[STATUS] obd=polling layout=FFF0 4.6 Hz | rpm 812 (sd 21, n 40) spd 37 (sd 1.2, n 40) "
            "thr 15 (sd 0.4, n 40) | brakes 0 accel=1 steer 0 yaw +0.3 | gate=open | pi=1 phone=0")
    d = parse_serial_line(line)
    assert d["obd"] == "polling" and d["hz"] == 4.6
    assert d["rpm"] == 812 and d["spd"] == 37 and d["thr"] == 15


def test_score_line():
    d = parse_serial_line(SCORE)
    assert d["score"] == 100 and d["lvl"] == "OK" and d["eye"] == 90
    assert d["part"] is True


def test_alert_transitions():
    assert parse_serial_line("[MAIN] -> ALERTING") == {"alert": True}
    assert parse_serial_line("[MAIN] -> IDLE (manual STOP)") == {"alert": False}


def test_noise_lines():
    assert parse_serial_line("[OBD] Scanning for a BLE OBD dongle...") == {}
    assert parse_serial_line("") == {}


def test_phone_json():
    js = ('{"rpm":812,"spd":37.0,"thr":15.2,"g":0.01,"yaw":0.3,"steer":0,"obd":"polling","hz":4.6,'
          '"gate":"open","drv":"OK","pi":"idle","alert":false,"test":false,"score":63,"lvl":"CAUTION",'
          '"part":false}')
    d = parse_phone_json(js)
    assert d == {"rpm": 812.0, "spd": 37.0, "thr": 15.2, "hz": 4.6, "score": 63.0,
                 "g": 0.01, "yaw": 0.3, "steer": 0,
                 "obd": "polling", "lvl": "CAUTION", "part": False, "alert": False}
    assert parse_phone_json('{"steer":4,"g":-0.41}') == {"steer": 4, "g": -0.41}


def test_phone_json_garbage():
    assert parse_phone_json("{not json") == {}
    assert parse_phone_json("") == {}


def test_sim_link_follows_eye_score():
    link = SimLink()
    link.start()
    link.send_eye(20)
    import time
    time.sleep(1.3)
    snap = link.snapshot()
    link.stop()
    assert snap["link"] == "simulated"
    assert snap["lvl"] == "LOW"           # 0.7*20 + 30 = 44


def test_sim_link_command_and_alarm():
    import time
    link = SimLink()
    link.start()
    link.send_command("BEEP")
    assert "BEEP received" in link.log_lines[-1]
    link.send_eye(90)
    time.sleep(1.3)
    assert link.snapshot()["alert"] is False      # OK level: no alarm
    link.send_eye(10)                              # 0.7*10 + 30 = 37 -> LOW
    time.sleep(1.2)
    snap = link.snapshot()
    link.stop()
    assert snap["lvl"] == "LOW" and snap["alert"] is True


def test_serial_link_writes_commands():
    from drifts.esp_link import SerialLink

    class FakeSer:
        def __init__(self):
            self.out = b""

        def write(self, data):
            self.out += data

    link = SerialLink("COM_TEST")
    link._ser = FakeSer()
    link.send_command("BEEP")
    link.send_eye(42)
    assert link._ser.out == b"BEEP\nEYE:42\n"
    assert link.eyes_sent == 1


def test_driving_score_from_serial_and_json():
    d = parse_serial_line(SCORE)                       # "... + driving 100 x0.3 ..."
    assert d["drv_score"] == 100.0
    line = "[SCORE] alert 58 (CAUTION) = eye 40 x0.7 + driving 100 x0.3 | system issue: none"
    assert parse_serial_line(line)["drv_score"] == 100.0
    assert parse_phone_json('{"score":63,"dscore":71}')["drv_score"] == 71.0
    assert "drv_score" not in parse_phone_json('{"score":63}')      # firmware before v16
    assert parse_phone_json('{"score":40,"mode":"rig","rig":40}')["rig_score"] == 40.0     # v25 rig mode
    assert parse_phone_json('{"score":90,"mode":"rig","rig":-1}')["rig_score"] is None    # no fresh RIG:<n>
    assert parse_phone_json('{"score":90,"mode":"car","rig":-1}')["mode"] == "car"
    assert "mode" not in parse_phone_json('{"score":63}')


def test_ble_listen_only_never_writes():
    from drifts.esp_link import BleLink
    link = BleLink(listen_only=True)
    link.send_eye(40)
    link.send_command("BEEP")
    assert len(link._pending) == 0 and link.eyes_sent == 0
    normal = BleLink()
    normal.send_eye(40)
    assert list(normal._pending) == ["EYE:40"]
