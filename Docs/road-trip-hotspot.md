# Road Trip: Use DRIFTS Through a Phone Hotspot

The phone app can show and control DRIFTS only when the phone and the Pi are on
the same network. At home that is the house Wi-Fi. On the road, the driver's
phone hotspot becomes that network: the Pi joins the hotspot, and the phone keeps
its own mobile data.

DRIFTS does not need the phone to work. The camera, the OBD-II dongle, the LCD,
the voice prompts and the buzzer and seat alerts all run on the Pi, and a drive
can be started by saying "Start driving" or pressing the HAT button. The hotspot
adds the live view on the phone and the GPS trip map, which uses the phone's
location.

## 1. Before the trip (team, about 5 minutes)

On the Pi, over SSH from a laptop on the same Wi-Fi:

```bash
cd ~/drifts/Raspberry
bash scripts/wifi.sh add "<hotspot name>"     # asks for the hotspot password
bash scripts/wifi.sh list                     # the hotspot is listed with priority 10
```

- The hotspot name is the phone's name as other devices see it (iPhone:
  Settings › General › About › Name).
- The phone does not need to be nearby when the network is added.
- The password is stored only on the Pi. Never write it into the repository.
- The hotspot gets a higher priority than the home Wi-Fi, so the Pi picks it
  whenever both are in range. The Pi also keeps retrying, so turning the hotspot
  on after the Pi has booted still works.

Then do one test: turn on the hotspot, restart the Pi, and run
`bash scripts/wifi.sh status`. It prints the network the Pi joined and the
address to open on the phone.

## 2. Phone settings (driver, once)

- **iPhone:** Settings › Personal Hotspot › turn on **Allow Others to Join** and
  **Maximize Compatibility**. The Pi Zero 2 W only uses 2.4 GHz Wi-Fi and may not
  see the hotspot without this setting.
- **Android:** Settings › Hotspot. If there is a band setting, choose 2.4 GHz.

## 3. In the car (driver, every drive)

1. Turn on the hotspot before plugging DRIFTS in. On an iPhone, keep the
   Personal Hotspot screen open until the Pi connects. The iPhone shows a
   hotspot indicator once a device has joined.
2. Open **http://drifts.local:8080/app/** in the phone's browser and use Share ›
   Add to Home Screen once. With the Android app, the default address
   `drifts.local:8080` is already set.
3. Start the drive from the phone, by voice or with the HAT button.

## 4. If the phone does not connect

| Symptom | Check |
| --- | --- |
| The Pi never joins | Hotspot on and screen open (iPhone), Maximize Compatibility on, name spelled exactly as in step 1 |
| The page does not load | Some Android phones cannot open `.local` names. Open the Pi's IP address instead, `http://<IP>:8080/app/`, from the hotspot's connected devices list, or the one `wifi.sh status` printed during the test in step 1 (a hotspot usually gives the Pi the same address each time) |
| The page loads but shows no data | Wait for the Pi to finish starting (the LCD shows the start menu), then reload |

The secure web app at `app.driftsdriver.com` cannot reach the Pi on any network
(browsers block an https page from reaching the Pi's http address). Use the
Pi's own page above or the Android app.

## 5. After the trip

The hotspot can stay saved. To remove it:

```bash
bash scripts/wifi.sh remove "<hotspot name>"
```
