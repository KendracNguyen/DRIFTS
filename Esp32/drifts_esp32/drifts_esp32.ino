/*
  DRIFTS v3 - ESP32 controller
  ============================
  Data path:
    BLE ELM327 dongle  --(BLE central)-->  ESP32
    ESP32  --(UART1 wire, v21)-->  Raspberry Pi Zero 2 W  (WAKE / result / status)
    ESP32  --(BLE peripheral)-->  Raspberry Pi Zero 2 W  (the same, if not wired)
    ESP32  --(BLE peripheral)-->  phone app  (telemetry)

  The ESP32 holds three BLE connections at once. That requires NimBLE
  with MYNEWT_VAL_BLE_MAX_CONNECTIONS >= 4 and the "Huge APP" partition
  scheme. See README_BLE_OBD.md in this folder.

  Serial test commands (115200 baud):
    WAKE          trigger a Pi analysis cycle by hand
    DROWSY        simulate a DROWSY result from the Pi
                  (an alert score below 50, Intervention 2, also starts the alert)
    NOT_DROWSY    simulate a NOT_DROWSY result
    STOP          stop the alert
    TEST:m:b[:DC] drive motor m ms, piezo b ms (DC = 3.3 V across it, silent)
    SWEEP         piezo 4-6 kHz in 100 Hz steps (find the loudest; STOP ends it)
    BEEP          one 1 s beep (also accepted over BLE, e.g. from a phone)
    PATTERN[:s][:M]  repeating 1 s on / 1 s off beeps for s seconds (10 default,
                  max 60); :M adds the motor pulses. STOP ends it
    WATCH         toggle a 1 Hz line of live OBD values
    GYRO          toggle a 5 Hz line of yaw rate and steering reversals
    OBD RESTART   drop the dongle link and rescan from scratch
    OBD MTU ON|OFF, OBD PHY 1M|ANY, OBD OPTIONS   dongle link options
    BRAKE         inject one harsh-brake event
    STATUS        print the current state
    SCORE <n>     force the alert score to n (0-100) for 30 s; SCORE OFF ends it
    EYE:<n>       eye score 0-100, as the Pi will send it (also accepted over BLE)
    DRV:s:t:b     simulator driving sample (reserved for the Logitech G29; stored only)
    I2C SCAN      list every device on the I2C bus (MPU-6050 at 0x68)

  The driver's screen, RGB LED, voice and button are on the Pi Zero's
  Whisplay HAT (Hardware/whisplay-hat.md), fed by this board's 1 Hz
  status over the wire (pi_uart.h) or BLE. This board keeps the buzzer and motors, so the alert
  still works if the Pi is down.
*/

#include "config.h"
#include "actuators.h"
#include "piezo.h"
#include "alertness.h"
#include "ble_hub.h"
#include "pi_uart.h"
#include "obd_ble.h"
#include "trigger.h"
#include "imu.h"
#include "pin_test.h"

static DrivingTrigger drivingTrigger;

enum class SystemState : uint8_t { Idle, WaitingPi, Alerting };

static SystemState state = SystemState::Idle;
static uint32_t stateStartMs = 0;
static uint32_t lastPhoneMs = 0;
static bool watchObd = false;
static uint32_t lastWatchMs = 0;
static const char *piStatus = "idle";

// Alert score: 70 % eye (Pi) + 30 % driving (ESP32 sensors). See alertness.h.
static AlertScore alertScore;
static uint32_t lastScoreMs = 0;
static bool imuPresent = false;
static constexpr uint32_t SCORE_FORCE_MS = 30000;

// Reserved for the Logitech G29 simulator source: latest DRV: sample, stored
// so the message format is fixed now. Not yet turned into a driving score.
static DrvSample lastDrv;
static uint32_t lastDrvMs = 0;
static bool drvAnnounced = false;
static bool rigIgnoredAnnounced = false;   // RIG:<n> while in CAR mode: say so once

