"""Whisplay HAT display logic (drifts/whisplay_ui.py) without the HAT:
screen frames, LED colours, voice rules, button, and the app wiring."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from drifts.config import WhisplayConfig, load_config
from drifts.ui_model import (BANDS, CAUTION, HIGH, NORMAL, UNAVAILABLE, band_color, band_for, state_from_live)
from drifts.whisplay_ui import (VIEWS, H, W, ButtonDecoder, SimBoard, VoiceDirector,
                                WhisplayUI, demo_state, font_name, gallery, led_color, render, rgb565,
                                state_from_status)


def st(score=90.0, lvl="OK", alert=False, obd="polling", linked=True, **kw):
    return state_from_status({"score": score, "lvl": lvl, "alert": alert, "obd": obd, "drv_score": 80, **kw},
                             linked=linked)


def test_state_from_esp32_status():
    s = st(62, "CAUTION")
    assert s.score == 62 and s.level == 1 and s.tier == 1 and s.obd_ok and s.esp_linked
    assert st(80, "OK", alert=True).tier == 2                       # the drowsy alert counts as Level 2
    stale = state_from_status({"score": 40, "lvl": "LOW", "alert": True}, linked=True, fresh=False)
    assert stale.score is None and not stale.alert and not stale.esp_linked


def test_alertness_bands_match_the_esp32():
    # the three design states, from the score alone (thresholds of alertness.h: 70 / 50)
    assert [band_for(s) for s in (92, 66, 34)] == [NORMAL, CAUTION, HIGH]
    assert band_for(70) == NORMAL and band_for(69.9) == CAUTION and band_for(50) == CAUTION and band_for(49.9) == HIGH
    assert band_for(None) == UNAVAILABLE and band_for(95, alert=True) == HIGH
    assert band_for(72, level="CAUTION") == CAUTION           # the ESP32's hysteresis wins
    assert [st(s, l).band for s, l in ((92, "OK"), (66, "CAUTION"), (34, "LOW"))] == [NORMAL, CAUTION, HIGH]
    assert st(None).band == UNAVAILABLE                        # missing score: never green
    assert band_color(NORMAL) == (0x39, 0xD3, 0x53) and band_color(CAUTION) == (0xFF, 0xC8, 0x3D)
    assert band_color(HIGH) == (0xFF, 0x59, 0x64)
    assert BANDS[NORMAL]["title"] == "ALERTNESS NORMAL" and BANDS[HIGH]["subtitle"] == "Pull over safely"


def test_firmware_thresholds_unchanged():
    from drifts import ui_model
    src = (Path(__file__).resolve().parents[2] / "Esp32/drifts_esp32/alertness.h").read_text()
    assert f"okAbove = {ui_model.OK_ABOVE:.1f}f" in src and f"lowBelow = {ui_model.LOW_BELOW:.1f}f" in src


def test_gauge_colour_follows_the_band():
    # the ring's right-hand side (3 o'clock) is lit for any score above 25
    for score, lvl, col in ((92, "OK", (0x39, 0xD3, 0x53)), (66, "CAUTION", (0xFF, 0xC8, 0x3D)),
                            (34, "LOW", (0xFF, 0x59, 0x64))):
        img = render(st(score, lvl, alert=lvl == "LOW"), 0.2, "score")
        px = img.getpixel((120 + 60, 106))
        assert max(abs(a - b) for a, b in zip(px, col)) < 40, (score, px)


def test_led_colours():
    assert led_color(st(), 0.1, booted=False) == (0, 0, 120)        # blue while starting
    assert led_color(st(), 0.1) == (0, 200, 40)                     # green: linked, OK
    assert led_color(st(62, "CAUTION"), 0.1) == (255, 170, 0)       # Level 1
    l2 = [led_color(st(30, "LOW", alert=True), t) for t in (0.5, 1.5)]
    assert l2 == [(255, 0, 0), (0, 0, 0)]                           # 1 s on / 1 s off with the buzzer
    assert led_color(st(obd="scanning"), 0.2) == (0, 200, 40)       # no OBD-II: still green (it's optional)
    lost = [led_color(st(None, linked=False), t) for t in (0.2, 0.7)]
    assert lost == [(255, 0, 0), (0, 0, 0)]                         # no score (camera lost): slow red blink


def test_render_every_view_and_state():
    states = (st(), st(62, "CAUTION"), st(30, "LOW", alert=True), st(5, "LOW"), st(None, linked=False),
              st(85, part=True), demo_state(92), demo_state(66), demo_state(None, calibrated=False, face_found=False),
              demo_state(92, calibrating="profile", calib_prompt="Turn your head to the left", calib_step=4,
                         calib_total=9, calib_progress=0.3),
              demo_state(92, calibrating="test", calib_prompt="Yawn", calib_step=1, calib_total=6))
    ctxs = ({}, {"calib_done": "profile"}, {"awake": {"left": 4.0, "window": 10.0}},
            {"awake": {"left": 4.0, "window": 10.0, "listening": True}}, {"awake": {"confirmed": True}})
    for state in states:
        for view in VIEWS:
            for ctx in ctxs:
                assert render(state, 0.2, view, ctx=ctx).size == (W, H)
    assert set(VIEWS) == {"welcome", "calibration", "score", "awake", "shutdown", "face", "start"}      # status only: no menus, no assistant
    assert render(st(), 0.2, 3).size == (W, H)                            # an old page number shows the score
    assert render(st(), 0.2, booted=False).size == (W, H)
    assert len(rgb565(render(st(), 0.2))) == W * H * 2


def test_inter_font_when_installed():
    name = font_name()
    assert name.endswith((".otf", ".ttf")) or name == "built-in"


def test_gallery_writes_every_screen(tmp_path):
    sheet = gallery(tmp_path)
    assert sheet.exists() and len(list(tmp_path.glob("whisplay_*.png"))) == 15


def test_demo_data_is_labelled():
    assert demo_state(92).demo and not st().demo


def test_state_from_live_status():
    now = 1000.0
    status = {"esp": {"link": "BLE DRIFTS", "updated": now - 1, "score": 66.0, "lvl": "CAUTION", "alert": False,
                      "obd": "polling", "drv_score": 80.0, "rpm": 742.0, "spd": 0.0, "thr": 15.0, "fw": "v20"},
              "eye": {"state": "open", "perclos": 0.047}, "face": {"blink_rate": 16.0},
              "pose": {"enabled": True, "found": True, "yaw": 6.0, "pitch": 1.0, "calibrated": True,
                       "calib_progress": 1.0}, "error": None, "camera_note": None}
    s = state_from_live(status, now=now)
    assert s.band == CAUTION and s.vision and s.camera_ok and s.eyes == "open" and s.blink_rate == 16
    assert s.throttle == 15 and s.pose_label == "Neutral" and not s.demo
    d = s.to_dict()
    assert d["alertness"] == {"score": 66.0, "state": "caution", "valid": True, "partial": False, "level": 1}
    assert d["vision"]["perclos"] == 0.047 and d["vehicle"]["rpm"] == 742 and d["devices"]["camera"] == "online"
    stale = state_from_live({**status, "esp": {**status["esp"], "updated": now - 30}}, now=now)
    assert stale.score is None and stale.band == UNAVAILABLE and not stale.esp_linked
    sim = state_from_live({**status, "esp": {**status["esp"], "link": "simulated"}}, now=now)
    assert sim.demo                                                         # simulated ESP32 = DEMO on screen


def test_welcome_then_score_by_itself():
    ui = WhisplayUI(WhisplayConfig(enabled=True, voice=False), board=SimBoard(), sim=True)
    ui.tick(st(), 0.0)
    assert ui.view(st(), booted=False, now=0.0) == "welcome"
    ui.tick(st(), 5.0)
    assert ui.view(st(), booted=True, now=5.0) == "score"                   # no button press needed
    # the automatic road-pose pass at start-up does not take over the screen
    assert ui.view(demo_state(92, calibrated=False, calib_progress=0.4), booted=True, now=5.0) == "score"


def test_calibration_from_the_app_and_complete():
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
    ui.tick(st(), 0.0)
    quick = demo_state(92, calibrating="quick", calibrated=False, calib_progress=0.4)
    ui.tick(quick, 5.0)
    assert ui.view(quick, booted=True, now=5.0) == "calibration"
    assert ui.view(demo_state(34, calibrating="quick"), booted=True, now=5.0) == "score"  # an alert wins
    done = demo_state(92, calibrated=True)
    ui.tick(done, 6.0)                                                      # finished: "complete" for 3 s
    assert ui.view(done, booted=True, now=6.5) == "calibration" and ui.context(6.5)["calib_done"] == "quick"
    assert ui.voice.pending == "CALIBRATED" or ui.speaker.last == "CALIBRATED"
    assert ui.view(done, booted=True, now=9.5) == "score"
    prof = demo_state(92, calibrating="profile", calib_prompt="Close your eyes", calib_step=2, calib_total=9)
    ui.tick(prof, 10.0)
    assert ui.view(prof, booted=True, now=10.0) == "calibration"


def test_calibration_status_from_the_pipeline(tmp_path):
    from drifts.esp_link import SimLink
    from drifts.live import Pipeline, build_parser
    from test_privacy import FakeFaceCamera
    args = build_parser().parse_args(["--esp", "sim", "--trips", str(tmp_path / "t.json"), "--profile", "nobody"])
    p = Pipeline(FakeFaceCamera(), SimLink(), args)
    p.cal.done = True
    assert p.calib_ui({}, 100.0) is None                                    # nothing asked: nothing shown
    p.recalibrate()
    c = p.calib_ui({}, p.calib_asked + 1)
    assert c["mode"] == "quick" and c["progress"] == 0.0
    p.cal.done = True
    assert p.calib_ui({}, p.calib_asked + 2) is None and p.calib_asked is None
    p.start_guided("calibrate", "kendra")
    c = p.calib_ui({}, 200.0)
    assert c["mode"] == "profile" and c["step"] == 1 and c["total"] >= 9 and c["prompt"]
    s = state_from_live({"esp": {}, "calib_ui": c, "pose": {"enabled": True, "calib_progress": 1.0}}, now=1.0)
    assert s.calibrating == "profile" and s.calib_step == 1 and s.calib_prompt == c["prompt"]


def test_awake_check_after_a_long_alert():
    cfg = WhisplayConfig(enabled=True, awake_after_s=20.0, awake_window_s=10.0)
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True)
    alert = st(30, "LOW", alert=True)
    ui.tick(st(), 0.0)
    ui.tick(alert, 5.0)                                                     # alert starts
    ui.tick(alert, 20.0)
    assert ui.view(alert, True, 20.0) == "score"                            # not yet
    ui.tick(alert, 25.5)
    assert ui.view(alert, True, 25.5) == "awake" and ui.voice.pending in (None, "AWAKE")
    assert "AWAKE" in [n for _, n in ui.speaker.played] or ui.voice.pending == "AWAKE"
    ui.handle("short", alert, 27.0)                                         # backup: the button confirms
    assert ui.presses[-1][2] == "awake confirmed" and ui.context(27.5)["awake"] == {"confirmed": True}
    assert ui.view(alert, True, 30.0) == "score"
    ui.tick(st(), 31.0)                                                     # alert over: check resets
    assert ui._alert_since is None


def test_awake_check_from_a_voice_reply_and_dev_button():
    heard = []
    cfg = WhisplayConfig(enabled=True, voice=False, button_short="awake_check")
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True, hooks={"listen": lambda: heard.append(1)})
    ui.tick(st(), 0.0)
    ui.handle("short", st(), 5.0)                                           # dev button shows it on demand
    assert ui.awake_active(5.1) and heard == [1] and ui.context(5.1)["awake"]["listening"]
    ui.confirm_awake(6.0)                                                   # what a speech recogniser calls
    assert not ui.awake_active(6.1) and ui.view(st(), True, 6.1) == "awake"  # "Thank you"
    assert ui.view(st(), True, 9.0) == "score"
    assert not ui.awake_active(5.0 + 10.1)


def test_frame_redrawn_only_on_change():
    board = SimBoard()
    shown = []
    board.show = shown.append
    ui = WhisplayUI(WhisplayConfig(enabled=True, voice=False), board=board, sim=True)
    for t in (5.0, 5.25, 5.5):
        ui.tick(st(), t)
    assert len(shown) == 1
    ui.tick(st(80), 5.75)
    assert len(shown) == 2


def test_rgb565_byte_order():
    from PIL import Image
    red = Image.new("RGB", (1, 1), (255, 0, 0))
    blue = Image.new("RGB", (1, 1), (0, 0, 255))
    assert rgb565(red) == b"\xf8\x00" and rgb565(blue) == b"\x00\x1f"


def test_voice_rules():
    v = VoiceDirector(repeat_s=60, lost_s=5, ready_after_s=3)
    assert v.update(st(), 0.0, False) is None
    assert v.update(st(), 3.0, False) == "READY"
    assert v.update(st(62, "CAUTION"), 10.0, False) == "LEVEL1"
    assert v.update(st(30, "LOW", alert=True), 11.0, True) is None          # waits while a clip plays
    assert v.update(st(30, "LOW", alert=True), 14.0, False) == "LEVEL2"
    assert v.update(st(30, "LOW", alert=True), 75.0, False) == "LEVEL2"     # repeats each minute
    v.acknowledge(76.0)
    assert v.update(st(30, "LOW", alert=True), 130.0, False) is None        # acknowledged: no repeat for 60 s
    assert v.update(st(30, "LOW", alert=True), 140.0, False) == "LEVEL2"    # ack expired: repeats again
    assert v.update(st(), 201.0, False) == "RECOVERED"


def test_voice_lost_links_once():
    v = VoiceDirector(lost_s=5, ready_after_s=0)
    v.update(st(), 0.0, False)                                              # READY
    v.update(st(obd="scanning"), 1.0, False)
    assert v.update(st(obd="scanning"), 7.0, False) == "OBD_LOST"
    assert v.update(st(obd="scanning"), 60.0, False) is None                # said once
    v.update(st(linked=False), 61.0, False)
    assert v.update(st(linked=False), 67.0, False) is None                  # no driving module: nothing to say


def test_button_decoder():
    b = ButtonDecoder(long_s=1.5)
    b.press(0.0)
    assert b.release(0.3) == "short"
    b.press(1.0)
    assert b.release(3.0) == "long"
    assert b.release(4.0) is None


def test_button_never_silences_the_alert():
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
    ui.tick(st(), 0.0)
    ui.tick(st(), 5.0)                                                       # past the boot screen
    ui.handle("short", st(), 5.1)
    assert ui.presses[-1][2] == "brightness 100"                             # the default short press
    ui.handle("short", st(30, "LOW", alert=True), 6.0)                      # during an alert: acknowledge
    assert ui.voice.ack_until > 6.0 and ui.banner == "Acknowledged"
    ui.tick(st(30, "LOW", alert=True), 6.1)
    assert ui.view(st(30, "LOW", alert=True), True, 6.1) == "score"
    assert ui.board.rgb in ((255, 0, 0), (0, 0, 0))                          # LED still flashing red


def test_app_config_section():
    cfg = load_config(Path(__file__).resolve().parent.parent / "config.toml")
    assert cfg.whisplay.enabled is False and cfg.whisplay.audio_device == "default"
    assert cfg.ble.status_char_uuid.startswith("DF720002")


def test_ble_status_notifications_update_state():
    from drifts.ble_client import BleClient
    c = BleClient(load_config().ble)
    c._on_status_notify(None, bytearray(b'{"score":63,"lvl":"CAUTION","alert":false,"obd":"polling","dscore":71}'))
    assert c.status["score"] == 63 and c.status["drv_score"] == 71 and c.status_t > 0


# ---------------------------------------------------------------- the side button
def test_button_short_long_double():
    b = ButtonDecoder(long_s=1.5, double_s=0.4)
    b.press(0.0); b.release(0.1)
    assert b.poll(0.3) == []                                      # might still become a double
    assert b.poll(0.6) == ["short"]
    b.press(1.0); b.release(1.1); b.press(1.3); b.release(1.4)
    assert b.poll(1.5) == ["double"]
    b.press(2.0)
    assert b.poll(3.0) == [] and b.poll(3.6) == ["long"]          # fires while still held
    assert b.release(4.0) is None and b.poll(5.0) == []
    b.press(6.0); b.release(6.1); b.press(6.8); b.release(6.9)     # second press too late: two shorts
    assert b.poll(7.5) == ["short", "short"]
    b.press(8.0); b.release(8.1); b.press(8.3)                     # a short press, then a hold
    assert b.poll(8.5) == []                                       # still held: nothing decided yet
    assert b.poll(9.9) == ["short", "long"]
    nb = ButtonDecoder(long_s=1.5, double_s=0.0)                   # no double press: no wait
    nb.press(0.0)
    assert nb.release(0.2) == "short"


def test_button_actions_are_configurable():
    from drifts.whisplay_ui import check_action
    cfg = WhisplayConfig(enabled=True, voice=False, button_short="repeat_voice", button_long="brightness",
                         button_double="calibrate")
    calls = []
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True, hooks={"calibrate": lambda: calls.append("cal")})
    ok = st()
    ui.handle("short", ok, 5.0)
    assert ui.presses[-1][2] == "nothing to repeat"
    ui.handle("long", ok, 5.2)
    assert ui.brightness == 100 and ui.board.backlight == 100
    ui.handle("double", ok, 5.3)
    assert calls == ["cal"]
    with pytest.raises(ValueError):
        check_action("explode")
    # older config.toml files: page / assistant actions are retired, not errors
    old = WhisplayUI(WhisplayConfig(button_short="next_page", button_long="page:devices", button_double="ai"),
                     board=SimBoard(), sim=True)
    assert {old.actions[k] for k in ("short", "long", "double")} == {"none"}


def test_alert_press_always_acknowledges():
    cfg = WhisplayConfig(enabled=True, voice=False, button_short="brightness", button_double="calibrate")
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True)
    alert = st(30, "LOW", alert=True)
    ui.handle("double", alert, 10.0)
    assert ui.presses[-1][2] == "acknowledge" and ui.brightness == cfg.brightness
    ui.handle("short", alert, 11.0)
    assert ui.presses[-1][2] == "acknowledge"


def test_button_events_flow_through_tick():
    board = SimBoard()
    ui = WhisplayUI(WhisplayConfig(enabled=True, voice=False, double_s=0.4, button_short="brightness"),
                    board=board, sim=True)
    ui.tick(st(), 0.0)
    board._press(); board._release()                               # real callbacks, monotonic time
    import time as _t
    _t.sleep(0.5)
    ui.tick(st(), _t.monotonic())
    assert ui.presses[-1][1] == "short" and ui.brightness == 100


def test_joystick_centre_is_the_button_up_down_is_brightness():
    ui = WhisplayUI(WhisplayConfig(enabled=True, voice=False, button_short="brightness"), board=SimBoard(), sim=True)
    ui.board._joy("down"); ui.board._joy("center")
    ui.tick(st(), 5.0)
    assert [p[2] for p in ui.presses] == ["brightness 50", "brightness 70"]
    ui.board._joy("up"); ui.board._joy("left")
    ui.tick(st(), 5.2)
    assert ui.brightness == 100 and ui.board.backlight == 100


def test_brightness_button_steps_and_is_remembered(tmp_path):
    state = tmp_path / "whisplay_state.json"
    cfg = WhisplayConfig(enabled=True, voice=False)                         # defaults: short press = brightness
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True, state_path=state)
    assert ui.brightness == 70 and ui.board.backlight == 70                 # first start: config value
    seen = []
    for i in range(5):
        ui.handle("short", st(), 5.0 + i)
        seen.append(ui.brightness)
    assert seen == [100, 10, 30, 50, 70]                                    # cycles round, 10 % for night
    assert ui.banner == "Brightness 70%" and ui.board.backlight == 70
    ui.handle("short", st(), 11.0)
    again = WhisplayUI(cfg, board=SimBoard(), sim=True, state_path=state)   # restart: kept
    assert again.brightness == 100 and again.board.backlight == 100
    assert again.do("brightness_up", st(), 12.0) == "brightness 100"        # up / down stop at the ends
    for _ in range(6):
        again.do("brightness_down", st(), 13.0)
    assert again.brightness == 10
    ui.handle("short", st(30, "LOW", alert=True), 14.0)                     # during an alert: acknowledge,
    assert ui.presses[-1][2] == "acknowledge" and ui.brightness == 100      # brightness unchanged
    off = WhisplayUI(WhisplayConfig(remember_brightness=False), board=SimBoard(), sim=True, state_path=state)
    assert off.brightness == 70
    assert WhisplayUI(cfg, board=SimBoard(), sim=True).state_path is None    # simulation never writes


def test_close_turns_the_hat_off():
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
    ui.close()
    assert ui.board.closed


def test_bringup_check_runs_simulated(tmp_path):
    from drifts.whisplay_check import main
    main(["--hw", "--sim", "--out", str(tmp_path), "--button-s", "6"])
    report = (tmp_path / "whisplay_check_report.txt").read_text()
    for name in ("Screen", "RGB LED", "Button short press", "Button long press", "Button double press"):
        line = next(l for l in report.splitlines() if name in l)
        assert line.startswith("PASS"), line
    assert len(list(tmp_path.glob("whisplay_check_*.png"))) >= 6


# ---------------------------------------------------------------- mounting and the sound driver
def test_rotation_turns_the_picture_clockwise():
    from PIL import Image
    from drifts.whisplay_ui import orient
    img = Image.new("RGB", (W, H), (0, 0, 0))
    img.paste((255, 0, 0), (0, H - 20, W, H))                         # a red strip along the bottom
    assert orient(img, 0) is img
    up = orient(img, 180)
    assert up.size == (W, H) and up.getpixel((W // 2, 5)) == (255, 0, 0)          # bottom -> top
    cw = orient(img, 90)
    assert cw.size == (W, H)                                          # still the panel's 240 x 280
    assert cw.getpixel((5, H // 2))[0] > 200                          # 90 clockwise: bottom -> left side
    assert cw.getpixel((W - 5, H // 2))[0] < 50
    ccw = orient(img, 270)
    assert ccw.getpixel((W - 5, H // 2))[0] > 200                     # 270: bottom -> right side
    import pytest as _p
    from drifts.whisplay_ui import HatBoard
    with _p.raises(ValueError):
        HatBoard.__init__(HatBoard.__new__(HatBoard), "/nowhere", rotate=45)   # checked before the driver loads


def test_sound_card_hint_spots_a_kernel_update(tmp_path):
    from drifts.whisplay_check import DRIVER_KO, sound_card_hint
    d = tmp_path / "6.18.39+rpt-rpi-v8" / "kernel" / "sound" / "soc" / "codecs"
    d.mkdir(parents=True)
    (d / DRIVER_KO).write_bytes(b"")
    msg = sound_card_hint(tmp_path, running="6.18.60+rpt-rpi-v8")
    assert "built for kernel 6.18.39+rpt-rpi-v8" in msg and "install_driver.sh" in msg
    assert sound_card_hint(tmp_path / "none", running="6.18.60").startswith("not found")


def test_speaker_uses_the_default_device_and_falls_back(monkeypatch):
    """The ES8389 codec refuses 22.05 kHz on plughw:; PiSugar's "default" resamples to 48 kHz."""
    from drifts import whisplay_ui as wu
    assert WhisplayConfig().audio_device == "default" and load_config().whisplay.audio_device == "default"
    calls = []

    class Proc:
        def __init__(self, args, **kw):
            calls.append(args[3])                                 # the -D device
            self.rc = 1 if args[3].startswith("plughw") else 0

        def poll(self):
            return self.rc

    monkeypatch.setattr(wu.subprocess, "Popen", Proc)
    sp = wu.Speaker("plughw:CARD=whisplaysound")
    sp.ok = True
    sp.play("TEST", 0.0)
    assert calls == ["plughw:CARD=whisplaysound"]
    assert sp.playing(0.1) and sp.device == "default" and calls[-1] == "default"   # retried on "default"
    sp.play("READY", 5.0)
    assert calls[-1] == "default"                                 # and stays there


