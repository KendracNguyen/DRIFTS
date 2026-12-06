#!/usr/bin/env bash
# One-time setup on the Pi. Safe to re-run after every deploy.
#   cd ~/drifts/Raspberry && bash deploy/install.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
# Options given on this run (LINK=, WHISPLAY=, MESH=, PI5=, DRIFTS_ARGS=) rewrite the
# start-up options in /etc/default/drifts; a plain re-run keeps that file as it is.
EXPLICIT_OPTS="${LINK:-}${WHISPLAY:-}${MESH:-}${PI5:-}${DRIFTS_ARGS:-}"
USER_NAME="$(whoami)"
cd "$REPO"
echo "==> Installing DRIFTS from $REPO for user $USER_NAME"

echo "==> System packages"
sudo apt-get update -qq
# opencv-data holds the Haar cascades the live dashboard's eye tracker needs
# (python3-opencv alone does not ship them).
sudo apt-get install -y -qq python3-venv python3-picamera2 python3-opencv opencv-data python3-numpy python3-pil fonts-inter fonts-dejavu-core alsa-utils bluez

# Raspberry Pi AI Camera (Sony IMX500): firmware, model zoo and tools.
# Opt in with:  AI_CAMERA=1 bash deploy/install.sh   (takes 10-15 min on a Zero 2 W)
if [ "${AI_CAMERA:-0}" = "1" ]; then
  echo "==> AI Camera packages (imx500-all)"
  sudo apt-get install -y -qq imx500-all
fi