// The Pi is one peer, reached over the wire (pi_uart.h) or BLE (ble_hub.h).
static bool piConnected(uint32_t now) { return PiWire.isPiConnected(now) || Hub.isPiConnected(); }
static uint32_t piSilentForMs(uint32_t now) {
    uint32_t a = PiWire.isPiConnected(now) ? PiWire.piSilentForMs(now) : UINT32_MAX;
    uint32_t b = Hub.isPiConnected() ? Hub.piSilentForMs(now) : UINT32_MAX;
    return a < b ? a : b;
}
static void wakePi() { PiWire.wakePi(); Hub.wakePi(); }
static void setPiIdle() { PiWire.setPiIdle(); Hub.setPiIdle(); }

// True while the current alert was started by the alert score itself
// (Intervention 2), not by a DROWSY result from the Pi.
static bool scoreAlert = false;

static void enterIdle(const char *why) {
    scoreAlert = false;
    if (state == SystemState::Alerting || isPinTestActive() || piezoSweepActive()) stopAll();
    state = SystemState::Idle;
    stateStartMs = millis();
    piStatus = "idle";
    if (why != nullptr) Serial.printf("[MAIN] -> IDLE (%s)\n", why);
}

static void enterAlerting() {
    startAlert();
    state = SystemState::Alerting;
    stateStartMs = millis();
    piStatus = "drowsy";
    Serial.println("[MAIN] -> ALERTING");
}

void setup() {
    Serial.begin(115200);
    delay(500);
    Serial.println("\n==================================");
    Serial.println("  DRIFTS firmware " DRIFTS_FW_VERSION " - ESP32-C6");
    Serial.println("==================================");


    initActuators();
    Serial.println("[MAIN] Actuators ready");

    // The IMU supplies harsh-braking events. Without it that condition is
    // disabled rather than silently reporting zero.
    const bool imuOk = Motion.begin();
    imuPresent = imuOk;
    drivingTrigger.setAccelAvailable(imuOk);
    drivingTrigger.setGyroAvailable(imuOk);

    // NimBLEDevice::init() happens inside the hub; the dongle client
    // reuses the same stack, so the hub must come first.
    Hub.init();
    PiWire.init();            // the wired Pi link (UART1), alongside BLE
    Obd.begin();

    if (GATE_BENCH_MODE) {
        Serial.println();
        Serial.println("  ***********************************************");
        Serial.println("  *  GATE_BENCH_MODE = true                     *");
        Serial.println("  *  Speed gate DISABLED. The trigger will fire *");
        Serial.println("  *  at any speed, including parked.            *");
        Serial.println("  *  NOT VALID FOR ROAD DATA. Set false in      *");
        Serial.println("  *  config.h once thresholds are confirmed.    *");
        Serial.println("  ***********************************************");
        Serial.println();
    } else {
        Serial.printf("[MAIN] Speed gate active: %.0f km/h over %.0f%% of the window\n",
                      MIN_SPEED_KPH, GATE_COVERAGE * 100.0f);
    }

    Serial.println("[MAIN] Ready. Commands: WAKE / DROWSY / NOT_DROWSY / STOP / BRAKE / STATUS / TEST:m:b[:DC] / PATTERN[:s][:M] / WATCH / GYRO / OBD RESTART / SCORE n / I2C SCAN / SWEEP / BEEP");
#if PIEZO_SWEEP_TEST
    piezoSweepStart();
#endif
    Serial.println("==================================\n");
    stateStartMs = millis();
}

