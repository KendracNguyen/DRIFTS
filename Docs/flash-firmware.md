# Flash the ESP32 firmware (no build tools needed)

GitHub builds the firmware on every change to `Esp32/` and puts the file on the
**Releases** page:

**https://github.com/KendracNguyen/DRIFTS/releases/latest**

| File | What it is | Write at |
| --- | --- | --- |
| `drifts_c6_8M_uartchip_vNN.bin` | **The one to flash.** Bootloader + partition table + app | `0x0` |
| `drifts_c6_8M_uartchip_vNN_app.bin` | App only, for a board already running this layout | `0x10000` |
| `SHA256SUMS.txt` | Checksums, to confirm the download | |

For a build of a pull request that is not merged yet: the PR's **Checks** tab →
*ESP32 firmware* → **Artifacts** (a zip with the same files; needs a GitHub login).

Board: **ESP32-C6-WROOM-1 N8** (8 MB flash), USB-C through the CH343 chip.

## Option A: in the browser (Chrome or Edge, nothing to install)

1. Open **https://espressif.github.io/esptool-js/**
2. Baudrate **460800**, click **Connect**, pick the **USB-Enhanced-SERIAL CH343**
   port (not "USB Serial Device", which is the C6's own USB and is unused).
   Not listed: hold **BOOT** while plugging the cable in.
3. Flash Address **0x0**, choose `drifts_c6_8M_uartchip_vNN.bin`, click **Program**.
4. When it says done, unplug and replug the board (or press RESET).

## Option B: command line (Windows, Mac or the Pi)

```powershell
pip install esptool
python -m esptool --chip esp32c6 -p COM5 write-flash 0x0 drifts_c6_8M_uartchip_vNN.bin
```

On Mac / Linux / the Pi the port is `/dev/ttyACM0` or `/dev/ttyUSB0`, not `COM5`.

## Check it

```powershell
python -m serial.tools.miniterm --dtr 0 --rts 0 COM5 115200
```

The boot banner and `STATUS` print the version (e.g. `v26`); it must match the
file name. Keep `--dtr 0 --rts 0`: those lines drive the auto-reset and can hold
the chip in reset with a silent console. Pressing RESET drops the COM port on
this board; reopen the monitor. Without serial: scan for **DRIFTS-ESP32** in
nRF Connect.

## Making a new version

Change the firmware, bump `DRIFTS_FW_VERSION` in `Esp32/drifts_esp32/config.h`,
merge to `main`. The workflow (`.github/workflows/esp32-firmware.yml`) builds it
with the pinned toolchain from [build-and-deploy.md](build-and-deploy.md) and
publishes release `firmware-vNN`. Merging without a version bump replaces the
files in the existing `firmware-vNN` release.
