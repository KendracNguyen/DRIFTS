"""Load config.toml into simple dataclasses for DRIFTS v2."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "config.toml"


@dataclass
class BleConfig:
    device_name: str = "DRIFTS-ESP32"
    address: str = ""
    reconnect_s: float = 3.0
    service_uuid: str = "DF710001-B5A3-F393-E0A9-E50E24DCCA9E"
    wake_char_uuid: str = "DF710002-B5A3-F393-E0A9-E50E24DCCA9E"
    result_char_uuid: str = "DF710003-B5A3-F393-E0A9-E50E24DCCA9E"
    # ESP32 status JSON (1 Hz): score, level, OBD state. The Whisplay screen shows it.
    status_char_uuid: str = "DF720002-B5A3-F393-E0A9-E50E24DCCA9E"
    # The ESP32 kills its actuators if the Pi goes quiet for longer than
    # its FAILSAFE_MS (3 s). This must stay comfortably below that.
    heartbeat_s: float = 1.0


@dataclass
class LinkConfig:
    """How the Pi reaches the ESP32: "uart" (wired, firmware v21+) or "ble"."""
    kind: str = "uart"
    uart_port: str = "/dev/serial0"            # GPIO 14/15 (pins 8/10)
    uart_baud: int = 115200
    link_s: float = 5.0                        # ESP32 silent this long = link lost


@dataclass
class CameraConfig:
    width: int = 640
    height: int = 480
    fps: int = 10
    # Camera Module 3 (IMX708) focus. "manual" holds lens_position: dioptres,
    # 1 / distance in metres (1.7 = about 0.6 m, the driver's face). "continuous"
    # lets it hunt (it can wander in dim IR light); "auto" focuses once at start.
    # Cameras without autofocus ignore this.
    focus: str = "manual"
    lens_position: float = 1.7
    # How the camera is mounted: 180 = upside down (flipped by the camera's own ISP, no CPU
    # cost). 0 or 180 only: the ISP can't turn the picture 90 degrees.
    rotate: int = 0


@dataclass
class DetectorConfig:
    model_param: str = "model/mobilenetv2_dms.param"
    model_bin: str = "model/mobilenetv2_dms.bin"
    model_onnx: str = "model/mobilenetv2_dms.onnx"
    input_size: int = 224
    conf_threshold: float = 0.5
    drowsy_frame_threshold: int = 3
    max_frames_per_cycle: int = 30


@dataclass
class PowerConfig:
    idle_camera_off: bool = True
    cooldown_s: float = 10.0


@dataclass
class WhisplayConfig:
    """PiSugar Whisplay HAT: screen, RGB LED, speaker, button (drifts/whisplay_ui.py)."""
    enabled: bool = False
    driver_dir: str = "~/Whisplay/runtime"     # PiSugar's driver (install_driver.sh)
    audio_device: str = "default"              # PiSugar's asound.conf: the HAT at 48 kHz (plughw: fails on the ES8389)
    brightness: int = 70                       # 0-100, until the button sets another
    dimming: str = "image"                     # "image": backlight fully on, darker colours (no flicker);
                                               # "pwm": dim the backlight (flickers while the camera runs)
    theme: str = "dark"                        # "dark" or "light" screens, until the button / phone app sets another
    remember_brightness: bool = True           # keep the button's level over restarts (logs/whisplay_state.json)
    voice: bool = True
    repeat_s: float = 60.0                     # Level 2 warning repeats this often
    stale_s: float = 5.0                       # ESP32 status older than this = link lost
    # The side button. Short press: screen brightness (cycles 10/30/50/70/100 %,
    # remembered). Long press: light / dark screens (remembered). Other actions:
    # brightness_up, brightness_down, repeat_voice, calibrate, awake_check (show
    # the awake screen), none. During an alert or the awake check any press
    # confirms "I'm awake" (fixed).
    button_short: str = "brightness"
    button_long: str = "theme"
    button_double: str = "calibrate"
    long_s: float = 1.5                        # held this long = long press
    # Held this long = the "hold" action: shutdown powers the Pi off safely
    # (not during an alert or while moving). "none" turns it off.
    button_hold: str = "shutdown"
    hold_s: float = 5.0
    double_s: float = 0.4                      # second press within this = double press
    joystick: bool = False                     # "Joy" version: 5-way joystick pages through screens
    rotate: int = 0                            # degrees clockwise: 0, 90, 180, 270 (how the screen is mounted)
    # Level 3 check-in: an alert lasting this long shows "Say 'I am awake'" (0 = off)
    awake_after_s: float = 20.0
    awake_window_s: float = 10.0               # how long the screen asks
    redraw_hz: float = 2.0                     # dashboard redraws per second at most (camera time on a Pi Zero); 0 = no limit
    # Start-up after the welcome screen (with the camera, drifts.live --whisplay): the face
    # check and a calibration with the camera on the LCD. The driver's name is set in the app.
    face_check: bool = True
    # Start menu after the welcome screen (with [alert] wait_for_start): the LCD lists the
    # choices and the speaker asks "Say: Start calibration, or: Start driving". The driver
    # answers by voice (Vosk, offline), the button (press = drive, hold = calibrate) or the
    # phone app. No answer in start_menu_auto_s seconds: driving starts with the last
    # calibration (0 = wait). After "I have arrived" the menu returns without the spoken
    # prompt or the auto start.
    start_menu: bool = True
    start_menu_auto_s: float = 30.0
    voice_commands: bool = True                # listen for the spoken choices (needs vosk + its model)


@dataclass
class AlertConfig:
    """Where the seat motors and the buzzer are wired (Hardware/pi-alert-outputs-plan.md).

    "esp": on the ESP32 (GPIO 10 / 11 / 18), the Pi only sends DROWSY.
    "pi":  on the Pi's own GPIOs (drifts/actuators.py); the ESP32 still gets every command.
    """
    outputs: str = "esp"
    motor_pin: int = 12                        # BCM GPIO 12 = pin 32 (plain Whisplay HAT; Joy HAT: 16)
    buzzer_pin: int = 13                       # BCM GPIO 13 = pin 33 (plain Whisplay HAT; Joy HAT: 26 is taken, use 7)
    buzzer_kind: str = "active_low"            # active_low (3-pin LOW-trigger module), active_high, piezo
    buzzer_pattern: str = "beeping"            # during an alert: "beeping" (1 s on / 1 s off) or "constant"
    piezo_hz: int = 4000                       # tone for a bare piezo (buzzer_kind = "piezo")
    motor_duty: int = 100                      # motor strength, % (100 = full, no PWM)
    motor_pwm_hz: int = 200                    # PWM rate when motor_duty < 100
    max_alert_s: float = 20.0                  # an alert stops this long after the last DROWSY
    gpiochip: int = 0                          # /dev/gpiochip0 on a Pi Zero 2 W (Pi 5: 4)
    # No drowsy alert until the driver taps Start Driving in the phone app (POST /session?on=1);
    # until then the LCD says "Hit Start Driving on the app". false = alert whenever the camera runs.
    wait_for_start: bool = True
    # The ESP32's own alert decision (its old score from the Pi's eye scores + OBD / G29) also
    # fires the Pi's motors. Off: the Pi decides alone (its score already has the G29's 30 %).
    follow_esp_alert: bool = False

    def __post_init__(self):
        if self.outputs not in ("esp", "pi"):
            raise ValueError('[alert] outputs must be "esp" or "pi"')
        if self.buzzer_pattern not in ("beeping", "constant"):
            raise ValueError('[alert] buzzer_pattern must be "beeping" or "constant"')


@dataclass
class Config:
    link: LinkConfig = field(default_factory=LinkConfig)
    ble: BleConfig = field(default_factory=BleConfig)
    camera: CameraConfig = field(default_factory=CameraConfig)
    detector: DetectorConfig = field(default_factory=DetectorConfig)
    power: PowerConfig = field(default_factory=PowerConfig)
    whisplay: WhisplayConfig = field(default_factory=WhisplayConfig)
    alert: AlertConfig = field(default_factory=AlertConfig)


# Keys that were removed: still accepted in an older config.toml, and ignored.
RETIRED = {"select_driver", "select_timeout_s"}       # the LCD's spoken Select Driver (removed)


def _fill(cls, data: dict):
    known = {f.name for f in fields(cls)}
    data = {k: v for k, v in data.items() if k not in RETIRED}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"Unknown key(s) in [{cls.__name__}]: {', '.join(sorted(unknown))}")
    return cls(**data)


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG
    if not path.exists():
        return Config()
    try:
        import tomllib                    # Python 3.11+
    except ModuleNotFoundError:           # older laptops: pip install tomli
        import tomli as tomllib
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    cfg = Config()
    for section in fields(Config):
        if section.name in raw:
            section_cls = type(getattr(cfg, section.name))
            setattr(cfg, section.name, _fill(section_cls, raw[section.name]))
    return cfg