# Link to the ESP32:
#   LINK=auto (default)  the UART wire, with Bluetooth as the fallback (--esp auto).
#                        The Pi's Bluetooth stays on, so the wire uses the Pi's
#                        mini UART (/dev/serial0 -> ttyS0); fine at 115200 baud.
#   LINK=uart            the wire only; Bluetooth off, the wire gets the full UART (ttyAMA0)
#   LINK=ble             Bluetooth only (the old link)
LINK="${LINK:-auto}"
sudo usermod -aG video,gpio,dialout "$USER_NAME"
BOOT_CFG=/boot/firmware/config.txt; [ -f "$BOOT_CFG" ] || BOOT_CFG=/boot/config.txt
if [ "$LINK" = "auto" ]; then
  echo "==> Wired ESP32 link with Bluetooth fallback: UART on GPIO 14/15 (pins 8/10) + Bluetooth"
  CMDLINE=/boot/firmware/cmdline.txt; [ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
  # enable_uart=1 also fixes the core clock, which the mini UART's baud rate needs.
  grep -qxF "enable_uart=1" "$BOOT_CFG" || echo "enable_uart=1" | sudo tee -a "$BOOT_CFG" >/dev/null
  # An earlier LINK=uart install turned Bluetooth off: turn it back on.
  if grep -qxF "dtoverlay=disable-bt" "$BOOT_CFG"; then
    sudo sed -i '/^dtoverlay=disable-bt$/d' "$BOOT_CFG"
    echo "    Removed dtoverlay=disable-bt: Bluetooth is back after the next reboot"
  fi
  if command -v raspi-config >/dev/null; then
    sudo raspi-config nonint do_serial_cons 1 || true
  fi
  sudo sed -i -E 's/ ?console=(serial0|ttyAMA0|ttyS0),[0-9]+//g' "$CMDLINE"
  sudo systemctl disable --now serial-getty@ttyAMA0.service serial-getty@ttyS0.service 2>/dev/null || true
  sudo systemctl enable hciuart 2>/dev/null || true
  sudo systemctl enable --now bluetooth
  sudo rfkill unblock bluetooth || true
  sudo usermod -aG bluetooth "$USER_NAME"
  sed -i 's/^kind = "ble"/kind = "uart"/' config.toml
  echo "    Reboot once for the UART change. Check: ls -l /dev/serial0"
elif [ "$LINK" = "uart" ]; then
  echo "==> Wired ESP32 link: UART on GPIO 14/15 (pins 8/10)"
  CMDLINE=/boot/firmware/cmdline.txt; [ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
  # The full UART (ttyAMA0) on pins 8/10, and the Pi's Bluetooth off: it is
  # no longer needed and it shares the radio with Wi-Fi.
  for line in "enable_uart=1" "dtoverlay=disable-bt"; do
    grep -qxF "$line" "$BOOT_CFG" || echo "$line" | sudo tee -a "$BOOT_CFG" >/dev/null
  done
  # No login console on the serial port: the ESP32 talks there.
  if command -v raspi-config >/dev/null; then
    sudo raspi-config nonint do_serial_cons 1 || true
  fi
  sudo sed -i -E 's/ ?console=(serial0|ttyAMA0|ttyS0),[0-9]+//g' "$CMDLINE"
  sudo systemctl disable --now hciuart 2>/dev/null || true
  sudo systemctl disable --now serial-getty@ttyAMA0.service serial-getty@ttyS0.service 2>/dev/null || true
  echo "    Reboot once for the UART change. Check: ls -l /dev/serial0  (-> ttyAMA0)"
else
  echo "==> BLE ESP32 link: enable Bluetooth"
  sudo systemctl enable --now bluetooth
  sudo rfkill unblock bluetooth || true
  sudo usermod -aG bluetooth "$USER_NAME"
  sed -i 's/^kind = "uart"/kind = "ble"/' config.toml
fi

echo "==> Python virtual environment"
# --system-site-packages lets the venv see apt's picamera2, opencv, and numpy.
if [ ! -d .venv ]; then
  python3 -m venv --system-site-packages .venv
fi
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

# Pi 5 rig (all eight face signals): dms-face + MediaPipe, pinned to the
# commit reviewed for DRIFTS. Opt in with:  PI5=1 bash deploy/install.sh
# MediaPipe goes in with --no-deps (its matplotlib / second OpenCV are not
# needed; see dms-face's requirements-lean.txt). Needs 64-bit Pi OS.
if [ "${PI5:-0}" = "1" ]; then
  DMS_DIR="${DMS_FACE_DIR:-$HOME/dms-face}"
  DMS_COMMIT=7b32c63a2c41554efb2a2f09d8d0a628b9b5630b
  echo "==> dms-face ($DMS_COMMIT) into $DMS_DIR"
  sudo apt-get install -y -qq git
  [ -d "$DMS_DIR/.git" ] || git clone -q https://github.com/youssefmedhat4/dms-face "$DMS_DIR"
  git -C "$DMS_DIR" fetch -q origin
  git -C "$DMS_DIR" checkout -q "$DMS_COMMIT"
  .venv/bin/pip install -q --no-cache-dir --no-deps "mediapipe>=1.0.0"
  .venv/bin/pip install -q --no-cache-dir -r "$DMS_DIR/requirements-lean.txt"
  echo "    Self-test:  .venv/bin/python $DMS_DIR/tests/test_core.py"
  echo "    Calibrate:  cd $DMS_DIR && ~/drifts/.venv/bin/python run.py --calibrate --profile <name> --no-display"
fi

# Face mesh (first model, all eight signals):
# MediaPipe's face landmarker, no calibration profile. Opt in with:
#   MESH=1 bash deploy/install.sh      (64-bit Pi OS; the Pi 5 rig's PI5=1 also works)
# --no-deps keeps out MediaPipe's second OpenCV and audio stack; the four
# packages it does need at import are listed explicitly.
if [ "${MESH:-0}" = "1" ] || [ "${PI5:-0}" = "1" ]; then
  echo "==> MediaPipe face landmarker"
  sudo apt-get install -y -qq python3-matplotlib
  .venv/bin/pip install -q --no-cache-dir --no-deps "mediapipe>=1.0.0"
  .venv/bin/pip install -q --no-cache-dir absl-py flatbuffers certifi
  .venv/bin/python -c "from drifts.facemesh import ensure_model; print('    model:', ensure_model())"
  # MediaPipe 1.x's ARM build needs the CPU's AES instructions; the Pi Zero 2 W,
  # Pi 3 and Pi 4 don't have them. There DRIFTS runs the same face models on
  # OpenCV (drifts/face_cv.py) automatically.
  if [ "$(uname -m)" = "aarch64" ] && ! grep -qw aes /proc/cpuinfo; then
    echo "    This CPU has no AES: the face mesh will run on OpenCV (same models), not MediaPipe"
    # Debian's python3-opencv is built without FlatBuffers, so it can't read
    # TFLite models. The official wheel can (4.10.0.84: the version tested).
    .venv/bin/pip install -q --no-cache-dir "opencv-python-headless==4.10.0.84"
  fi
  echo "    Run:  .venv/bin/python -m drifts.live --face mesh --esp uart"
fi

# Whisplay HAT (driver screen, RGB LED, voice, button): PiSugar's driver.
# Opt in with:  WHISPLAY=1 bash deploy/install.sh   then set [whisplay] enabled = true
if [ "${WHISPLAY:-0}" = "1" ]; then
  echo "==> PiSugar Whisplay HAT driver"
  sudo apt-get install -y -qq git
  [ -d "$HOME/Whisplay/.git" ] || git clone -q --depth 1 https://github.com/PiSugar/Whisplay.git "$HOME/Whisplay"
  (cd "$HOME/Whisplay" && git pull -q --ff-only || true; sudo bash install_driver.sh)
  # PiSugar's driver uses gpiod + spidev; the venv sees apt's copies (--system-site-packages)
  sudo apt-get install -y -qq python3-libgpiod python3-spidev
  .venv/bin/python -c "import gpiod, spidev" 2>/dev/null || .venv/bin/pip install -q spidev gpiod
  sudo usermod -aG gpio,spi,audio "$USER_NAME"
  # espeak-ng: the Outputs card's voice test says "Test" on the HAT speaker
  sudo apt-get install -y -qq espeak-ng
  # The LCD's spoken start menu: Vosk + its small offline model (the button and app work without)
  bash deploy/install_voice.sh || echo "    Speech for the start menu not installed: re-run deploy/install_voice.sh later"
  # The live service drives the screen (--whisplay)
  sed -i '/^\[whisplay\]/,/^\[/ s/^enabled = false/enabled = true/' config.toml
  # The HAT button held 5 s powers the Pi off (drifts/whisplay_ui.py): allow
  # exactly that one command without a password, nothing else.
  SYSTEMCTL="$(command -v systemctl)"
  echo "$USER_NAME ALL=(root) NOPASSWD: $SYSTEMCTL poweroff" | sudo tee /etc/sudoers.d/drifts-poweroff >/dev/null
  sudo chmod 440 /etc/sudoers.d/drifts-poweroff
  sudo visudo -cf /etc/sudoers.d/drifts-poweroff >/dev/null || sudo rm -f /etc/sudoers.d/drifts-poweroff
  # PiSugar's app launcher and AI chatbot take over the HAT: keep them off
  sudo systemctl disable --now whisplay-daemon.service chatbot.service 2>/dev/null || true
  echo "    Reboot, then:  .venv/bin/python -m drifts.whisplay_check --hw"
fi

echo "==> Alert outputs (config.toml [alert])"
# outputs = "pi": hold the motor pin LOW and the buzzer pin "quiet" from the first second
# of boot, before DRIFTS starts (Hardware/pi-alert-outputs-plan.md). Old lines are replaced.
sudo sed -i '/^# drifts-alert-outputs begin$/,/^# drifts-alert-outputs end$/d' "$BOOT_CFG"
ALERT_GPIO=$(.venv/bin/python -c "
from drifts.config import load_config
a = load_config().alert
if a.outputs == 'pi':
    print('# drifts-alert-outputs begin')
    print(f'gpio={a.motor_pin}=op,dl')
    print(f'gpio={a.buzzer_pin}=op,' + ('dh' if a.buzzer_kind == 'active_low' else 'dl'))
    print('# drifts-alert-outputs end')
" 2>/dev/null || true)
if [ -n "$ALERT_GPIO" ]; then
  echo "$ALERT_GPIO" | sudo tee -a "$BOOT_CFG" >/dev/null
  echo "    Motors and buzzer on the Pi; held off at boot:"; echo "$ALERT_GPIO" | sed 's/^/      /'
  echo "    Test (service stopped): .venv/bin/python -m drifts.actuators --test both"
else
  echo "    On the ESP32 (outputs = \"esp\")"
fi

echo "==> Start-up options (/etc/default/drifts)"
if [ -n "$EXPLICIT_OPTS" ] || [ ! -f /etc/default/drifts ]; then
  case "$LINK" in auto) ESP=auto ;; uart) ESP=uart ;; *) ESP=ble ;; esac
  ARGS="--esp $ESP --http-port 8080"
  if [ "${MESH:-0}" = "1" ] || [ "${PI5:-0}" = "1" ]; then ARGS="$ARGS --face mesh"; fi
  if [ "${WHISPLAY:-0}" = "1" ] || grep -A3 '^\[whisplay\]' config.toml | grep -q '^enabled = true'; then
    ARGS="$ARGS --whisplay"
  fi
  ARGS="${DRIFTS_ARGS:-$ARGS}"
  printf '# DRIFTS start-up options (python -m drifts.live ...), read by drifts.service.\n# Change them, then: sudo systemctl restart drifts\nDRIFTS_ARGS="%s"\n' "$ARGS" \
    | sudo tee /etc/default/drifts >/dev/null
  echo "    $ARGS"
else
  echo "    kept: $(grep '^DRIFTS_ARGS' /etc/default/drifts)"
fi

echo "==> systemd service"
sed -e "s|@USER@|$USER_NAME|g" -e "s|@REPO@|$REPO|g" deploy/drifts.service \
  | sudo tee /etc/systemd/system/drifts.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable drifts
sudo systemctl restart drifts

chmod +x scripts/*.sh || true
echo
echo "Done. DRIFTS starts on every boot (python -m drifts.live, options in /etc/default/drifts)."
echo "  Phone app:      http://$(hostname).local:8080/app/"
echo "  Live log:       journalctl -u drifts -f"
echo "  Troubleshoot:   bash scripts/maint.sh on"