static void printStatus() {
    const TriggerSnapshot &s = drivingTrigger.snapshot();
    Serial.println("[STATUS] firmware " DRIFTS_FW_VERSION);
    Serial.printf("[STATUS] obd=%s layout=%s %.1f Hz | rpm %.0f (sd %.0f, n %d) "
                  "spd %.0f (sd %.1f, n %d) thr %.0f (sd %.1f, n %d) | "
                  "brakes %d accel=%d steer %d yaw %+.1f | gate=%s | pi=%d phone=%d wire=%d | nodata %lu err %lu ovf %lu\n",
                  Obd.stateName(), Obd.layoutName(), Obd.achievedHz(),
                  s.rpm, s.rpm_stddev, s.rpm_samples,
                  s.speed, s.speed_stddev, s.speed_samples,
                  s.throttle, s.throttle_stddev, s.throttle_samples,
                  s.hard_brake_count, (int)s.accel_available,
                  s.steer_reversal_count, Motion.yawRateDps(),
                  GATE_BENCH_MODE ? "BENCH" : (s.gate_open ? "open" : "closed"),
                  (int)piConnected(millis()), (int)Hub.isPhoneConnected(), (int)PiWire.isPiConnected(millis()),
                  (unsigned long)Obd.noDataCount(), (unsigned long)Obd.errorCount(),
                  (unsigned long)Obd.rxOverflows());
    Serial.printf("[MODE] %s%s\n", alertScore.rigMode() ? "RIG" : "CAR",
                  alertScore.rigMode() ? (alertScore.rigFresh() ? " (rig driving score live)" : " (no RIG:<n> in the last 3 s)") : "");
    if (alertScore.rigFresh())
        Serial.printf("[MODE] rig driving score %.0f: alert = lower of it and the normal score\n", alertScore.rigDriving());
    Serial.printf("[SCORE] alert %.0f (%s) = face %.0f%s x0.7 + driving %.0f x0.3%s%s | "
                  " | system issue: %s\n",
                  alertScore.score(), alertLevelName(alertScore.level()),
                  alertScore.eye(), alertScore.eyeEstimated() ? " (est.)" : "",
                  alertScore.driving(),
                  alertScore.partial() ? " | PARTIAL: no face data, driving only" : "",
                  alertScore.forced() ? " | FORCED by SCORE command" : "",
                  GATE_BENCH_MODE ? "bench mode" : (!imuPresent ? "IMU missing" : "none"));
}

// EYE:<n>, DRV:s:t:b, and the rig messages (RIG ON / RIG OFF / RIG:<n> / EVT:<type>),
// from the Pi or typed on the console.
static bool tryScoreMessage(const String &msg, const char *source) {
    if (msg.equalsIgnoreCase("RIG ON") || msg.equalsIgnoreCase("RIG OFF")) {
        const bool on = msg.equalsIgnoreCase("RIG ON");
        alertScore.setRigMode(on);
        Serial.printf("[MODE] %s mode (from %s)%s\n", on ? "RIG" : "CAR", source,
                      on ? ": G29 driving score can escalate alerts by itself" : "");
        return true;
    }
    int rig = 0;
    if (parseRig(msg.c_str(), &rig)) {
        alertScore.setRigDriving((float)rig, millis());
        if (!alertScore.rigMode() && !rigIgnoredAnnounced) {
            rigIgnoredAnnounced = true;
            Serial.printf("[MODE] RIG:%d from %s ignored: CAR mode (send RIG ON first)\n", rig, source);
        }
        return true;
    }
    if (msg.startsWith("EVT:") || msg.startsWith("evt:")) {
        Serial.printf("[RIG] Driving event from %s: %s\n", source, msg.c_str() + 4);
        return true;
    }
    int eye = 0;
    if (parseEye(msg.c_str(), &eye)) {
        alertScore.setEye((float)eye, millis());
        Serial.printf("[SCORE] Eye score %d from %s\n", eye, source);
        return true;
    }
    DrvSample d;
    if (parseDrv(msg.c_str(), &d)) {
        lastDrv = d;
        lastDrvMs = millis();
        if (!drvAnnounced) {
            drvAnnounced = true;
            Serial.printf("[SCORE] DRV sample from %s (steer %.1f deg, throttle %.0f%%, brake %.0f%%). "
                          "Simulator source not implemented yet: stored only.\n",
                          source, d.steerDeg, d.throttlePct, d.brakePct);
        }
        return true;
    }
    return false;
}

