# DRIFTS Android app (APK)

The phone app in `Raspberry/drifts/app/` is the only source. This folder wraps it
with [Capacitor](https://capacitorjs.com) into an Android app. GitHub builds the
APK (`.github/workflows/android-apk.yml`):

- **Releases:** https://github.com/KendracNguyen/DRIFTS/releases, look for
  **DRIFTS Android app**, file `DRIFTS-<version>.apk`
- **A pull request's build:** its Checks tab → *Android APK* → Artifacts

## Install on a phone

1. Open the release page on the phone and download `DRIFTS-<version>.apk`.
2. Tap it. Android asks to allow "install unknown apps" for the browser: allow it.
3. Open **DRIFTS**. Allow the camera and location when asked (phone camera face
   check, GPS speed).

## Connect to the Pi

The app runs from the phone, so it needs the Pi's address:

- Phone on the **same Wi-Fi / hotspot** as the Pi. For the car, see
  [`../Docs/road-trip-hotspot.md`](../Docs/road-trip-hotspot.md).
- **Profile → DRIFTS Module Address** (shown only in the app). Default
  `drifts.local:8080`. If it doesn't connect, type the Pi's IP and port, e.g.
  `10.0.0.42:8080` (`hostname -I` on the Pi shows it).
- Connected: the Sensors tab's Outputs card shows *Via Raspberry Pi → ESP32*,
  and the camera comes from the Pi.

Without a Pi the app still works on its own (phone sensors and camera), like the
web version.

## Updates

The APK is **debug-signed** (no Play Store). If installing a newer build says
"App not installed", uninstall DRIFTS first, then install the new one. Your
Profile Name is stored in the app, so it is reset by an uninstall.

To change the version shown in Android's app info, edit `version` in
`package.json`; each version gets its own release.

## Build it yourself (optional)

Needs Node 22+, JDK 21 and the Android SDK (Android Studio).

```bash
cd Android
npm install
node prepare-web.mjs && npx cap add android && node patch-android.mjs
npx capacitor-assets generate --android --iconBackgroundColor '#FFFFFF'
npx cap sync android
cd android && ./gradlew assembleDebug      # app/build/outputs/apk/debug/app-debug.apk
```

## iPhone

Not built here: an iOS app needs a Mac with Xcode, and an Apple Developer account
to share it (TestFlight / App Store). On iPhone, open the Pi's page in Safari
(`http://drifts.local:8080/app/`) and use Share → Add to Home Screen.
