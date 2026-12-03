# Plan: drive the buzzer and vibration motors from the Pi

**Goal:** move the alert outputs off the ESP32 and onto the Pi Zero 2 W. Three
wires move: **motor data**, **buzzer data** and **shared ground**. After the
move the Pi sounds the alert itself, with or without an ESP32 attached.

**Status:** software done (`Raspberry/drifts/actuators.py`, `config.toml [alert]`,
`outputs = "pi"`). Wiring and the bench tests in section 5 are next. The ESP32
firmware switch (section 4) isn't done: its old output pins are simply left
unwired.

---

## 1. Pins

The Whisplay HAT uses most of the header. On the **plain** HAT (no joystick)
GPIO 5, 6, 12, 13, 16 and 26 are free (`whisplay-hat.md`). GPIO 12 and 13 are
the Pi's hardware PWM pins, so they give a clean motor duty and buzzer tone.

| Wire | From (Pi) | To | Notes |
| --- | --- | --- | --- |
| **Motor data** | **Pin 32, GPIO 12** (PWM0) | IN of all 4 motor modules, through R1 100 Ω | Keep R2 10 kΩ from IN to GND: the motors stay off while the Pi boots |
| **Buzzer data** | **Pin 33, GPIO 13** (PWM1) | Buzzer module signal, through 100 Ω | Add a **10 kΩ pull-up to 3V3**: the module is LOW-trigger (`BUZZER_ACTIVE_LOW`) and would beep while the Pi boots |
| **Ground** | **Pin 34, GND** (right next to 32/33) | The motor modules' and buzzer's GND | One common ground with the Pi |

If the HAT is the **Joy** variant, GPIO 12/13 are the joystick. Use **pin 36,
GPIO 16** for the motors instead, and GPIO 26 is also taken, so the buzzer
needs GPIO 7 (pin 26). That means changing `dtparam=spi=on` to
`dtoverlay=spi0-1cs` so the LCD's SPI driver releases GPIO 7. Both are software
PWM, which is fine for motors and an active buzzer.

**Power isn't one of the three wires.** The motors' VCC stays on 5V and the
buzzer's VCC on 3V3, as now. If the ESP32 is removed, take them straight from
the Pi: 5V from pin 4, 3V3 from pin 17. Keep C1 (470–1000 µF) across the motor
5V.

Both signals are 3.3 V logic and only feed module inputs (a few mA), so a Pi
GPIO can drive them safely. **Never wire a motor or the bare piezo's full
current straight to a GPIO.**

## 2. Boot and failure safety

Today the ESP32 switches its outputs off if the Pi goes quiet. On the Pi the
same protection comes from:

1. **The resistors:** a 10 kΩ pull-down on motor IN and a 10 kΩ pull-up on the
   buzzer keep both quiet before any software runs.
2. **`/boot/firmware/config.txt`:** add `gpio=12=op,dl` and `gpio=13=op,dh` so
   the firmware drives both "off" from the first second of boot.
3. **The service:** add `ExecStopPost` in `deploy/drifts.service` to set both
   pins off whenever the program stops or crashes
   (`pinctrl set 12 op dl; pinctrl set 13 op dh`).
4. **A watchdog in the code:** no alert lasts longer than a set maximum
   (for example 30 s) without a fresh DROWSY.

## 3. Software changes (Pi)

| Change | Where |
| --- | --- |
| New `drifts/actuators.py`: `PiActuators` with `alert(on)`, `test(motor_ms, buzzer_ms)` and `beep()`. Uses `lgpio` (preinstalled on Pi OS Bookworm): hardware PWM on 12/13, software PWM on the Joy pins. Buzzer active-low; motor duty from config | new file |
| `[alert] outputs = "pi" \| "esp" \| "both"` plus the pin numbers, buzzer kind, motor duty and max alert time | `config.py`, `config.toml` |
| A `send_command` wrapper: DROWSY / NOT_DROWSY / TEST:m:b / BEEP go to `PiActuators` when outputs is `pi` or `both`, and still to the ESP32 link when it's there | `live.py:519`, `live.py:651`, `live.py:906-914` |
| Also fire on the ESP32's own alert (`alert: true` in its 1 Hz status, from OBD / motion) so driving-based alerts still buzz | `live.py` status loop |
| `TEST` buttons in the phone app (Sensors → Interventions) work unchanged: they already call `/test` | none |
| Bench tool: `python -m drifts.actuators --test motor` / `--test buzzer` / `--test both` | `actuators.py` |
| Install step: add the `config.txt` lines and the `ExecStopPost` | `deploy/install.sh`, `deploy/drifts.service` |
| Unit tests for the command routing and the watchdog (fake GPIO) | `tests/test_actuators.py` |

## 4. ESP32 side (if it stays)

- It keeps OBD (BLE), the MPU-6050 and the UART link to the Pi.
- Its GPIO 10/11/18 are left unconnected. Add a `ALERT_OUTPUTS_ON_PI` switch in
  `config.h` so it stops driving those pins (no change in behaviour otherwise).
- Update `pinout.md`, `pinout.csv`, `check_pins.py` and the schematic to the
  new wiring.

## 5. Order of work and tests

1. **Wire on the bench, Pi powered off:** the 3 wires, the 100 Ω resistors, the
   10 kΩ pull-up (buzzer) and the 10 kΩ pull-down (motors). Check
   `wiring-check.md`.
2. **Boot test:** power on. Nothing should buzz or vibrate during boot.
3. **Manual pin test,** with the service stopped (`sudo systemctl stop drifts`):
   - `pinctrl set 12 op dh` → motors run, `pinctrl set 12 op dl` → stop
   - `pinctrl set 13 op dl` → buzzer sounds, `pinctrl set 13 op dh` → quiet
4. **Code:** `actuators.py` plus the routing, then `python -m drifts.actuators --test both`.
5. **Phone app:** Sensors → Interventions → Test for the seat and the audio.
6. **Full chain:** close your eyes in front of the camera. The alert should
   fire within about 1.5 s and stop about 3 s after your eyes open.
7. **Failure test:** start an alert, then `sudo systemctl stop drifts`. Both
   outputs should stop at once.
8. Update the docs (step 3 table) and open a PR.

## 6. Decisions needed

- **Which Whisplay HAT:** plain or Joy? This decides GPIO 12/13 or 16/7.
- **Does the ESP32 stay** (for OBD and motion), or is the Pi the whole system
  for the showcase? If it goes, the motors' 5V and the buzzer's 3V3 come from
  the Pi header (section 1), and the driving score falls back to the phone.
- **Buzzer type:** the 3-pin LOW-trigger module (assumed above) or the bare
  piezo? A bare piezo needs one leg to GND and a PWM tone on GPIO 13.