// Driving inputs as ratios of their trigger thresholds (1.0 = at threshold).
// A statistic with too few samples is not trusted, same rule as the trigger.
static DrivingRatios drivingRatios(const TriggerSnapshot &s) {
    DrivingRatios r;
    if (s.gyro_available) r.steer = (float)s.steer_reversal_count / (float)STEER_REVERSAL_TRIGGER;
    if (s.accel_available) r.brake = (float)s.hard_brake_count / (float)BRAKE_EVENT_TRIGGER;
    if (s.rpm_samples >= MIN_SAMPLES_FOR_STAT) r.rpm = s.rpm_stddev / RPM_STDDEV_TRIGGER;
    if (s.speed_samples >= MIN_SAMPLES_FOR_STAT) r.speed = s.speed_stddev / SPEED_STDDEV_TRIGGER;
    if (s.throttle_samples >= MIN_SAMPLES_FOR_STAT) r.throttle = s.throttle_stddev / THROTTLE_STDDEV_TRIGGER;
    return r;
}

// BEEP: one BEEP_MS beep, so a phone or the Pi can prove the buzzer over
// Bluetooth. Ignored while an alert or pin test is running: the buzzer is
// already sounding, and a beep would cut into its on/off pattern.
static bool tryBeep(const String &cmd, const char *source) {
    if (!cmd.equalsIgnoreCase("BEEP")) return false;
    if (isAlertActive() || isPinTestActive()) {
        Serial.printf("[CMD] BEEP from %s ignored: buzzer already in use\n", source);
        return true;
    }
    piezoBeep(PIEZO_FREQ_HZ, BEEP_MS);
    Serial.printf("[CMD] BEEP from %s (%lu ms)\n", source, (unsigned long)BEEP_MS);
    return true;
}

// Runs a TEST:<motor_ms>:<buzzer_ms>[:DC] command from either input.
// Returns false if `cmd` is not a pin-test command.
static bool tryPinTest(const String &cmd, const char *source) {
    PinTestCmd t;
    if (!parsePinTest(cmd.c_str(), MAX_ALERT_MS, &t)) return false;
    if (state != SystemState::Idle) enterIdle("pin test requested");
    Serial.printf("[TEST] Pin test from %s\n", source);
    startPinTest(t.motorMs, t.buzzerMs, t.buzzerDc);
    return true;
}