def test_demo_uses_the_mount_settings(tmp_path, monkeypatch):
    """--demo / --browse read config.toml's [whisplay] (rotate = 90 on our mount), not defaults."""
    from drifts import config as config_mod
    from drifts.whisplay_ui import demo_config
    toml = tmp_path / "config.toml"
    toml.write_text('[whisplay]\nenabled = false\nrotate = 90\naudio_device = "default"\nbrightness = 40\n')
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", toml)
    cfg = demo_config("/opt/whisplay")
    assert cfg.rotate == 90 and cfg.audio_device == "default" and cfg.brightness == 40
    assert cfg.enabled and cfg.driver_dir == "/opt/whisplay"


# ---------------------------------------------------------------- shutdown by holding the button
def test_button_hold_event():
    b = ButtonDecoder(long_s=1.5, double_s=0.0, hold_s=5.0)
    b.press(0.0)
    assert b.poll(2.0) == [] and b.held_for(2.0) == 2.0              # long waits for the release
    assert b.poll(5.1) == ["hold"]                                   # fires while still held
    assert b.release(6.0) is None and b.poll(6.1) == [] and b.held_for(6.1) == 0.0
    b.press(10.0)
    assert b.release(12.0) == "long"                                 # 1.5-5 s: a long press, on release
    b.press(20.0)
    assert b.release(20.2) == "short"
    nb = ButtonDecoder(long_s=1.5)                                   # no hold: long fires while held, as before
    nb.press(0.0)
    assert nb.poll(1.6) == ["long"]