static void handleSerial() {
    if (!Serial.available()) return;
    String cmd = Serial.readStringUntil('\n');
    cmd.trim();
    if (cmd.isEmpty()) return;

    if (cmd.equalsIgnoreCase("STOP") && isPinTestActive()) {
        stopAll();
        Serial.println("[CMD] Test stopped");
        return;
    }
    if (cmd.equalsIgnoreCase("WAKE")) {
        wakePi();
        state = SystemState::WaitingPi;
        stateStartMs = millis();
        piStatus = "analyzing";
        Serial.println("[CMD] Manual WAKE");
    } else if (cmd.equalsIgnoreCase("DROWSY")) {
        alertScore.onPiResult(true, millis());
        enterAlerting();
    } else if (cmd.equalsIgnoreCase("NOT_DROWSY")) {
        alertScore.onPiResult(false, millis());
        piStatus = "not_drowsy";
        enterIdle("simulated NOT_DROWSY");
    } else if (cmd.equalsIgnoreCase("PATTERN") || cmd.startsWith("PATTERN:") || cmd.startsWith("pattern:")) {
        // PATTERN            10 s of 1 s on / 1 s off beeps
        // PATTERN:30         30 s (1-60)
        // PATTERN:30:M       ... with the motors pulsing too
        long secs = 10;
        bool motors = false;
        if (cmd.length() > 8) {
            String rest = cmd.substring(8);
            int colon = rest.indexOf(':');
            secs = (colon < 0 ? rest : rest.substring(0, colon)).toInt();
            motors = colon >= 0 && rest.substring(colon + 1).equalsIgnoreCase("M");
        }
        if (secs < 1 || secs > 60) {
            Serial.println("[CMD] Usage: PATTERN  or  PATTERN:<1-60 s>  or  PATTERN:<s>:M  (with motors)");
        } else {
            if (state == SystemState::Alerting) enterIdle("pattern test");
            startPatternTest((uint32_t)secs * 1000, motors);
        }
    } else if (tryBeep(cmd, "serial")) {
        // handled
    } else if (cmd.equalsIgnoreCase("SWEEP")) {
        if (state != SystemState::Idle) enterIdle("piezo sweep requested");
        stopAll();
        piezoSweepStart();
    } else if (cmd.equalsIgnoreCase("I2C SCAN")) {
        Motion.i2cScan();

    } else if (cmd.equalsIgnoreCase("SCORE OFF")) {
        alertScore.clearForce();
        Serial.println("[SCORE] Override off");
    } else if (cmd.startsWith("SCORE ") || cmd.startsWith("score ")) {
        String arg = cmd.substring(6);
        arg.trim();
        bool digits = arg.length() >= 1 && arg.length() <= 3;
        for (unsigned i = 0; digits && i < arg.length(); i++) digits = isDigit(arg.charAt(i));
        const int n = digits ? arg.toInt() : -1;
        if (n < 0 || n > 100) {
            Serial.println("[CMD] Usage: SCORE <0-100>  or  SCORE OFF");
        } else {
            alertScore.force((float)n, millis(), SCORE_FORCE_MS);
            Serial.printf("[SCORE] Forced to %d for %lu s (SCORE OFF to end)\n", n,
                          (unsigned long)(SCORE_FORCE_MS / 1000));
        }
    } else if (tryScoreMessage(cmd, "serial")) {
        // handled
    } else if (cmd.equalsIgnoreCase("STOP")) {
        enterIdle("manual STOP");
    } else if (cmd.equalsIgnoreCase("BRAKE")) {
        drivingTrigger.pushBrakeEvent(millis());
        Serial.println("[CMD] Injected brake event");
    } else if (cmd.equalsIgnoreCase("STATUS")) {
        printStatus();
    } else if (cmd.equalsIgnoreCase("GYRO")) {
        Motion.setWatch(!Motion.watching());
        Serial.printf("[CMD] Gyro watch %s\n", Motion.watching() ? "ON (5 Hz)" : "OFF");
    } else if (cmd.equalsIgnoreCase("WATCH")) {
        watchObd = !watchObd;
        Serial.printf("[CMD] OBD watch %s\n", watchObd ? "ON (1 Hz)" : "OFF");
    } else if (cmd.equalsIgnoreCase("OBD RESTART")) {
        Serial.println("[CMD] Restarting the dongle link");
        Obd.restart();
    } else if (cmd.equalsIgnoreCase("OBD MTU ON") || cmd.equalsIgnoreCase("OBD MTU OFF")) {
        Obd.setMtuExchange(cmd.endsWith("ON") || cmd.endsWith("on"));
        Obd.printLinkOptions();
        Serial.println("[CMD] Applies to the next connection. Use OBD RESTART to reconnect now.");
    } else if (cmd.equalsIgnoreCase("OBD PHY 1M") || cmd.equalsIgnoreCase("OBD PHY ANY")) {
        Obd.setPhy1mOnly(cmd.endsWith("1M") || cmd.endsWith("1m"));
        Obd.printLinkOptions();
        Serial.println("[CMD] Applies to the next connection. Use OBD RESTART to reconnect now.");
    } else if (cmd.equalsIgnoreCase("OBD OPTIONS")) {
        Obd.printLinkOptions();
    } else if (tryPinTest(cmd, "serial")) {
        // handled
    } else if (cmd.startsWith("TEST") || cmd.startsWith("test")) {
        Serial.println("[CMD] Usage: TEST:<motor_ms>:<buzzer_ms>[:DC]   e.g. TEST:3000:3000");
    }
}