def _ui(**kw):
    calls = []
    cfg = WhisplayConfig(enabled=True, voice=False, **kw)
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True, hooks={"shutdown": lambda: calls.append("off")})
    return ui, calls


def test_hold_five_seconds_shuts_down_safely():
    ui, calls = _ui()
    ok = st(90.0, spd=0)
    ui.tick(ok, 0.0)
    ui.button.press(10.0)
    ui.tick(ok, 12.0)
    assert ui.banner == "Hold to shut down: 3"                       # counting down while held
    ui.tick(ok, 15.1)                                                # 5 s: shutting down
    assert ui.view(ok, True, 15.2) == "shutdown" and ui.board.rgb == (60, 0, 0) and calls == []
    ui.tick(ok, 18.2)                                                # after SHUTDOWN_S: powered off
    assert calls == ["off"] and ui.shutdown_done
    ui.tick(ok, 20.0)
    assert calls == ["off"]                                          # only once


def test_no_shutdown_during_an_alert_or_while_moving():
    ui, calls = _ui()
    alert = st(30, "LOW", alert=True)
    assert ui.do("shutdown", alert, 1.0) == "shutdown refused: alert" and ui.banner == "Not during an alert"
    assert ui.do("shutdown", st(90.0, spd=60), 2.0) == "shutdown refused: moving"
    assert ui.shutdown_at is None
    ui.tick(st(90.0), 10.0)
    assert calls == []