// One message from the Pi (or a phone over BLE): a result, or a command.
static void handlePiMessage(const String &result, const char *link, uint32_t now) {
    Serial.printf("[MAIN] Pi result (%s): %s\n", link, result.c_str());
    if (result.equalsIgnoreCase("DROWSY")) {
        alertScore.onPiResult(true, now);
        enterAlerting();
    } else if (result.equalsIgnoreCase("NOT_DROWSY")) {
        alertScore.onPiResult(false, now);
        piStatus = "not_drowsy";
        setPiIdle();
        enterIdle("Pi reported NOT_DROWSY");
    } else if (tryBeep(result, link)) {
        // handled
    } else if (tryPinTest(result, "Pi")) {
        // handled
    } else if (tryScoreMessage(result, "Pi")) {
        // handled
    } else {
        Serial.printf("[MAIN] Ignored unknown Pi message: %s\n", result.c_str());
    }
}

void loop() {
    const uint32_t now = millis();

    handleSerial();
    PiWire.service(now);

    // 1. Service the dongle link and feed any new reading into the trigger.
    Obd.service();
    ObdSlot slot;
    while (Obd.takeFresh(&slot)) {
        const ObdValues &v = Obd.values();
        switch (slot) {
            case SLOT_RPM:      drivingTrigger.pushRpm(v.rpm, v.ts_ms[SLOT_RPM]); break;
            case SLOT_SPEED:    drivingTrigger.pushSpeed(v.speed_kph, v.ts_ms[SLOT_SPEED]); break;
            case SLOT_THROTTLE: drivingTrigger.pushThrottle(v.throttle_pct, v.ts_ms[SLOT_THROTTLE]); break;
            default: break;   // engine load is carried for context, not scored
        }
    }

    // 2. Harsh braking comes from the accelerometer.
    if (Motion.service(now)) {
        drivingTrigger.pushBrakeEvent(now);
    }
    // Steering weave comes from the gyro, not OBD: no standard PID carries
    // steering angle, and the gyro runs at 50 Hz against ~1 Hz per PID.
    if (Motion.takeSteeringReversal()) {
        drivingTrigger.pushSteeringReversal(now);
    }

    // 3. Evaluate, and wake the Pi on a rising edge.
    const bool fired = drivingTrigger.evaluate(now);
    const TriggerSnapshot &snap = drivingTrigger.snapshot();

    if (fired && state == SystemState::Idle) {
        Serial.printf("[TRIGGER]%s %s -> waking Pi\n",
                      GATE_BENCH_MODE ? " [BENCH]" : "", snap.reason);
        wakePi();
        state = SystemState::WaitingPi;
        stateStartMs = now;
        piStatus = "analyzing";
    }

    // 4. Results from the Pi, over the wire or BLE.
    while (PiWire.hasResult()) handlePiMessage(PiWire.popResult(), "wire", now);
    while (Hub.hasResult()) handlePiMessage(Hub.popResult(), "BLE", now);

    // 5. The Pi had its chance and did not answer.
    if (state == SystemState::WaitingPi && now - stateStartMs > PI_RESPONSE_TIMEOUT_MS) {
        enterIdle("Pi response timed out");
    }

    // 6. Fail-safe. Restored from v1, where it worked and where losing it
    //    meant a crashed Pi left the motor and buzzer running indefinitely.
    //
    //    It applies ONLY while the Pi is connected. Without this guard a
    //    bench test with no Pi attached kills the alert instantly, because
    //    piSilentForMs() returns UINT32_MAX when the Pi has never been
    //    seen -- which reads as a dead motor driver, not as a fail-safe.
    //    MAX_ALERT_MS still bounds the alert in that case.
    if (state == SystemState::Alerting) {
        if (piConnected(now) && piSilentForMs(now) > FAILSAFE_MS) {
            enterIdle("fail-safe: Pi silent");
        } else if (now - stateStartMs > MAX_ALERT_MS) {
            // An alert must not latch even if the Pi is alive but never
            // sends NOT_DROWSY.
            enterIdle("maximum alert duration reached");
        }
    }

    // Live OBD values for link testing (Tools/obd_link). Field names are
    // parsed by that tool; change both together.
    if (watchObd && now - lastWatchMs >= 1000) {
        lastWatchMs = now;
        const ObdValues &v = Obd.values();
        // age = ms since the newest reading. Values are kept after the link
        // drops, so without this a frozen rpm looks like live data.
        uint32_t newest = 0;
        for (int i = 0; i < SLOT_COUNT; i++) newest = max(newest, v.ts_ms[i]);
        char age[16];
        if (newest == 0) snprintf(age, sizeof(age), "none");
        else snprintf(age, sizeof(age), "%lu", (unsigned long)(now - newest));
        Serial.printf("[WATCH] obd=%s layout=%s hz=%.1f rpm=%.0f spd=%.0f thr=%.1f load=%.1f "
                      "nodata=%lu err=%lu ovf=%lu age=%s%s\n",
                      Obd.stateName(), Obd.layoutName(), Obd.achievedHz(),
                      v.rpm, v.speed_kph, v.throttle_pct, v.load_pct,
                      (unsigned long)Obd.noDataCount(), (unsigned long)Obd.errorCount(),
                      (unsigned long)Obd.rxOverflows(), age,
                      Obd.isPolling() ? "" : " STALE");
    }

    updateActuators();

    // Alert score, once a second.
    if (now - lastScoreMs >= 1000) {
        lastScoreMs = now;
        alertScore.update(drivingRatios(snap), now);

        // Intervention 2 drives the buzzer and motors by itself: a low score
        // from the Pi's EYE:<n> (or the driving score) is enough, no DROWSY
        // result needed. It ends once the score recovers past the hysteresis
        // (level back above LOW). MAX_ALERT_MS still breaks it into 20 s alerts
        // that restart while the score stays low; a stale eye score falls back
        // to driving, so a dead Pi can't keep it going.
        const bool low = alertScore.level() == AlertLevel::Low;
        if (low && state == SystemState::Idle && !isPinTestActive() && !piezoSweepActive()) {
            Serial.printf("[SCORE] Alert score %.0f: Intervention 2 -> buzzer + motors\n", alertScore.score());
            enterAlerting();
            scoreAlert = true;
            piStatus = "score_low";
        } else if (!low && scoreAlert && state == SystemState::Alerting) {
            enterIdle("alert score recovered");
        }
    }


    // 7. Telemetry: the phone and the Pi (Whisplay screen) both read it.
    if (now - lastPhoneMs >= PHONE_UPDATE_MS) {
        lastPhoneMs = now;
        char json[320];
        snprintf(json, sizeof(json),
                 "{\"rpm\":%.0f,\"spd\":%.1f,\"thr\":%.1f,\"g\":%.2f,\"yaw\":%.1f,\"steer\":%d,"
                 "\"obd\":\"%s\",\"hz\":%.1f,\"gate\":\"%s\",\"drv\":\"%s\","
                 "\"pi\":\"%s\",\"alert\":%s,\"test\":%s,"
                 "\"score\":%.0f,\"lvl\":\"%s\",\"part\":%s,\"dscore\":%.0f,"
                 "\"mode\":\"%s\",\"rig\":%.0f}",
                 snap.rpm, snap.speed, snap.throttle, Motion.longitudinalG(),
                 Motion.yawRateDps(), snap.steer_reversal_count,
                 Obd.stateName(), Obd.achievedHz(),
                 GATE_BENCH_MODE ? "BENCH" : (snap.gate_open ? "open" : "closed"),
                 snap.triggered ? "TRIGGERED" : "OK",
                 piStatus, isAlertActive() ? "true" : "false",
                 isPinTestActive() ? "true" : "false",
                 alertScore.score(), alertLevelName(alertScore.level()),
                 alertScore.partial() ? "true" : "false",
                 alertScore.driving(),        // driving score: read by the Tokyo Pi 5
                 alertScore.rigMode() ? "rig" : "car",
                 alertScore.rigFresh() ? alertScore.rigDriving() : -1.0f);
        Hub.pushPhoneStatus(json);
        PiWire.pushStatus(json);        // the Pi's Whisplay screen, over the wire
    }

    delay(5);
}