def test_failed_shutdown_returns_to_normal():
    cfg = WhisplayConfig(enabled=True, voice=False)
    ui = WhisplayUI(cfg, board=SimBoard(), sim=True, hooks={"shutdown": lambda: "sudo: a password is required"})
    ui.do("shutdown", st(), 1.0)
    ui.tick(st(), 5.0)
    assert ui.shutdown_at is None and ui.banner == "Shutdown not allowed"
    assert ui.view(st(), True, 5.1) == "score"


def test_hold_can_be_turned_off():
    ui, calls = _ui(button_hold="none")
    assert ui.button.hold_s is None
    ui.button.press(0.0)
    ui.tick(st(), 6.0)
    assert ui.shutdown_at is None and calls == []


# ---------------------------------------------------------------- the welcome artwork and voice
def test_welcome_shows_the_artwork_and_falls_back_to_bars(monkeypatch):
    from drifts import whisplay_ui as wu
    img = wu.render(st(), 0.0, "welcome")
    assert img.size == (W, H)
    r, g, b = img.getpixel((W // 2, 8))                                # the maroon DRIFTS bar
    assert r > g and r > b and r < 160
    assert img.getpixel((8, 150)) == (255, 255, 255)                   # white body around the logo
    red = sum(1 for x in range(40, 200) for y in range(50, 200) if (lambda p: p[0] > 90 and p[1] < 60)(img.getpixel((x, y))))
    assert red > 1500                                                  # the red globe and road
    monkeypatch.setattr(wu, "_welcome_cache", {"logo": None})          # no logo file: the colour bars
    bars = wu.render(st(), 0.0, "welcome")
    assert bars.getpixel((5, 120)) == (255, 255, 255) and bars.getpixel((W - 5, 120))[2] > 200


def test_welcome_voice_plays_once_at_start_and_no_ready_line():
    ui = WhisplayUI(WhisplayConfig(enabled=True), board=SimBoard(), sim=True)
    for t in (0.0, 0.5, 2.0, 5.0, 9.0):
        ui.tick(st(), t)
    said = [n for _, n in ui.speaker.played]
    assert said[0] == "WELCOME" and said.count("WELCOME") == 1 and "READY" not in said
    assert ui.view(st(), booted=False, now=0.1) == "welcome"


def test_dashboard_redraws_are_limited():
    """Numbers changing every tick redraw the screen at most redraw_hz times a second
    (each redraw costs the Pi Zero's face camera CPU); a new view still shows at once."""
    board = SimBoard()
    shown = []
    orig = board.show
    board.show = lambda img: (shown.append(img), orig(img))
    ui = WhisplayUI(WhisplayConfig(enabled=True, voice=False, redraw_hz=2.0), board=board, sim=True)
    ui.tick(st(), 0.0)
    n0 = len(shown)
    t = 5.0
    for i in range(30):                              # 3 s of 0.1 s ticks, score changing every tick
        ui.tick(demo_state(60 + i % 2), t)
        t += 0.1
    assert len(shown) - n0 <= 8                      # ~2/s plus the switch to the score view
    unlimited = WhisplayUI(WhisplayConfig(enabled=True, voice=False, redraw_hz=0), board=SimBoard(), sim=True)
    drawn = []
    ob = unlimited.board.show
    unlimited.board.show = lambda img: (drawn.append(img), ob(img))
    t = 5.0
    unlimited.tick(st(), 0.0)
    for i in range(30):
        unlimited.tick(demo_state(60 + i % 2), t)
        t += 0.1
    assert len(drawn) > len(shown) - n0 + 10         # without the limit it redraws every tick


def test_welcome_new_logo_portrait_and_landscape():
    from drifts.whisplay_ui import orient, welcome_frame, welcome_logo
    assert welcome_logo() is not None                                    # assets/drifts_logo_full.png
    st = state_from_status({}, linked=False, fresh=False)
    port = render(st, 0, "welcome", ctx={"boot_progress": 0.5})
    land = render(st, 0, "welcome", ctx={"boot_progress": 0.5, "landscape": True})
    assert port.size == (W, H) and land.size == (H, W)                   # drawn sideways-native, not shrunk
    assert port.getpixel((W // 2, 120)) != port.getpixel((W // 2, 20))   # logo under the maroon bar
    panel = orient(land, 90)                                             # rotate = 90: clockwise onto the panel
    assert panel.size == (W, H)
    assert panel.getpixel((W - 1 - 10, 20)) == land.getpixel((20, 10))   # top-left of the picture -> top-right
    assert orient(port, 90).size == (W, H)                               # other screens: shrunk as before
    assert welcome_frame(0.0).size == (W, H) and welcome_frame(1.0, landscape=True).size == (H, W)


def test_lcd_welcome_is_landscape_when_rotated():
    ui = WhisplayUI(WhisplayConfig(enabled=True, rotate=90), board=SimBoard(), sim=True)
    ui.tick(state_from_status({}, linked=False, fresh=False), 0.0)
    assert ui.board.frame.size == (H, W)                                  # the HAT board turns it with orient()


def test_landscape_bar_spans_the_full_280_width():
    import drifts.whisplay_ui as wu
    from drifts.whisplay_ui import demo_state, orient
    for view, extra in (("score", {}), ("calibration", {"calib_done": "quick"}),
                        ("awake", {"awake": {"left": 5.0, "window": 10.0}})):
        img = render(demo_state(66), 0, view, ctx=dict(extra, landscape=True))
        assert img.size == (H, W), view
        for x in (2, H // 2, H - 3):                                    # maroon from edge to edge
            r, g, b = img.getpixel((x, 4))
            assert r > g + 40 and r > b + 20, (view, x, (r, g, b))
        assert orient(img, 90).size == (W, H)                           # turned onto the panel, not shrunk
    face = render(demo_state(92), 0, "face", ctx={"landscape": True,
                  "face": {"img": wu._sample_face(), "ok": True, "hint": "Face in frame"}})
    assert face.size == (H, W) and face.getpixel((3, 80)) != wu.BG      # camera reaches the left edge


def test_lcd_draws_landscape_after_the_welcome_when_rotated():
    ui = WhisplayUI(WhisplayConfig(enabled=True, rotate=90, face_check=False), board=SimBoard(), sim=True)
    ui.tick(st(), 0.0)
    ui.tick(st(), 5.0)                                                  # past the welcome: the score
    assert ui.view(st(), True, 5.0) == "score" and ui.board.frame.size == (H, W)
    portrait = WhisplayUI(WhisplayConfig(enabled=True, rotate=0, face_check=False), board=SimBoard(), sim=True)
    portrait.tick(st(), 0.0)
    portrait.tick(st(), 5.0)
    assert portrait.board.frame.size == (W, H)                         # rotate 0: portrait as before


def test_no_driving_module_uses_the_pi_score():
    from drifts.ui_model import state_from_live
    now = 1000.0
    base = {"esp": {"link": "disconnected"}, "eye": {"state": "open", "score": 88}, "pose": {}}
    s = state_from_live(base, now=now)
    assert s.score == 88 and s.band == "normal" and not s.esp_linked
    s = state_from_live({**base, "eye": {"state": "closed", "score": 40}, "drowsy_sent": True}, now=now)
    assert s.band == "high" and s.alert
    s = state_from_live({**base, "esp": {"link": "disconnected", "pi_out": {"alert": True}}}, now=now)
    assert s.alert
    s = state_from_live({**base, "eye": {"state": "no_face", "score": None}}, now=now)
    assert s.band == "unavailable"


def test_no_score_screen_never_mentions_the_esp32():
    from drifts.whisplay_ui import _score_rows
    from drifts.ui_model import BANDS
    s = st(None, linked=False)
    text = " ".join(t for _, t in _score_rows(s)) + BANDS["unavailable"]["subtitle"]
    assert "ESP" not in text.upper()


# ---- steady backlight (lgpio PWM instead of the driver's Python SoftPWM: no flicker)
class FakeLg:
    def __init__(self, busy=False):
        self.busy, self.level, self.pwm, self.closed = busy, {}, {}, False

    def gpiochip_open(self, chip): return 7
    def gpio_claim_output(self, h, pin, level):
        if self.busy:
            raise RuntimeError("GPIO busy")
        self.level[pin] = level
    def gpio_write(self, h, pin, level): self.level[pin] = level
    def tx_pwm(self, h, pin, hz, duty):
        if hz: self.pwm[pin] = (hz, duty)
        elif pin not in self.pwm: raise RuntimeError("bad PWM micros")   # real lgpio: stopping an idle pin
        else: self.pwm.pop(pin, None)
    def gpiochip_close(self, h): self.closed = True


class FakeSoftPWM:
    stopped = False
    def stop(self): self.stopped = True


class FakeLine:
    released = False
    def release(self): self.released = True


class FakeDriver:
    LED_PIN = 22
    def __init__(self):
        self.backlight_mode, self.backlight_pwm = True, FakeSoftPWM()
        self._gpio_lines = {22: FakeLine()}


def test_backlight_moves_to_lgpio_pwm():
    from drifts.whisplay_ui import take_backlight
    drv, lg = FakeDriver(), FakeLg()
    soft, line = drv.backlight_pwm, drv._gpio_lines[22]
    bl = take_backlight(drv, lg)
    assert soft.stopped and line.released and drv.backlight_mode is False and drv.backlight_pwm is None
    bl.set(70)
    assert lg.pwm[22] == (2000, 30)                  # LOW = on: 30 % of the time off
    bl.set(100)
    assert 22 not in lg.pwm and lg.level[22] == 0    # fully on, no PWM
    bl.set(0)
    assert lg.level[22] == 1
    bl.close()
    assert lg.closed and lg.level[22] == 1


def test_backlight_falls_back_to_on_off_when_pin_busy():
    from drifts.whisplay_ui import take_backlight
    drv = FakeDriver()
    assert take_backlight(drv, FakeLg(busy=True)) is None
    assert drv.backlight_mode is False               # the driver switches on / off: no flicker either


# ---- dimming in the picture: the backlight stays fully on (no PWM, no flicker)
def test_dim_image_darkens_by_gamma():
    from PIL import Image
    from drifts.whisplay_ui import dim_image
    img = Image.new("RGB", (4, 4), (255, 255, 255))
    assert dim_image(img, 100) is img
    v = {p: dim_image(img, p).getpixel((0, 0))[0] for p in (10, 30, 70)}
    assert v[10] < v[30] < v[70] < 255
    assert 85 <= v[10] <= 95                         # 10 % of the light = about 35 % of the value


class FakeDrv:
    def __init__(self): self.drawn, self.bl = [], []
    def draw_image(self, x, y, w, h, data): self.drawn.append(data)
    def set_backlight(self, p): self.bl.append(p)


def test_image_dimming_keeps_backlight_on_and_redraws():
    from PIL import Image
    from drifts.whisplay_ui import HatBoard
    hb = HatBoard.__new__(HatBoard)
    hb.b, hb.backlight, hb.rotate = FakeDrv(), None, 0
    hb.dimming, hb.level, hb._last = "image", 100, None
    hb.show(Image.new("RGB", (240, 280), (255, 255, 255)))
    bright = hb.b.drawn[-1]
    hb.set_backlight(30)
    assert hb.b.bl[-1] == 100 and len(hb.b.drawn) == 2 and hb.b.drawn[-1] != bright
    hb.set_backlight(0)
    assert hb.b.bl[-1] == 0


def test_backlight_full_on_at_start_without_pwm():
    """The Pi's lgpio rejects stopping a PWM that never ran ("bad PWM micros"): starting at
    100 % (image dimming) must not touch tx_pwm, or the screen doesn't start at all."""
    from drifts.whisplay_ui import take_backlight
    drv, lg = FakeDriver(), FakeLg()
    bl = take_backlight(drv, lg)
    bl.set(100)
    assert lg.level[22] == 0 and 22 not in lg.pwm
    bl.set(0)
    assert lg.level[22] == 1
    bl.set(100); bl.set(40); bl.set(100)             # PWM started, then stopped cleanly
    assert 22 not in lg.pwm and lg.level[22] == 0
    bl.close()
    assert lg.closed and lg.level[22] == 1


def test_hat_backlight_falls_back_to_driver_if_lgpio_fails():
    from drifts.whisplay_ui import HatBoard

    class BadLight:
        closed = False
        def set(self, pct): raise RuntimeError("bad PWM micros")
        def close(self): self.closed = True

    class Drv:
        def __init__(self): self.bl = []
        def set_backlight(self, p): self.bl.append(p)
        def draw_image(self, *a): pass

    hb = HatBoard.__new__(HatBoard)
    hb.dimming, hb.level, hb._last, hb.rotate = "image", 100, None, 0
    hb.b, bad = Drv(), BadLight()
    hb.backlight = bad
    hb.set_backlight(70)                             # must not raise: the screen keeps working
    assert hb.backlight is None and bad.closed and hb.b.bl == [100]
