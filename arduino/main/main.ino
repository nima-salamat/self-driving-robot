#include <Servo.h>
#include <ctype.h>
#include <PulseQueue.h>
#include "Encoder.h"
#include <EEPROM.h>
#include <stdint.h>
// The header is used for normal repository builds. Keep this fallback so the
// sketch also compiles when a user copies only main.ino into another sketch
// folder (for example, Arduino IDE's default "blink" sketch).
// The ultrasonic implementation is embedded so this firmware can also be
// copied as a single .ino file into an Arduino IDE sketch folder.
// BEGIN EMBEDDED ULTRASONIC FALLBACK (keep synchronized with UltrasonicSensor.h)
// Non-blocking HC-SR04-style range acquisition. Kept separate from motor
// control so the exact firmware sampler can also run in a host-side simulator.
struct NBUltrasonic {
  int trigPin;
  int echoPin;
  unsigned long lastReadMs;
  int distanceCm;
  unsigned long timeoutUs;
  unsigned long intervalMs;
  unsigned long sampleSeq;
  bool sampleValid;
  uint8_t invalidSamples;
  uint8_t acquisitionState;
  unsigned long acquisitionStartedUs;
  unsigned long echoStartedUs;
  unsigned long lastTriggerMs;

  NBUltrasonic() {}

  void begin(int tPin, int ePin, unsigned long timeout_us,
             unsigned long interval_msec, unsigned long offset_ms) {
    trigPin = tPin;
    echoPin = ePin;
    timeoutUs = timeout_us;
    intervalMs = interval_msec;
    lastReadMs = millis() + offset_ms;
    distanceCm = -1;
    sampleSeq = 0;
    sampleValid = false;
    invalidSamples = 0;
    acquisitionState = 0;
    lastTriggerMs = lastReadMs;
    pinMode(trigPin, OUTPUT);
    pinMode(echoPin, INPUT);
    digitalWrite(trigPin, LOW);
  }

  void update(unsigned long nowMs) {
    const unsigned long nowUs = micros();
    if (acquisitionState == 0) {
      if ((long)(nowMs - lastTriggerMs) < (long)intervalMs) return;
      lastTriggerMs = nowMs;
      digitalWrite(trigPin, LOW);
      delayMicroseconds(2);
      digitalWrite(trigPin, HIGH);
      delayMicroseconds(10);
      digitalWrite(trigPin, LOW);
      acquisitionStartedUs = micros();
      acquisitionState = 1;
      return;
    }
    if (nowUs - acquisitionStartedUs >= timeoutUs) {
      distanceCm = -1;
      sampleValid = false;
      if (invalidSamples < 255) invalidSamples++;
      lastReadMs = nowMs;
      sampleSeq++;
      acquisitionState = 0;
    } else if (acquisitionState == 1 && digitalRead(echoPin) == HIGH) {
      echoStartedUs = nowUs;
      acquisitionState = 2;
    } else if (acquisitionState == 2 && digitalRead(echoPin) == LOW) {
      const int cm = (int)((nowUs - echoStartedUs) / 58UL);
      distanceCm = cm > 0 ? cm : -1;
      sampleValid = cm > 0;
      if (sampleValid) invalidSamples = 0;
      else if (invalidSamples < 255) invalidSamples++;
      lastReadMs = nowMs;
      sampleSeq++;
      acquisitionState = 0;
    }
  }

  int getCm() { return distanceCm; }
};

enum FrontSensorGateResult {
  FRONT_SENSOR_READY = 0,
  FRONT_SENSOR_INVALID,
  FRONT_SENSOR_STALE,
  FRONT_SENSOR_TOO_CLOSE
};

inline FrontSensorGateResult evaluateFrontSensorGate(
    bool sampleValid, int distanceCm, unsigned long sampleAgeMs,
    unsigned long maxSampleAgeMs, int stopDistanceCm) {
  if (!sampleValid) return FRONT_SENSOR_INVALID;
  if (sampleAgeMs > maxSampleAgeMs) return FRONT_SENSOR_STALE;
  if (distanceCm <= stopDistanceCm) return FRONT_SENSOR_TOO_CLOSE;
  return FRONT_SENSOR_READY;
}

// A missing echo is not proof of an obstacle. When guarding is enabled,
// tolerate a short dropout after a previously valid front sample. A measured
// close obstacle still blocks immediately, while a never-working or persistently
// unavailable sensor remains fail-closed until the operator disables the guard.
inline FrontSensorGateResult evaluateFrontSensorGateWithGrace(
    bool guardEnabled, bool sampleValid, int distanceCm,
    unsigned long sampleAgeMs, unsigned long maxSampleAgeMs,
    int stopDistanceCm, bool hasLastValidSample,
    unsigned long lastValidAgeMs, unsigned long invalidGraceMs) {
  if (!guardEnabled) return FRONT_SENSOR_READY;
  if (sampleValid) {
    return evaluateFrontSensorGate(
        sampleValid, distanceCm, sampleAgeMs, maxSampleAgeMs, stopDistanceCm);
  }
  if (hasLastValidSample && lastValidAgeMs <= invalidGraceMs) {
    return FRONT_SENSOR_READY;
  }
  return evaluateFrontSensorGate(
      sampleValid, distanceCm, sampleAgeMs, maxSampleAgeMs, stopDistanceCm);
}
// END EMBEDDED ULTRASONIC FALLBACK

/* ==========================================================================
   Motion Control Configuration
   ========================================================================== */
// Adaptive Startup Parameters
const int STARTUP_PWM_STEP = 5;               // PWM increment step when motor is stalled
const int STARTUP_CHECK_INTERVAL_MS = 400;      // Time interval (ms) between movement checks
const int STARTUP_MIN_PULSES = 3;              // Cumulative pulses required to confirm pulse-step movement
const int MAX_ALLOWED_PWM = 255;               // Maximum allowed PWM during adaptive startup
const int STARTUP_TIMEOUT_MS = 1000;            // Startup attempt window; pulse steps are retried, not discarded
const unsigned long PULSE_STARTUP_RETRY_DELAY_MS = 750UL; // Motor-off cooldown between failed pulse-start attempts
const uint8_t PULSE_MAX_STARTUP_RETRIES = 1;
const unsigned long PULSE_NO_PROGRESS_TIMEOUT_MS = 3000UL;
const unsigned long PULSE_STEP_TIMEOUT_MS = 30000UL;

/* =========================
EEPROM LANE CONFIGURATION
========================= */
#define CONFIG_MAGIC 0xA1B2
#define MAX_LANE_CMD_LEN 64
#define EEPROM_ADDR 0

struct LaneConfig {
  uint16_t magic;
  char leftSequence[MAX_LANE_CMD_LEN];
  char rightSequence[MAX_LANE_CMD_LEN];
  uint16_t checksum;
};

LaneConfig currentConfig;

void sendCommandAck(unsigned long commandId, const char* status) {
  if (commandId == 0) return;
  Serial.print("ACK ");
  Serial.print(commandId);
  Serial.print(" ");
  Serial.println(status);
}

uint16_t calculateChecksum() {
  uint16_t sum = 0;
  const uint8_t* ptr = (const uint8_t*)&currentConfig;
  // Sum all bytes except the checksum itself at the end of the struct.
  size_t len = sizeof(LaneConfig) - sizeof(currentConfig.checksum);
  for (size_t i = 0; i < len; i++) {
    sum += ptr[i];
  }
  return sum;
}

void loadConfig() {
  EEPROM.get(EEPROM_ADDR, currentConfig);

  if (currentConfig.magic == CONFIG_MAGIC && currentConfig.checksum == calculateChecksum()) {
    Serial.println("LANE CONFIG LOADED");
  } else {
    // If invalid, corrupted, or first run, load defaults into RAM.
    currentConfig.magic = CONFIG_MAGIC;
    strncpy(currentConfig.leftSequence, "b 255 110 65 b 255 90 120", MAX_LANE_CMD_LEN);
    strncpy(currentConfig.rightSequence, "f 255 70 130 f 255 70 50", MAX_LANE_CMD_LEN);
    currentConfig.leftSequence[MAX_LANE_CMD_LEN - 1] = '\0';
    currentConfig.rightSequence[MAX_LANE_CMD_LEN - 1] = '\0';
    currentConfig.checksum = calculateChecksum();

    // Defaults are intentionally not written to EEPROM automatically.
    Serial.println("EEPROM DEFAULT CONFIG USED");
  }
}

void saveConfig() {
  currentConfig.magic = CONFIG_MAGIC;
  currentConfig.checksum = calculateChecksum();
  // EEPROM.put() updates only bytes that have changed on common Arduino EEPROM implementations.
  EEPROM.put(EEPROM_ADDR, currentConfig);
  Serial.println("LANE CONFIG SAVED");
}

/* =========================
CONFIG
========================= */
const unsigned long ULTRA_INTERVAL_MS = 120UL;
// HC-SR04 echoes take about 23.2 ms at 400 cm. 25 ms covers the nominal
// range while remaining below the sensors' 40 ms trigger staggering.
const unsigned long ULTRA_TIMEOUT_US  = 25000UL;
const unsigned long STATUS_INTERVAL_MS = 50UL;

/* =========================
TM1638 PINS
========================= */
const int TM_STB_PIN = 26;
const int TM_CLK_PIN = 28;
const int TM_DIO_PIN = 30;

/* TM1638 keys
K1 -> force stop
K2 -> resume serial control
If your module wiring/key order differs, swap these two bits.
*/
const uint8_t TM_FORCE_STOP_KEY_BIT = 0; // K1
const uint8_t TM_RESUME_KEY_BIT     = 7; // K2

/* =========================
MOTOR PINS
========================= */
int IN1 = 10;
int M1  = 12;
int IN2 = 11;
int M2  = 13;

/* =========================
SERVO
========================= */
Servo myServo;
int SERVO_PIN = 9;
int servoCurrent = 95;
const int SERVO_MIN = 50;
const int SERVO_MAX = 130;
const int SERVO_CENTER = 95;

/* =========================
ENCODER
========================= */
const int REED_PIN = 2;
const unsigned long DEBOUNCE_US = 0;
Encoder encoder(REED_PIN, DEBOUNCE_US, FALLING);
// One FALLING-edge encoder count per slot; configure counts per wheel revolution.
const uint8_t ENCODER_PULSES_PER_REVOLUTION = 8;
const unsigned long RPM_SAMPLE_INTERVAL_MS = 250UL;
float currentWheelRPM = 0.0f;
long rpmLastRawCount = 0;
unsigned long rpmLastSampleMs = 0;
uint8_t rpmZeroWindows = 0;

/* =========================
ULTRASONIC PINS
========================= */
const int ULTRA_LEFT_TRIG  = 4;
const int ULTRA_LEFT_ECHO  = 5;
const int ULTRA_RIGHT_TRIG = 6;
const int ULTRA_RIGHT_ECHO = 7;
const int ULTRA_SIDE_TRIG  = 8;
const int ULTRA_SIDE_ECHO  = 24;

const int STOP_DISTANCE_CM = 35; // Legacy automatic mode threshold.
const int PULSE_STOP_DISTANCE_CM = 10;
const int SIDE_RETURN_DISTANCE_CM = 15;
const int SIDE_PASS_FORWARD_PULSES = 10;
const int SIDE_PASS_FORWARD_SPEED  = 255;

/* =========================
TM1638 DRIVER
========================= */
class TM1638Panel {
public:
  enum PanelMode {
    MODE_CLEAR = 0,
    MODE_STOP,
    MODE_LEFT,
    MODE_RIGHT,
    MODE_ALL_ON,
    MODE_FORCE_STOP
  };

  void begin(uint8_t stb, uint8_t clk, uint8_t dio) {
    stbPin = stb;
    clkPin = clk;
    dioPin = dio;

    pinMode(stbPin, OUTPUT);
    pinMode(clkPin, OUTPUT);
    pinMode(dioPin, OUTPUT);

    digitalWrite(stbPin, HIGH);
    digitalWrite(clkPin, HIGH);
    digitalWrite(dioPin, HIGH);

    blinkEnabled = false;
    blinkVisible = true;
    blinkMask = 0;
    baseLedMask = 0;
    blinkPeriodMs = 250;
    lastBlinkMs = millis();
    mode = MODE_CLEAR;
    dirty = true;

    renderMode();
    setBrightness(7);
    flush();
  }

  void update() {
    if (blinkEnabled) {
      unsigned long now = millis();
      if (now - lastBlinkMs >= blinkPeriodMs) {
        lastBlinkMs = now;
        blinkVisible = !blinkVisible;
        dirty = true;
      }
    }

    if (dirty) flush();
  }

  void setStop() {
    mode = MODE_STOP;
    blinkEnabled = false;
    blinkVisible = true;
    blinkMask = 0;
    renderMode();
    dirty = true;
  }

  void setForceStop() {
    mode = MODE_FORCE_STOP;
    blinkEnabled = false;
    blinkVisible = true;
    blinkMask = 0;
    renderMode();
    dirty = true;
  }

  void setLeft() {
    mode = MODE_LEFT;
    blinkEnabled = true;
    blinkVisible = true;
    blinkMask = 0x07; // LED1, LED2, LED3
    blinkPeriodMs = 250;
    renderMode();
    dirty = true;
  }

  void setRight() {
    mode = MODE_RIGHT;
    blinkEnabled = true;
    blinkVisible = true;
    blinkMask = 0xE0; // LED6, LED7, LED8
    blinkPeriodMs = 250;
    renderMode();
    dirty = true;
  }

  void clearPanel() {
    mode = MODE_CLEAR;
    blinkEnabled = false;
    blinkVisible = true;
    blinkMask = 0;
    baseLedMask = 0;
    blankDisplay();
    dirty = true;
  }

  void allLedsOn() {
    mode = MODE_ALL_ON;
    blinkEnabled = false;
    blinkVisible = true;
    blinkMask = 0;
    baseLedMask = 0xFF;
    blankDisplay();
    dirty = true;
  }

  uint8_t readButtons() {
    uint8_t buttons = 0;

    digitalWrite(stbPin, LOW);
    writeByte(0x42); // key scan command
    pinMode(dioPin, INPUT_PULLUP);

    for (uint8_t i = 0; i < 4; i++) {
      uint8_t v = readByte();
      // Decode 4x2 key matrix into 8 bits:
      // row i: bit0 -> K(2*i+1), bit4 -> K(2*i+2)
      buttons |= ((v & 0x01) ? 1 : 0) << (i * 2);
      buttons |= ((v & 0x10) ? 1 : 0) << (i * 2 + 1);
    }

    digitalWrite(stbPin, HIGH);
    pinMode(dioPin, OUTPUT);
    digitalWrite(dioPin, HIGH);
    return buttons;
  }

private:
  uint8_t stbPin = 0;
  uint8_t clkPin = 0;
  uint8_t dioPin = 0;

  uint8_t displayBuf[8] = {0};
  uint8_t baseLedMask = 0;
  uint8_t blinkMask = 0;

  bool blinkEnabled = false;
  bool blinkVisible = true;
  bool dirty = false;
  unsigned long blinkPeriodMs = 250;
  unsigned long lastBlinkMs = 0;
  PanelMode mode = MODE_CLEAR;

  void blankDisplay() {
    for (uint8_t i = 0; i < 8; i++) displayBuf[i] = 0x00;
  }

  void renderMode() {
    blankDisplay();
    switch (mode) {
      case MODE_CLEAR:
        baseLedMask = 0x00;
        break;
      case MODE_STOP:
      case MODE_FORCE_STOP:
        putWordAt(2, "STOP");
        baseLedMask = 0xFF;
        break;
      case MODE_LEFT:
        putWordAt(0, "LEFT");
        baseLedMask = 0x00;
        break;
      case MODE_RIGHT:
        putWordAt(3, "RIGHT");
        baseLedMask = 0x00;
        break;
      case MODE_ALL_ON:
        baseLedMask = 0xFF;
        break;
    }
  }

  void putWordAt(uint8_t startPos, const char *text) {
    for (uint8_t i = 0; i < 8 && text[i] != '\0'; i++) {
      uint8_t pos = startPos + i;
      if (pos < 8) displayBuf[pos] = segForChar(text[i]);
    }
  }

  static uint8_t segForChar(char c) {
    switch (toupper((unsigned char)c)) {
      case '0': return 0x3F;
      case '1': return 0x06;
      case '2': return 0x5B;
      case '3': return 0x4F;
      case '4': return 0x66;
      case '5': return 0x6D;
      case '6': return 0x7D;
      case '7': return 0x07;
      case '8': return 0x7F;
      case '9': return 0x6F;
      case 'A': return 0x77;
      case 'B': return 0x7C;
      case 'C': return 0x39;
      case 'D': return 0x5E;
      case 'E': return 0x79;
      case 'F': return 0x71;
      case 'G': return 0x3D;
      case 'H': return 0x76;
      case 'I': return 0x06;
      case 'J': return 0x1E;
      case 'L': return 0x38;
      case 'N': return 0x54;
      case 'O': return 0x3F;
      case 'P': return 0x73;
      case 'R': return 0x50;
      case 'S': return 0x6D;
      case 'T': return 0x78;
      case 'U': return 0x3E;
      case 'Y': return 0x6E;
      case '-': return 0x40;
      case '_': return 0x08;
      case ' ': return 0x00;
      default:  return 0x00;
    }
  }

  void setBrightness(uint8_t b) {
    b &= 0x07;
    sendCommand(0x88 | b);
  }

  void sendCommand(uint8_t cmd) {
    digitalWrite(stbPin, LOW);
    writeByte(cmd);
    digitalWrite(stbPin, HIGH);
  }

  void writeByte(uint8_t data) {
    for (uint8_t i = 0; i < 8; i++) {
      digitalWrite(clkPin, LOW);
      digitalWrite(dioPin, (data & 0x01) ? HIGH : LOW);
      delayMicroseconds(1);
      digitalWrite(clkPin, HIGH);
      delayMicroseconds(1);
      data >>= 1;
    }
  }

  uint8_t readByte() {
    uint8_t value = 0;
    for (uint8_t i = 0; i < 8; i++) {
      digitalWrite(clkPin, LOW);
      delayMicroseconds(1);
      if (digitalRead(dioPin)) value |= (1 << i);
      digitalWrite(clkPin, HIGH);
      delayMicroseconds(1);
    }
    return value;
  }

  void flush() {
    // write mode: auto increment
    sendCommand(0x40);
    digitalWrite(stbPin, LOW);
    writeByte(0xC0);

    for (uint8_t i = 0; i < 8; i++) {
      bool ledOn = ((baseLedMask >> i) & 0x01) != 0;
      bool blinkOn = blinkEnabled && blinkVisible && (((blinkMask >> i) & 0x01) != 0);
      uint8_t ledVal = (ledOn || blinkOn) ? 0x01 : 0x00;
      writeByte(displayBuf[i]);
      writeByte(ledVal);
    }

    digitalWrite(stbPin, HIGH);
    dirty = false;
  }
};

TM1638Panel panel;

/* =========================
OBJECTS
========================= */
NBUltrasonic ultraLeft;
NBUltrasonic ultraRight;
NBUltrasonic ultraSide;

// The front sensor interlock is configurable by the host. Firmware starts
// guarded until the active mode applies its explicit setting.
bool frontSensorGuardEnabled = true;
bool frontSensorHasValidSample = false;
unsigned long frontSensorLastValidAtMs = 0;
unsigned long frontSensorObservedSampleSeq = 0;
const unsigned long FRONT_SENSOR_INVALID_GRACE_MS = 300UL;

void refreshFrontSensorValidityWindow() {
  if (ultraRight.sampleSeq == frontSensorObservedSampleSeq) return;
  frontSensorObservedSampleSeq = ultraRight.sampleSeq;
  if (ultraRight.sampleValid) {
    frontSensorHasValidSample = true;
    frontSensorLastValidAtMs = ultraRight.lastReadMs;
  }
}

unsigned long ultrasonicSampleAgeMs(NBUltrasonic& sensor) {
  return sensor.sampleSeq ? millis() - sensor.lastReadMs : 0xFFFFFFFFUL;
}

FrontSensorGateResult currentFrontSensorGate() {
  refreshFrontSensorValidityWindow();
  const unsigned long lastValidAgeMs = frontSensorHasValidSample
      ? millis() - frontSensorLastValidAtMs
      : 0xFFFFFFFFUL;
  return evaluateFrontSensorGateWithGrace(
      frontSensorGuardEnabled,
      ultraRight.sampleValid,
      ultraRight.getCm(),
      ultrasonicSampleAgeMs(ultraRight),
      2UL * ULTRA_INTERVAL_MS,
      PULSE_STOP_DISTANCE_CM,
      frontSensorHasValidSample,
      lastValidAgeMs,
      FRONT_SENSOR_INVALID_GRACE_MS);
}

const char* frontSensorGateReason(FrontSensorGateResult result) {
  switch (result) {
    case FRONT_SENSOR_READY: return "ready";
    case FRONT_SENSOR_INVALID: return "invalid_or_no_echo";
    case FRONT_SENSOR_STALE: return "stale_sample";
    case FRONT_SENSOR_TOO_CLOSE: return "distance_at_or_below_stop_threshold";
    default: return "unknown";
  }
}

void printUltrasonicDiagnostic(const char* label, NBUltrasonic& sensor) {
  Serial.print("SENSOR ");
  Serial.print(label);
  Serial.print(" trig_pin=");
  Serial.print(sensor.trigPin);
  Serial.print(" echo_pin=");
  Serial.print(sensor.echoPin);
  Serial.print(" timeout_us=");
  Serial.print(sensor.timeoutUs);
  Serial.print(" state=");
  Serial.print(sensor.acquisitionState);
  Serial.print(" valid=");
  Serial.print(sensor.sampleValid ? 1 : 0);
  Serial.print(" distance_cm=");
  Serial.print(sensor.getCm());
  Serial.print(" age_ms=");
  if (sensor.sampleSeq) Serial.print(ultrasonicSampleAgeMs(sensor));
  else Serial.print("never_sampled");
  Serial.print(" invalid_samples=");
  Serial.print(sensor.invalidSamples);
  Serial.print(" sample_seq=");
  Serial.println(sensor.sampleSeq);
}

void printFrontSensorDiagnostic() {
  const FrontSensorGateResult result = currentFrontSensorGate();
  Serial.print("FRONT SENSOR DIAG gate=");
  Serial.print(frontSensorGateReason(result));
  Serial.print(" enabled=");
  Serial.print(frontSensorGuardEnabled ? 1 : 0);
  Serial.print(" last_valid_age_ms=");
  if (frontSensorHasValidSample) Serial.print(millis() - frontSensorLastValidAtMs);
  else Serial.print("never");
  Serial.print(" trig_pin=");
  Serial.print(ultraRight.trigPin);
  Serial.print(" echo_pin=");
  Serial.print(ultraRight.echoPin);
  Serial.print(" timeout_us=");
  Serial.print(ultraRight.timeoutUs);
  Serial.print(" valid=");
  Serial.print(ultraRight.sampleValid ? 1 : 0);
  Serial.print(" distance_cm=");
  Serial.print(ultraRight.getCm());
  Serial.print(" age_ms=");
  if (ultraRight.sampleSeq) Serial.print(ultrasonicSampleAgeMs(ultraRight));
  else Serial.print("never_sampled");
  Serial.print(" invalid_samples=");
  Serial.print(ultraRight.invalidSamples);
  Serial.print(" sample_seq=");
  Serial.println(ultraRight.sampleSeq);
}


/* =========================
MOTOR STATE
========================= */
bool movingByPulses = false;
long targetPulses = 0; // Remaining pulses consumed by the active firmware step.
long activePulseStepTargetPulses = 0; // Original target, preserved across obstacle pauses.
long activePulseStepProgressBase = 0; // Progress accumulated before the current raw-counter epoch.
int currentMotorSpeed = 0;
int motorDirection = 1;

// Reverse braking is deliberately opt-in and only applies to ordinary host
// STOP / neutral-PWM requests. Watchdogs, latches and hardware E-stop still
// call stopMotor() and cut motor power immediately.
bool reverseBrakingEnabled = false;
bool reverseBrakeActive = false;
uint32_t reverseBrakePendingCommandId = 0;
uint8_t reverseBrakePendingAckKind = 0; // 1=STOPPED, 2=PWM_APPLIED, 3=MOTOR_APPLIED
unsigned long reverseBrakeStartedAtMs = 0;
unsigned long reverseBrakeLastPulseAtMs = 0;
unsigned long reverseBrakeQuietTimeoutMs = 600UL;
long reverseBrakeLastRawCount = 0;
int reverseBrakeAppliedPWM = 0;
int reverseBrakeOriginalDirection = 1;

const uint8_t REVERSE_BRAKE_PWM_PERCENT = 30;
const int REVERSE_BRAKE_MIN_PWM = 20;
const int REVERSE_BRAKE_MAX_PWM = 70;
const unsigned long REVERSE_BRAKE_MIN_DURATION_MS = 80UL;
const unsigned long REVERSE_BRAKE_DEFAULT_QUIET_MS = 600UL;
const unsigned long REVERSE_BRAKE_MIN_QUIET_MS = 220UL;
const unsigned long REVERSE_BRAKE_MAX_QUIET_MS = 1200UL;
const unsigned long REVERSE_BRAKE_MAX_DURATION_MS = 1800UL;
const float REVERSE_BRAKE_STOP_RPM = 4.0f;

// Separate signed estimate; raw segment count remains resettable for PulseQueue.
int64_t cumulativeSignedPulses = 0;
long lastRawForOdometry = 0;
uint16_t odometryEpoch = 1; // host also declares a discontinuity on serial reconnect.
bool encoderTelemetryEnabled = false;
bool hostAdaptiveMode = false;
bool adaptiveEmergencyLatched = false;
bool adaptiveWatchdogLatched = false;
bool hostWatchdogLatched = false;
bool hostHeartbeatSeen = false;
bool pulseFaultLatched = false;
bool frontSensorFaultLatched = false;
bool directMotorStartFaultLatched = false;
int adaptiveEmergencyDistanceCm = 4;
unsigned long lastHostHeartbeatMs = 0;
const unsigned long ADAPTIVE_HEARTBEAT_TIMEOUT_MS = 500UL;

// Serial heartbeat proves transport liveness. This separate lease proves that
// the host completed a fresh camera/perception/safety/control cycle.
bool controlProgressLeaseEnabled = true;
bool controlProgressSeen = false;
unsigned long lastControlProgressMs = 0;
const unsigned long CONTROL_PROGRESS_TIMEOUT_MS = 500UL;

unsigned long adaptiveFrontStopSampleSeq = 0;

bool isPulsePaused = false;
unsigned long pulsePausedAt = 0;
int savedPulseSpeed = 0;

/* =========================
ADAPTIVE STARTUP STATES
========================= */
bool inAdaptiveStartup = false;
unsigned long startupStartTime = 0;
unsigned long lastStartupCheckTime = 0;
int startupCurrentPWM = 0;
long startupLastEncoderCount = 0;
bool startupDirectionPositive = true;
bool isAdaptiveStartupPulseMode = false;

// Keep the active pulse step alive across startup timeouts. The queue must not
// advance until this step reaches its encoder target or an explicit STOP arrives.
long pulseStartupInitialEncoderCount = 0;
bool pulseStartupRetryPending = false;
unsigned long pulseStartupRetryAt = 0;
uint8_t pulseStartupRetries = 0;
unsigned long pulseStepStartedAt = 0;
unsigned long pulseLastProgressAt = 0;
long pulseLastProgressCount = 0;

// Direct motor commands received from Python use the requested PWM as a FLOOR.
// adaptiveDirectBoostPWM is the extra PWM learned during startup (0..255).
// Repeated host commands do not restart the startup timer.
bool adaptiveDirectControlActive = false;
int adaptiveRequestedSpeed = 0;  // signed, clamped Python motor request
int adaptiveDirectBoostPWM = 0;   // learned extra PWM above the current request

/* =========================
PULSE QUEUE
========================= */
long getPulseCount();

PulseQueue queue(16);

// Hardcode route progress is kept independently from the pulse queue's live count.
// The queue count falls as steps are dequeued, so it cannot represent total route size.
bool hardcodeSequenceActive = false;
uint32_t hardcodeSequenceId = 0;
uint16_t hardcodeSequenceTotalSteps = 0;
uint16_t hardcodeSequenceCompletedSteps = 0;
uint16_t hardcodeSequenceCurrentStep = 0;
// 0=idle/other pulse motion, 1=active, 2=completed, 3=aborted/faulted.
uint8_t hardcodeSequenceState = 0;

void beginHardcodeSequence() {
  const int queuedSteps = queue.count();
  if (queuedSteps <= 0) return;

  hardcodeSequenceId++;
  if (hardcodeSequenceId == 0) hardcodeSequenceId = 1;
  hardcodeSequenceTotalSteps = (uint16_t)queuedSteps;
  hardcodeSequenceCompletedSteps = 0;
  hardcodeSequenceCurrentStep = 0;
  hardcodeSequenceState = 1;
  hardcodeSequenceActive = true;
}

void completeHardcodeStep() {
  if (!hardcodeSequenceActive || hardcodeSequenceState != 1 ||
      hardcodeSequenceCurrentStep == 0) return;
  if (hardcodeSequenceCompletedSteps < hardcodeSequenceTotalSteps) {
    hardcodeSequenceCompletedSteps++;
  }
  activePulseStepProgressBase = activePulseStepTargetPulses;
  hardcodeSequenceCurrentStep = 0;
}

void finishHardcodeSequence() {
  if (hardcodeSequenceState == 1) {
    hardcodeSequenceCompletedSteps = hardcodeSequenceTotalSteps;
    hardcodeSequenceCurrentStep = 0;
    hardcodeSequenceState = 2;
  }
  hardcodeSequenceActive = false;
}

void abortHardcodeSequence() {
  if (hardcodeSequenceState == 1) {
    if (movingByPulses && hardcodeSequenceCurrentStep > 0) {
      long progress = activePulseStepProgressBase + abs(getPulseCount());
      if (progress > activePulseStepTargetPulses) {
        progress = activePulseStepTargetPulses;
      }
      activePulseStepProgressBase = progress;
    }
    hardcodeSequenceState = 3;
  }
  // Retain currentStep and partial pulse progress for post-STOP diagnostics.
  hardcodeSequenceActive = false;
}

/* =========================
LANE LOGIC
========================= */
// Do not run EEPROM lane sequences before fresh host SET commands arrive.
bool lane_changing_mode = false;
char lane = 'R';
// A host stop must not be undone by the ultrasonic lane-change automation.
bool hostStopRequested = false;
// Preserve an unrelated host STOP across the physical emergency-stop button.
bool hostStopRequestedBeforeForceStop = false;

enum LaneState {
  LANE_NORMAL = 0,
  LANE_LEFT,
  LANE_RETURNING
};

LaneState laneState = LANE_NORMAL;
unsigned long laneChangeStart = 0;

enum SidePassState {
  SIDE_WAITING_OBSTACLE = 0,
  SIDE_SEEING_OBSTACLE,
  SIDE_MOVING_FORWARD_10_PULSES
};
SidePassState sidePassState = SIDE_WAITING_OBSTACLE;

/* =========================
SERIAL / CONTROL STATE
========================= */
const size_t SERIAL_LINE_MAX = 512;
char serialLine[SERIAL_LINE_MAX + 1];
size_t serialLength = 0;
bool serialOverflow = false;
bool stringComplete = false;

bool emergencyStopActive = false;
bool hostAdaptiveModeBeforeForceStop = false;
uint8_t lastKeyMask = 0;

/* =========================
LOOP FREQUENCY
========================= */
unsigned long loopCounter = 0;
unsigned long lastLoopHzTime = 0;
unsigned int loopHz = 0;

/* =========================
TELEMETRY
========================= */
unsigned long lastStatusSend = 0;

/* =========================
FUNCTION DECLARATIONS
========================= */
void safeMotorDirectionChange(int speed);
void initiateAdaptiveStartup(int targetSpeed, bool isPulse);
void setMotorSpeed(int speed);
void stopMotor();
bool beginReverseBrake(unsigned long commandId, uint8_t acknowledgementKind);
void updateReverseBrake();
void finishReverseBrake(bool acknowledgePendingCommand);
void pausePulseMotor();
void resumePulseMotor();
void startServoMoveImmediate(int target);
void startMotorByPulses(char dirChar, int speedVal, int pulses, int servoAngle);
void startLaneChangeLeft();
void startReturnToRightLane();
void finishLaneReturn();
void startSideForwardPulseStep();
bool looksLikePulseGroups(const String &line);
char motionChar();
void sendStatus();
void serialEvent();
void synchronizeOdometry();
void updateWheelRPM(unsigned long nowMs);
void resetWheelRPMBaseline();
void enterForceStop();
void exitForceStop();
void clearSerialBuffers();
void handleTmButtons();

bool ensureMotorIsMoving(long currentCount, long lastCount, int minPulses);
void applyAdaptiveStartupPWM();
int clampPWM(int pwm);

/* =========================
SETUP
========================= */
void setup() {
  Serial.begin(115200);
  while (!Serial) {}

  Serial.print("FW ROBOT_MCU protocol=2 ultrasonic_timeout_us=");
  Serial.print(ULTRA_TIMEOUT_US);
  Serial.print(" left_trig=");
  Serial.print(ULTRA_LEFT_TRIG);
  Serial.print(" left_echo=");
  Serial.print(ULTRA_LEFT_ECHO);
  Serial.print(" right_trig=");
  Serial.print(ULTRA_RIGHT_TRIG);
  Serial.print(" right_echo=");
  Serial.print(ULTRA_RIGHT_ECHO);
  Serial.print(" side_trig=");
  Serial.print(ULTRA_SIDE_TRIG);
  Serial.print(" side_echo=");
  Serial.println(ULTRA_SIDE_ECHO);

  // Initialize Lane Parameters from EEPROM
  loadConfig();

  pinMode(IN1, OUTPUT);
  pinMode(IN2, OUTPUT);
  pinMode(M1, OUTPUT);
  pinMode(M2, OUTPUT);

  encoder.begin();
  rpmLastRawCount = getPulseCount();
  rpmLastSampleMs = millis();
  currentWheelRPM = 0.0f;
  lastHostHeartbeatMs = millis();

  ultraLeft.begin(ULTRA_LEFT_TRIG, ULTRA_LEFT_ECHO, ULTRA_TIMEOUT_US, ULTRA_INTERVAL_MS, 0);
  ultraRight.begin(ULTRA_RIGHT_TRIG, ULTRA_RIGHT_ECHO, ULTRA_TIMEOUT_US, ULTRA_INTERVAL_MS, 40);
  ultraSide.begin(ULTRA_SIDE_TRIG, ULTRA_SIDE_ECHO, ULTRA_TIMEOUT_US, ULTRA_INTERVAL_MS, 80);

  myServo.attach(SERVO_PIN);
  myServo.write(servoCurrent);

  panel.begin(TM_STB_PIN, TM_CLK_PIN, TM_DIO_PIN);
  panel.clearPanel();
  lastLoopHzTime = millis();
}

/* =========================
HELPERS
========================= */
int clampPWM(int pwm) {
  if (pwm > MAX_ALLOWED_PWM) return MAX_ALLOWED_PWM;
  if (pwm < -MAX_ALLOWED_PWM) return -MAX_ALLOWED_PWM;
  return pwm;
}

bool controlProgressFresh() {
  return !controlProgressLeaseEnabled ||
      (controlProgressSeen &&
       millis() - lastControlProgressMs <= CONTROL_PROGRESS_TIMEOUT_MS);
}

long getPulseCount() {
  return encoder.getCount();
}

// Counts each raw delta once, assigning sign from commanded motor direction.
// This is not quadrature direction sensing; coast/reversal pulses are uncertain.
void synchronizeOdometry() {
  long raw = getPulseCount();
  // The encoder has only one channel, so pulse direction is unknowable while
  // counter-torque is applied. Exclude these samples from signed odometry and
  // advance the epoch when braking starts to make the discontinuity explicit.
  if (reverseBrakeActive) {
    lastRawForOdometry = raw;
    return;
  }
  long delta = raw - lastRawForOdometry;
  // Encoder.h exposes AVR `int` storage (16-bit on the target Mega). Repair
  // only its natural signed wrap; discontinuities are otherwise left to host.
  if (delta > 30000L) delta -= 65536L;
  else if (delta < -30000L) delta += 65536L;
  if (delta > 0 || delta < 0) {
    int direction = motorDirection;
    if (currentMotorSpeed < 0) direction = -1;
    else if (currentMotorSpeed > 0) direction = 1;
    cumulativeSignedPulses += (int64_t)abs(delta) * direction;
  }
  lastRawForOdometry = raw;
}

void updateWheelRPM(unsigned long nowMs) {
  const unsigned long elapsedMs = nowMs - rpmLastSampleMs;
  if (elapsedMs < RPM_SAMPLE_INTERVAL_MS) return;

  const long raw = getPulseCount();
  long delta = raw - rpmLastRawCount;
  // Encoder.h stores a signed 16-bit count on Mega 2560; repair natural wrap.
  if (delta > 30000L) delta -= 65536L;
  else if (delta < -30000L) delta += 65536L;

  if (delta != 0) {
    // Reverse braking applies counter-torque, but the single-channel encoder
    // cannot report the wheel's instantaneous rotation direction. Preserve
    // the direction recorded immediately before braking and continue reporting
    // the measured RPM magnitude while the wheel decelerates.
    const int direction = reverseBrakeActive
        ? reverseBrakeOriginalDirection
        : (currentMotorSpeed < 0
            ? -1
            : (currentMotorSpeed > 0 ? 1 : motorDirection));
    const float revolutions =
        (float)abs(delta) / (float)ENCODER_PULSES_PER_REVOLUTION;
    const float measuredRPM = revolutions * 60000.0f / (float)elapsedMs;
    const float signedRPM = measuredRPM * (float)direction;
    if (reverseBrakeActive) reverseBrakeLastPulseAtMs = nowMs;

    if (currentWheelRPM == 0.0f ||
        ((currentWheelRPM < 0.0f) != (signedRPM < 0.0f))) {
      currentWheelRPM = signedRPM;
    } else {
      currentWheelRPM = (0.65f * currentWheelRPM) + (0.35f * signedRPM);
    }
    rpmZeroWindows = 0;
  } else {
    if (rpmZeroWindows < 4) rpmZeroWindows++;
    currentWheelRPM *= 0.35f;
    if (rpmZeroWindows >= 3 || abs((int)currentWheelRPM) < 1) {
      currentWheelRPM = 0.0f;
    }
  }

  rpmLastRawCount = raw;
  rpmLastSampleMs = nowMs;
}

void resetWheelRPMBaseline() {
  rpmLastRawCount = 0;
  rpmLastSampleMs = millis();
  currentWheelRPM = 0.0f;
  rpmZeroWindows = 0;
}

void resetPulseCount() {
  synchronizeOdometry();
  encoder.reset();
  lastRawForOdometry = 0;
  resetWheelRPMBaseline();
}

/**
 * Protects the H-bridge from instant direction reversals.
 */
void safeMotorDirectionChange(int speed) {
  speed = clampPWM(speed);

  // Do not discard actuator ownership when a new ordinary command arrives.
  if (hostAdaptiveMode && speed != 0 &&
      (adaptiveEmergencyLatched || adaptiveWatchdogLatched ||
       millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS)) {
    speed = 0;
  }

  // Account for all pulses in the old direction before the transition.
  synchronizeOdometry();
  int newDir = (speed >= 0) ? HIGH : LOW;
  int absSpeed = abs(speed);

  // If changing direction while moving, safely stop first.
  if (currentMotorSpeed != 0 && speed != 0) {
    int currentDir = (currentMotorSpeed >= 0) ? HIGH : LOW;
    if (newDir != currentDir) {
      analogWrite(IN1, 0);
      analogWrite(IN2, 0);
      delay(30);
      // Attribute reversal-settling pulses to the old commanded direction.
      synchronizeOdometry();
    }
  }

  digitalWrite(M1, newDir);
  digitalWrite(M2, newDir);
  analogWrite(IN1, absSpeed);
  analogWrite(IN2, absSpeed);

  currentMotorSpeed = speed;
  if (speed != 0) motorDirection = speed > 0 ? 1 : -1;
}

/**
 * Start the adaptive PWM check at the requested speed. The requested speed
 * is the lower bound; startup may only increase PWM, never reduce it.
 * Pulse-queue motion uses the same startup ramp but has separate ownership.
 */
void initiateAdaptiveStartup(int targetSpeed, bool isPulse) {
  targetSpeed = clampPWM(targetSpeed);
  if (targetSpeed == 0) {
    safeMotorDirectionChange(0);
    inAdaptiveStartup = false;
    return;
  }

  inAdaptiveStartup = true;
  startupStartTime = millis();
  lastStartupCheckTime = millis();
  startupCurrentPWM = abs(targetSpeed);
  startupLastEncoderCount = getPulseCount();
  startupDirectionPositive = (targetSpeed >= 0);
  isAdaptiveStartupPulseMode = isPulse;

  // Start at exactly the requested PWM; later checks can only raise it.
  safeMotorDirectionChange(targetSpeed);
}

/**
 * Direct serial/Python motor commands treat their absolute value as a PWM floor.
 * Example: 225 starts at 225 and may be boosted up to 255; 255 is always 255.
 * Repeated commands (common in a host control loop) do not restart the encoder
 * observation window, and the learned boost is retained while the motor runs.
 */
void setMotorSpeed(int speed) {
  speed = clampPWM(speed);

  if (speed == 0) {
    stopMotor();
    return;
  }

  const bool requestedPositive = speed > 0;
  const bool sameDirection = currentMotorSpeed != 0 &&
                             ((currentMotorSpeed > 0) == requestedPositive);

  // A new launch or a direction reversal starts from the new Python request.
  if (!adaptiveDirectControlActive || !sameDirection) {
    adaptiveDirectControlActive = true;
    adaptiveRequestedSpeed = speed;
    adaptiveDirectBoostPWM = 0;
    initiateAdaptiveStartup(speed, false);
    return;
  }

  int oldRequestedPWM = abs(adaptiveRequestedSpeed);
  int boostToKeep = adaptiveDirectBoostPWM;

  // If still checking startup, preserve the extra PWM already applied above
  // the previous request while adopting the latest requested speed.
  if (inAdaptiveStartup) {
    boostToKeep = startupCurrentPWM - oldRequestedPWM;
    if (boostToKeep < 0) boostToKeep = 0;
  }

  adaptiveRequestedSpeed = speed;
  adaptiveDirectBoostPWM = boostToKeep;

  int effectivePWM = abs(speed) + adaptiveDirectBoostPWM;
  if (effectivePWM > MAX_ALLOWED_PWM) effectivePWM = MAX_ALLOWED_PWM;

  if (inAdaptiveStartup) {
    startupCurrentPWM = effectivePWM;
    startupDirectionPositive = requestedPositive;
    // Do not reset startupStartTime, lastStartupCheckTime, or the encoder
    // baseline here: frequent Python updates must not starve the detector.
  }

  safeMotorDirectionChange(requestedPositive ? effectivePWM : -effectivePWM);
}

bool beginReverseBrake(unsigned long commandId, uint8_t acknowledgementKind) {
  const bool safetyLatched =
      emergencyStopActive || hostWatchdogLatched || adaptiveWatchdogLatched ||
      adaptiveEmergencyLatched || pulseFaultLatched ||
      frontSensorFaultLatched || directMotorStartFaultLatched;

  if (reverseBrakeActive || !reverseBrakingEnabled || currentMotorSpeed == 0 ||
      safetyLatched) {
    return false;
  }

  const int previousSpeed = currentMotorSpeed;
  // Attribute pulses up to the exact transition to the old commanded direction.
  synchronizeOdometry();

  movingByPulses = false;
  isPulsePaused = false;
  pulsePausedAt = 0;
  inAdaptiveStartup = false;
  pulseStartupRetryPending = false;
  adaptiveDirectControlActive = false;
  adaptiveRequestedSpeed = 0;
  adaptiveDirectBoostPWM = 0;
  targetPulses = 0;

  reverseBrakeActive = true;
  reverseBrakePendingCommandId = commandId;
  reverseBrakePendingAckKind = acknowledgementKind;
  reverseBrakeStartedAtMs = millis();
  reverseBrakeLastPulseAtMs = reverseBrakeStartedAtMs;
  reverseBrakeLastRawCount = getPulseCount();
  reverseBrakeOriginalDirection = previousSpeed > 0 ? 1 : -1;

  // Estimate how long a pulse should take at the last measured wheel RPM.
  // Wait for roughly two expected pulse periods before treating silence as
  // a stop. If RPM is not yet available, use a conservative fixed window.
  const float initialRPM = abs((int)currentWheelRPM);
  if (initialRPM >= 1.0f) {
    const float expectedPulseMs =
        60000.0f / ((float)ENCODER_PULSES_PER_REVOLUTION * initialRPM);
    unsigned long quietMs = (unsigned long)(expectedPulseMs * 2.5f);
    if (quietMs < REVERSE_BRAKE_MIN_QUIET_MS) quietMs = REVERSE_BRAKE_MIN_QUIET_MS;
    if (quietMs > REVERSE_BRAKE_MAX_QUIET_MS) quietMs = REVERSE_BRAKE_MAX_QUIET_MS;
    reverseBrakeQuietTimeoutMs = quietMs;
  } else {
    reverseBrakeQuietTimeoutMs = REVERSE_BRAKE_DEFAULT_QUIET_MS;
  }

  lastRawForOdometry = reverseBrakeLastRawCount;
  rpmLastRawCount = reverseBrakeLastRawCount;
  rpmLastSampleMs = reverseBrakeStartedAtMs;
  odometryEpoch++;
  if (odometryEpoch == 0) odometryEpoch = 1;

  int brakePWM = (abs(previousSpeed) * (int)REVERSE_BRAKE_PWM_PERCENT) / 100;
  if (brakePWM < REVERSE_BRAKE_MIN_PWM) brakePWM = REVERSE_BRAKE_MIN_PWM;
  if (brakePWM > REVERSE_BRAKE_MAX_PWM) brakePWM = REVERSE_BRAKE_MAX_PWM;
  reverseBrakeAppliedPWM = brakePWM;

  // Counter-torque is limited in both magnitude and time. The 30 ms H-bridge
  // direction-change dead-time remains enforced by safeMotorDirectionChange().
  safeMotorDirectionChange(previousSpeed > 0 ? -brakePWM : brakePWM);
  return true;
}

void finishReverseBrake(bool acknowledgePendingCommand) {
  if (!reverseBrakeActive) return;

  const uint32_t commandId = reverseBrakePendingCommandId;
  const uint8_t acknowledgementKind = reverseBrakePendingAckKind;

  // Keep reverseBrakeActive true while the PWM reaches zero so the last
  // single-channel encoder edges are not assigned a false direction.
  safeMotorDirectionChange(0);
  reverseBrakeActive = false;
  reverseBrakePendingCommandId = 0;
  reverseBrakePendingAckKind = 0;
  reverseBrakeAppliedPWM = 0;
  motorDirection = reverseBrakeOriginalDirection;
  movingByPulses = false;
  isPulsePaused = false;
  pulsePausedAt = 0;
  inAdaptiveStartup = false;
  pulseStartupRetryPending = false;
  adaptiveDirectControlActive = false;
  adaptiveRequestedSpeed = 0;
  adaptiveDirectBoostPWM = 0;
  targetPulses = 0;

  // Re-anchor the RPM sampler at the end of the counter-torque interval.
  // During braking, RPM remains a measured magnitude tagged with the original
  // direction; post-stop residual coasting is not extrapolated across epochs.
  rpmLastRawCount = getPulseCount();
  rpmLastSampleMs = millis();
  currentWheelRPM = 0.0f;
  rpmZeroWindows = 0;

  if (acknowledgePendingCommand && commandId != 0) {
    sendCommandAck(commandId,
        acknowledgementKind == 3 ? "MOTOR_APPLIED" :
        (acknowledgementKind == 2 ? "PWM_APPLIED" : "STOPPED"));
  }
}

void updateReverseBrake() {
  if (!reverseBrakeActive) return;

  const unsigned long nowMs = millis();
  const unsigned long elapsedMs = nowMs - reverseBrakeStartedAtMs;
  const long raw = getPulseCount();
  long delta = raw - reverseBrakeLastRawCount;
  // Encoder.h stores a signed 16-bit count on Mega 2560; repair natural wrap.
  if (delta > 30000L) delta -= 65536L;
  else if (delta < -30000L) delta += 65536L;
  if (delta != 0) {
    if (elapsedMs >= REVERSE_BRAKE_MIN_DURATION_MS &&
        nowMs - reverseBrakeLastPulseAtMs >= reverseBrakeQuietTimeoutMs) {
      // A late encoder edge after a full quiet window can mean the wheel has
      // started reversing. Do not sustain counter-torque into that motion.
      finishReverseBrake(true);
      return;
    }
    reverseBrakeLastPulseAtMs = nowMs;
  }

  reverseBrakeLastRawCount = raw;
  lastRawForOdometry = raw;

  const bool encoderQuiet =
      elapsedMs >= REVERSE_BRAKE_MIN_DURATION_MS &&
      nowMs - reverseBrakeLastPulseAtMs >= reverseBrakeQuietTimeoutMs;
  const bool rpmNearZero =
      abs((int)currentWheelRPM) <= (int)REVERSE_BRAKE_STOP_RPM;
  const bool maximumDurationReached = elapsedMs >= REVERSE_BRAKE_MAX_DURATION_MS;

  // Encoder silence is the primary stop estimate. The quiet window is scaled
  // from the RPM measured just before counter-torque, so slow wheel rotation
  // is not mistaken for a stop after a single short sample. If a pulse arrives
  // again after the full quiet window, the wheel may have crossed zero and
  // started reversing; cut torque immediately instead of driving it farther.
  if ((encoderQuiet && (rpmNearZero || elapsedMs >= REVERSE_BRAKE_MAX_DURATION_MS / 2)) ||
      maximumDurationReached) {
    finishReverseBrake(true);
  }
}

void stopMotor() {
  if (reverseBrakeActive) finishReverseBrake(true);
  else safeMotorDirectionChange(0);
  movingByPulses = false;
  isPulsePaused = false;
  pulsePausedAt = 0;
  inAdaptiveStartup = false;
  pulseStartupRetryPending = false;
  adaptiveDirectControlActive = false;
  adaptiveRequestedSpeed = 0;
  adaptiveDirectBoostPWM = 0;
}

void pausePulseMotor() {
  if (!isPulsePaused) pulsePausedAt = millis();
  safeMotorDirectionChange(0);
  isPulsePaused = true;
  inAdaptiveStartup = false;
  pulseStartupRetryPending = false;

  // Track ONLY the remaining distance.
  long pulsesTravelled = abs(getPulseCount());
  activePulseStepProgressBase += pulsesTravelled;
  if (activePulseStepProgressBase > activePulseStepTargetPulses) {
    activePulseStepProgressBase = activePulseStepTargetPulses;
  }
  targetPulses = targetPulses - pulsesTravelled;
  if (targetPulses < 0) targetPulses = 0;

  // Reset encoder so resume starts from 0 counting towards remaining distance.
  noInterrupts();
  resetPulseCount();
  interrupts();
  pulseStartupInitialEncoderCount = getPulseCount();
}

void resumePulseMotor() {
  if (isPulsePaused) {
    // Intentional pauses do not consume the active step's wall-clock budget.
    pulseStepStartedAt += millis() - pulsePausedAt;
    pulsePausedAt = 0;
  }
  pulseStartupInitialEncoderCount = getPulseCount();
  pulseStartupRetryPending = false;
  initiateAdaptiveStartup(savedPulseSpeed, true);
  isPulsePaused = false;
  pulseLastProgressAt = millis();
}

void startServoMoveImmediate(int target) {
  if (target < SERVO_MIN) target = SERVO_MIN;
  if (target > SERVO_MAX) target = SERVO_MAX;
  myServo.write(target);
  servoCurrent = target;
}

void startMotorByPulses(char dirChar, int speedVal, int pulses, int servoAngle) {
  if (hostAdaptiveMode) return;

  noInterrupts();
  resetPulseCount();
  interrupts();

  targetPulses = pulses;
  activePulseStepTargetPulses = pulses;
  activePulseStepProgressBase = 0;
  movingByPulses = true;
  if (hardcodeSequenceActive && hardcodeSequenceState == 1) {
    hardcodeSequenceCurrentStep = hardcodeSequenceCompletedSteps + 1;
    if (hardcodeSequenceCurrentStep > hardcodeSequenceTotalSteps) {
      hardcodeSequenceCurrentStep = hardcodeSequenceTotalSteps;
    }
  }
  isPulsePaused = false;
  pulseStartupInitialEncoderCount = getPulseCount();
  pulseStartupRetryPending = false;
  pulseStartupRetries = 0;
  pulseStepStartedAt = millis();
  pulsePausedAt = 0;
  pulseLastProgressAt = pulseStepStartedAt;
  pulseLastProgressCount = 0;
  adaptiveDirectControlActive = false;
  adaptiveRequestedSpeed = 0;
  adaptiveDirectBoostPWM = 0;
  motorDirection = (tolower((unsigned char)dirChar) == 'f') ? 1 : -1;

  int boundedSpeed = abs(clampPWM(speedVal));
  savedPulseSpeed = boundedSpeed * motorDirection;
  initiateAdaptiveStartup(savedPulseSpeed, true);
  startServoMoveImmediate(servoAngle);
}

/* =========================
FORCE STOP / RESUME
========================= */
void clearSerialBuffers() {
  serialLength = 0;
  serialLine[0] = '\0';
  serialOverflow = false;
  stringComplete = false;
  while (Serial.available()) Serial.read();
}

void enterForceStop() {
  if (emergencyStopActive) return;
  hostStopRequestedBeforeForceStop = hostStopRequested;
  emergencyStopActive = true;

  // The hardware E-stop itself blocks all motion while pressed. Do not create
  // a second watchdog fault merely because adaptive mode was active; that
  // synthetic latch used to survive the RESUME key and permanently reject
  // MOTION ENABLE. Preserve the prior mode and restore it only when no
  // independent safety latch was already present.
  hostAdaptiveModeBeforeForceStop = hostAdaptiveMode;
  hostAdaptiveMode = false;
  hostStopRequested = true;
  abortHardcodeSequence();
  queue.clear();
  stopMotor();
  targetPulses = 0;
  laneState = LANE_NORMAL;
  lane = 'R';
  laneChangeStart = 0;
  sidePassState = SIDE_WAITING_OBSTACLE;
  startServoMoveImmediate(SERVO_CENTER);
  clearSerialBuffers();
  panel.setForceStop();
  Serial.println("HARDWARE_FORCE_STOP");
}

void exitForceStop() {
  if (!emergencyStopActive) return;
  emergencyStopActive = false;
  const bool canResumeHostMotion =
      !hostStopRequestedBeforeForceStop &&
      !hostWatchdogLatched &&
      !adaptiveWatchdogLatched &&
      !adaptiveEmergencyLatched &&
      !pulseFaultLatched &&
      !frontSensorFaultLatched &&
      !directMotorStartFaultLatched;
  hostStopRequested = !canResumeHostMotion;
  hostAdaptiveMode = canResumeHostMotion && hostAdaptiveModeBeforeForceStop;
  hostAdaptiveModeBeforeForceStop = false;
  hostStopRequestedBeforeForceStop = false;
  clearSerialBuffers();
  panel.clearPanel();
  Serial.println(canResumeHostMotion
      ? "HARDWARE_FORCE_STOP_RESUMED"
      : "HARDWARE_FORCE_STOP_RESUME_REQUIRES_HOST_RELEASE");
}

/* =========================
TM1638 BUTTON HANDLING
========================= */
void handleTmButtons() {
  uint8_t keys = panel.readButtons();
  uint8_t rising = keys & ~lastKeyMask;
  lastKeyMask = keys;

  if (rising & (1 << TM_FORCE_STOP_KEY_BIT)) enterForceStop();
  if (rising & (1 << TM_RESUME_KEY_BIT)) exitForceStop();
}

/* =========================
LANE FUNCTIONS
========================= */
void startLaneChangeLeft() {
  if (laneState != LANE_NORMAL) return;
  abortHardcodeSequence();
  queue.clear();
  // Use dynamically loaded sequence instead of hardcoded strings.
  queue.parseAndEnqueue(currentConfig.leftSequence);
  beginHardcodeSequence();
  laneState = LANE_LEFT;
  lane = 'L';
  laneChangeStart = millis();
  sidePassState = SIDE_WAITING_OBSTACLE;
  panel.setLeft();
}

void startReturnToRightLane() {
  if (laneState == LANE_RETURNING) return;
  abortHardcodeSequence();
  queue.clear();
  // Use dynamically loaded sequence instead of hardcoded strings.
  queue.parseAndEnqueue(currentConfig.rightSequence);
  beginHardcodeSequence();
  laneState = LANE_RETURNING;
  laneChangeStart = millis();
  sidePassState = SIDE_WAITING_OBSTACLE;
  panel.setRight();
}

void finishLaneReturn() {
  laneState = LANE_NORMAL;
  lane = 'R';
}

void startSideForwardPulseStep() {
  // A host-accepted route has priority over autonomous side-pass generation.
  // Do not start a second route while a queued/active sequence owns actuators.
  if (movingByPulses || hardcodeSequenceActive || queue.count() > 0) return;
  startMotorByPulses('f', SIDE_PASS_FORWARD_SPEED, SIDE_PASS_FORWARD_PULSES, SERVO_CENTER);
  sidePassState = SIDE_MOVING_FORWARD_10_PULSES;
  panel.clearPanel();
}

/* =========================
TELEMETRY HELPERS
========================= */
char motionChar() {
  if (currentMotorSpeed == 0) return 'S';
  if (currentMotorSpeed > 0) return 'F';
  return 'B';
}

// AVR Print has no portable long-long overload; emit the full signed 64-bit
// cumulative pulse estimate as decimal without truncating it to 32 bits.
void printSignedPulseTotal(int64_t value) {
  uint64_t magnitude;
  bool negative = value < 0;
  if (negative) magnitude = (uint64_t)(-(value + 1)) + 1ULL;
  else magnitude = (uint64_t)value;

  char digits[20];
  uint8_t length = 0;
  do {
    digits[length++] = (char)('0' + (magnitude % 10ULL));
    magnitude /= 10ULL;
  } while (magnitude > 0 && length < sizeof(digits));

  if (negative) Serial.print('-');
  while (length > 0) Serial.print(digits[--length]);
}

void sendStatus() {
  int rdist = ultraRight.getCm();
  int ldist = ultraLeft.getCm();
  Serial.print(lane);
  Serial.print(' ');
  Serial.print(motionChar());
  Serial.print(' ');
  Serial.print(rdist);
  Serial.print(' ');
  Serial.print(ldist);
  Serial.print(' ');
  Serial.print(ultraSide.getCm());
  Serial.print(' ');
  Serial.print(loopHz);
  Serial.print(' ');
  // This flag describes actuator ownership, not only the instant a wheel is
  // turning. A queued route owns the servos/motor between pulse segments too.
  const bool pulseMotionOwned =
      movingByPulses || isPulsePaused || pulseStartupRetryPending ||
      hardcodeSequenceActive || queue.count() > 0;
  Serial.print(pulseMotionOwned ? 1 : 0);
  if (encoderTelemetryEnabled) {
    synchronizeOdometry();
    Serial.print(" ODOM2 ");
    printSignedPulseTotal(cumulativeSignedPulses);
    Serial.print(' ');
    Serial.print(getPulseCount());
    Serial.print(' ');
    Serial.print(servoCurrent);
    Serial.print(' ');
    Serial.print(odometryEpoch);
    Serial.print(' ');
    Serial.print(ultraRight.sampleValid ? 1 : 0);
    Serial.print(' ');
    Serial.print(ultraRight.sampleSeq);
    Serial.print(' ');
    Serial.print(ultraRight.sampleSeq ? (unsigned long)(millis() - ultraRight.lastReadMs) : 0xFFFFFFFFUL);
    Serial.print(' ');
    Serial.print(ultraSide.sampleValid ? 1 : 0);
    Serial.print(' ');
    Serial.print(ultraSide.sampleSeq);
    Serial.print(' ');
    Serial.print(ultraSide.sampleSeq ? (unsigned long)(millis() - ultraSide.lastReadMs) : 0xFFFFFFFFUL);
    Serial.print(' ');
    Serial.print(hardcodeSequenceId);
    Serial.print(' ');
    Serial.print(hardcodeSequenceState);
    Serial.print(' ');
    Serial.print(hardcodeSequenceTotalSteps);
    Serial.print(' ');
    Serial.print(hardcodeSequenceCompletedSteps);
    Serial.print(' ');
    Serial.print(hardcodeSequenceCurrentStep);
    Serial.print(' ');
    Serial.print(queue.count());
    Serial.print(' ');
    const bool reportActiveStep =
        (pulseMotionOwned && movingByPulses) ||
        (hardcodeSequenceState == 3 && hardcodeSequenceCurrentStep > 0);
    Serial.print(reportActiveStep ? activePulseStepTargetPulses : 0);
    Serial.print(' ');
    long activeProgress = reportActiveStep
        ? activePulseStepProgressBase + (movingByPulses ? abs(getPulseCount()) : 0)
        : 0;
    if (activeProgress > activePulseStepTargetPulses) {
      activeProgress = activePulseStepTargetPulses;
    }
    Serial.print(activeProgress);
  }
  Serial.println();
}

/* ==========================================================================
   MOTION LOGIC
   ========================================================================== */

bool ensureMotorIsMoving(long currentCount, long lastCount, int minPulses) {
  return abs(currentCount - lastCount) >= minPulses;
}

/**
 * Increase PWM if the encoder does not confirm movement. The requested PWM is
 * never lowered. At 255, keep monitoring until the startup timeout; do not
 * disable the watchdog merely because the PWM ceiling has been reached.
 */
void applyAdaptiveStartupPWM() {
  if (!inAdaptiveStartup) return;

  unsigned long now = millis();
  if (now - lastStartupCheckTime >= (unsigned long)STARTUP_CHECK_INTERVAL_MS) {
    long currentCount = getPulseCount();
    bool movementDetected = false;

    if (isAdaptiveStartupPulseMode && movingByPulses) {
      // Pulse steps use cumulative progress from the beginning of the active
      // step. Slow movement across several check windows must not look like a stall.
      long requiredPulses = STARTUP_MIN_PULSES;
      if (targetPulses > 0 && targetPulses < requiredPulses) {
        requiredPulses = targetPulses;
      }
      if (requiredPulses < 1) requiredPulses = 1;

      long totalStartupProgress = abs(currentCount - pulseStartupInitialEncoderCount);
      movementDetected = totalStartupProgress >= requiredPulses;
    } else {
      movementDetected = ensureMotorIsMoving(
        currentCount, startupLastEncoderCount, STARTUP_MIN_PULSES
      );
    }

    if (movementDetected) {
      // Movement achieved: retain the PWM that actually started the motor.
      inAdaptiveStartup = false;
      if (isAdaptiveStartupPulseMode) {
        savedPulseSpeed = startupCurrentPWM * (startupDirectionPositive ? 1 : -1);
      } else if (adaptiveDirectControlActive) {
        int requestedPWM = abs(adaptiveRequestedSpeed);
        adaptiveDirectBoostPWM = startupCurrentPWM - requestedPWM;
        if (adaptiveDirectBoostPWM < 0) adaptiveDirectBoostPWM = 0;
      }
    } else if (now - startupStartTime >= (unsigned long)STARTUP_TIMEOUT_MS) {
      inAdaptiveStartup = false;

      if (isAdaptiveStartupPulseMode && movingByPulses) {
        // Never discard a pulse-sequence step because startup feedback was late.
        // Escalate that same step to maximum PWM, briefly de-energize the motor,
        // then retry it. movingByPulses stays true, so later queue entries cannot
        // overtake this command. Progress already counted is preserved.
        if (pulseStartupRetries >= PULSE_MAX_STARTUP_RETRIES) {
          abortHardcodeSequence();
          queue.clear();
          stopMotor();
          targetPulses = 0;
          hostStopRequested = true;
          pulseFaultLatched = true;
          startServoMoveImmediate(SERVO_CENTER);
          Serial.println("PULSE_STARTUP_FAULT");
        } else {
          pulseStartupRetries++;
          startupCurrentPWM = MAX_ALLOWED_PWM;
          savedPulseSpeed = MAX_ALLOWED_PWM * (startupDirectionPositive ? 1 : -1);
          safeMotorDirectionChange(0);
          pulseStartupRetryPending = true;
          pulseStartupRetryAt = now + PULSE_STARTUP_RETRY_DELAY_MS;
        }
      } else {
        // A direct command has no queue step to retry. Latch the failure so a
        // repeated host refresh cannot silently restart a stalled motor.
        const bool directStartFailed = adaptiveDirectControlActive;
        stopMotor();
        if (directStartFailed) {
          directMotorStartFaultLatched = true;
          hostStopRequested = true;
          startServoMoveImmediate(SERVO_CENTER);
          Serial.println("DIRECT_MOTOR_START_FAULT");
        }
      }
    } else {
      int requestedPWM = adaptiveDirectControlActive ? abs(adaptiveRequestedSpeed) : 0;
      int minimumPWM = requestedPWM;
      if (startupCurrentPWM < minimumPWM) startupCurrentPWM = minimumPWM;

      if (startupCurrentPWM < MAX_ALLOWED_PWM) {
        startupCurrentPWM += STARTUP_PWM_STEP;
        if (startupCurrentPWM > MAX_ALLOWED_PWM) startupCurrentPWM = MAX_ALLOWED_PWM;
      }

      // Increase PWM while the active step is not yet moving. Once it reaches
      // the ceiling, keep the same PWM until movement or the retry timeout.
      safeMotorDirectionChange(startupCurrentPWM * (startupDirectionPositive ? 1 : -1));
    }

    startupLastEncoderCount = currentCount;
    lastStartupCheckTime = now;
  }
}

/* =========================
MAIN LOOP
========================= */
void loop() {
  panel.update();
  handleTmButtons();

  loopCounter++;
  unsigned long nowMs = millis();

  if (nowMs - lastLoopHzTime >= 1000UL) {
    loopHz = (unsigned int)loopCounter;
    loopCounter = 0;
    lastLoopHzTime = nowMs;
  }

  ultraLeft.update(nowMs);
  ultraRight.update(nowMs);
  refreshFrontSensorValidityWindow();
  if (!movingByPulses && !emergencyStopActive) ultraSide.update(nowMs);

  applyAdaptiveStartupPWM();

  if (emergencyStopActive) {
    if (millis() - lastStatusSend >= STATUS_INTERVAL_MS) {
      lastStatusSend = millis();
      sendStatus();
    }
    return;
  }

  // Always read serial input so an explicit STOP can interrupt a hardcoded
  // sequence. Ordinary host commands remain ignored while the queue owns motion.
  serialEvent();

  synchronizeOdometry();
  updateWheelRPM(millis());
  const bool motionActive =
      currentMotorSpeed != 0 || movingByPulses || isPulsePaused ||
      pulseStartupRetryPending || hardcodeSequenceActive || queue.count() > 0;
  const bool hostHeartbeatExpired =
      !hostHeartbeatSeen ||
      millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS;
  const bool controlProgressExpired =
      controlProgressLeaseEnabled && !controlProgressFresh();
  // A normal reverse-brake request is itself a bounded firmware-owned stop
  // sequence. The host may be awaiting its correlated STOPPED/PWM_APPLIED ACK
  // and therefore temporarily not renewing the camera/control-progress lease.
  // Keep the independent serial heartbeat watchdog active throughout braking.
  if (motionActive &&
      (hostHeartbeatExpired || (controlProgressExpired && !reverseBrakeActive))) {
    abortHardcodeSequence();
    queue.clear();
    stopMotor();
    targetPulses = 0;
    startServoMoveImmediate(SERVO_CENTER);
    adaptiveWatchdogLatched = true;
    hostWatchdogLatched = true;
    hostStopRequested = true;
    Serial.println(controlProgressExpired
        ? "CONTROL_PROGRESS_WATCHDOG_STOP"
        : "HOST_WATCHDOG_STOP");
  }

  // Serial commands are processed here only when no hardcoded queue owns motion.
  if (stringComplete) {
    String work = String(serialLine);
    work.trim();
    work.toLowerCase();
    unsigned long commandId = 0;
    if (work.startsWith("@")) {
      int separator = work.indexOf(' ');
      bool validId = separator > 1 && separator <= 11;
      for (int index = 1; validId && index < separator; index++) {
        if (!isDigit(work.charAt(index))) validId = false;
      }
      if (validId) {
        commandId = work.substring(1, separator).toInt();
        work = work.substring(separator + 1);
        work.trim();
      }
      if (!validId || commandId == 0) {
        work = "";
        Serial.println("COMMAND ID REJECTED");
      }
    }

    serialLength = 0;
    serialLine[0] = '\0';
    stringComplete = false;

    if (hardcodeSequenceActive && work != "stop" &&
        work != "heartbeat" && work != "status" && work != "rpm" &&
        work != "control progress" && work != "control lease enable" &&
        work != "front sensor gate on" && work != "front sensor gate off" &&
        work != "set reverse braking" && work != "unset reverse braking") {
      // The pulse queue owns motor and steering until it completes. Return an
      // explicit deferred status rather than making the host mistake ownership
      // contention for a lost actuator acknowledgement.
      sendCommandAck(commandId, "BUSY_SEQUENCE");
    }
    else if (reverseBrakeActive && work == "stop") {
      // A retry uses the same command id and must not restart the braking pulse.
      if (commandId != reverseBrakePendingCommandId) {
        finishReverseBrake(true);
        sendCommandAck(commandId, "STOPPED");
      }
    }
    else if (reverseBrakeActive && work == "pwm 0") {
      if (commandId != reverseBrakePendingCommandId) {
        finishReverseBrake(true);
        sendCommandAck(commandId, "PWM_APPLIED");
      }
    }
    else if (reverseBrakeActive && work == "unset reverse braking") {
      reverseBrakingEnabled = false;
      finishReverseBrake(true);
      sendCommandAck(commandId, "REVERSE_BRAKING_DISABLED");
    }
    else if (reverseBrakeActive &&
             work != "heartbeat" && work != "status" && work != "rpm" &&
             work != "control progress" && work != "control lease enable") {
      Serial.println("REVERSE BRAKING ACTIVE");
      sendCommandAck(commandId, "REJECTED");
    }
    else if (work == "heartbeat") {
      // Communication liveness only; this must not renew the motion lease.
      lastHostHeartbeatMs = millis();
      hostHeartbeatSeen = true;
    }
    else if (work == "control lease enable") {
      controlProgressLeaseEnabled = true;
      controlProgressSeen = false;
      lastControlProgressMs = millis();
      sendCommandAck(commandId, "CONTROL_LEASE_ENABLED");
    }
    else if (work == "control progress") {
      if (controlProgressLeaseEnabled) {
        controlProgressSeen = true;
        lastControlProgressMs = millis();
      }
    }
    else if (work == "front sensor gate on" ||
             work == "front sensor gate off") {
      frontSensorGuardEnabled = (work == "front sensor gate on");
      Serial.print("FRONT_SENSOR_GATE ");
      Serial.println(frontSensorGuardEnabled ? "ON" : "OFF");
      sendCommandAck(commandId, frontSensorGuardEnabled
          ? "FRONT_SENSOR_GATE_ON" : "FRONT_SENSOR_GATE_OFF");
    }
    else if (work == "watchdog reset") {
      if ((hostWatchdogLatched || adaptiveWatchdogLatched) && hostHeartbeatSeen &&
          millis() - lastHostHeartbeatMs <= ADAPTIVE_HEARTBEAT_TIMEOUT_MS &&
          controlProgressFresh() &&
          !adaptiveEmergencyLatched && !emergencyStopActive &&
          currentMotorSpeed == 0 && !movingByPulses && queue.count() == 0) {
        hostWatchdogLatched = false;
        adaptiveWatchdogLatched = false;
        Serial.println("HOST_WATCHDOG_RESET");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" WATCHDOG_RESET"); }
      } else {
        Serial.println("HOST_WATCHDOG_RESET_REJECTED");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      }
    }
    else if (work == "pulse fault reset") {
      if (pulseFaultLatched && hostHeartbeatSeen &&
          millis() - lastHostHeartbeatMs <= ADAPTIVE_HEARTBEAT_TIMEOUT_MS &&
          !hostWatchdogLatched && !adaptiveWatchdogLatched &&
          !adaptiveEmergencyLatched && !emergencyStopActive &&
          currentMotorSpeed == 0 && !movingByPulses && queue.count() == 0) {
        pulseFaultLatched = false;
        Serial.println("PULSE_FAULT_RESET");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" PULSE_FAULT_RESET"); }
      } else {
        Serial.println("PULSE_FAULT_RESET_REJECTED");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      }
    }
    else if (work == "front sensor reset") {
      if (frontSensorFaultLatched && ultraRight.sampleValid &&
          millis() - ultraRight.lastReadMs <= 2 * ULTRA_INTERVAL_MS &&
          ultraRight.getCm() > PULSE_STOP_DISTANCE_CM && hostHeartbeatSeen &&
          millis() - lastHostHeartbeatMs <= ADAPTIVE_HEARTBEAT_TIMEOUT_MS &&
          !emergencyStopActive && currentMotorSpeed == 0 && !movingByPulses && queue.count() == 0) {
        frontSensorFaultLatched = false;
        Serial.println("FRONT_SENSOR_RESET");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" FRONT_SENSOR_RESET"); }
      } else {
        Serial.println("FRONT_SENSOR_RESET_REJECTED");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      }
    }
    else if (hostWatchdogLatched && work != "stop" && work != "status" &&
             work != "rpm" && work != "lane adaptive release") {
      Serial.println("HOST_WATCHDOG_LATCHED");
      if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
    }
    else if (pulseFaultLatched && work != "stop" && work != "status" &&
             work != "rpm" && work != "lane adaptive release") {
      Serial.println("PULSE_FAULT_LATCHED");
      if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
    }
    else if (frontSensorFaultLatched && work != "stop" && work != "status" &&
             work != "rpm" && work != "lane adaptive release") {
      Serial.println("FRONT_SENSOR_LATCHED");
      if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
    }
    else if (work == "motion enable") {
      if (adaptiveEmergencyLatched || adaptiveWatchdogLatched || emergencyStopActive) {
        Serial.print("MOTION ENABLE REJECTED: SAFETY LATCH");
        Serial.print(" adaptive_emergency="); Serial.print(adaptiveEmergencyLatched ? 1 : 0);
        Serial.print(" adaptive_watchdog="); Serial.print(adaptiveWatchdogLatched ? 1 : 0);
        Serial.print(" host_watchdog="); Serial.print(hostWatchdogLatched ? 1 : 0);
        Serial.print(" pulse_fault="); Serial.print(pulseFaultLatched ? 1 : 0);
        Serial.print(" front_sensor_fault="); Serial.print(frontSensorFaultLatched ? 1 : 0);
        Serial.print(" direct_start_fault="); Serial.print(directMotorStartFaultLatched ? 1 : 0);
        Serial.print(" emergency_stop="); Serial.println(emergencyStopActive ? 1 : 0);
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else if (!hostHeartbeatSeen ||
                 millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS) {
        Serial.println("MOTION ENABLE REJECTED: HOST HEARTBEAT STALE");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else if (!controlProgressFresh()) {
        Serial.println("MOTION ENABLE REJECTED: CONTROL PROGRESS STALE");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else {
        hostStopRequested = false;
        directMotorStartFaultLatched = false;
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" MOTION_RELEASED"); }
        Serial.println("MOTION ENABLED");
      }
    }
    else if (work == "status") {
      sendStatus();
    }
    else if (work == "set reverse braking") {
      if (reverseBrakingEnabled) {
        sendCommandAck(commandId, "REVERSE_BRAKING_ENABLED");
      } else if (currentMotorSpeed != 0 || movingByPulses ||
                 isPulsePaused || queue.count() > 0 || emergencyStopActive ||
                 adaptiveEmergencyLatched ||
                 adaptiveWatchdogLatched || hostWatchdogLatched ||
                 pulseFaultLatched || frontSensorFaultLatched ||
                 directMotorStartFaultLatched) {
        Serial.println("REVERSE BRAKING SET REJECTED: MOTOR NOT IDLE");
        sendCommandAck(commandId, "REJECTED");
      } else {
        reverseBrakingEnabled = true;
        Serial.println("REVERSE BRAKING ENABLED");
        sendCommandAck(commandId, "REVERSE_BRAKING_ENABLED");
      }
    }
    else if (work == "unset reverse braking") {
      reverseBrakingEnabled = false;
      if (reverseBrakeActive) finishReverseBrake(true);
      Serial.println("REVERSE BRAKING DISABLED");
      sendCommandAck(commandId, "REVERSE_BRAKING_DISABLED");
    }
    else if (work == "rpm") {
      updateWheelRPM(millis());
      Serial.print("RPM ");
      Serial.print(currentWheelRPM, 1);
      Serial.print(" PPR ");
      Serial.println(ENCODER_PULSES_PER_REVOLUTION);
      sendCommandAck(commandId, "RPM_REPORTED");
    }
    else if (work == "sensor status") {
      printUltrasonicDiagnostic("RIGHT", ultraRight);
      printUltrasonicDiagnostic("LEFT", ultraLeft);
      printUltrasonicDiagnostic("SIDE", ultraSide);
      sendCommandAck(commandId, "SENSOR_STATUS");
    }
    else if (work == "encoder telemetry on") {
      encoderTelemetryEnabled = true;
      synchronizeOdometry();
      Serial.println("ENCODER TELEMETRY ODOM2 ON");
    }
    else if (work == "encoder telemetry off") {
      encoderTelemetryEnabled = false;
      Serial.println("ENCODER TELEMETRY OFF");
    }
    else if (work.startsWith("lane adaptive ")) {
      String thresholdText = work.substring(14);
      bool thresholdSyntaxValid = thresholdText.length() > 0;
      for (unsigned int i = 0; i < thresholdText.length(); i++) {
        if (!isDigit(thresholdText.charAt(i))) thresholdSyntaxValid = false;
      }
      int threshold = thresholdText.toInt();
      if (!thresholdSyntaxValid || threshold < 1 || threshold >= STOP_DISTANCE_CM || movingByPulses || queue.count() > 0 || currentMotorSpeed != 0 || laneState != LANE_NORMAL || emergencyStopActive || adaptiveEmergencyLatched) {
        Serial.println("LANE ADAPTIVE REJECTED");
      } else {
        lane_changing_mode = false;
        laneState = LANE_NORMAL;
        lane = 'R';
        adaptiveEmergencyDistanceCm = threshold;
        hostAdaptiveMode = true;
        adaptiveWatchdogLatched = false;
        lastHostHeartbeatMs = millis();
        Serial.println("LANE ADAPTIVE ACK");
      }
    }
    else if (work == "lane adaptive release") {
      if (!hostAdaptiveMode || !adaptiveEmergencyLatched || !ultraRight.sampleValid ||
          millis() - ultraRight.lastReadMs > 2 * ULTRA_INTERVAL_MS ||
          ultraRight.getCm() <= adaptiveEmergencyDistanceCm ||
          !hostHeartbeatSeen || millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS ||
          emergencyStopActive || currentMotorSpeed != 0 || movingByPulses || queue.count() > 0) {
        Serial.println("LANE ADAPTIVE RELEASE REJECTED");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else {
        adaptiveEmergencyLatched = false;
        Serial.println("LANE ADAPTIVE RELEASE ACK");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" ADAPTIVE_EMERGENCY_RELEASED"); }
      }
    }
    else if (work == "stop") {
      abortHardcodeSequence();
      queue.clear();
      targetPulses = 0;
      laneState = LANE_NORMAL;
      lane = 'R';
      laneChangeStart = 0;
      sidePassState = SIDE_WAITING_OBSTACLE;
      hostStopRequested = true;
      inAdaptiveStartup = false;
      pulseStartupRetryPending = false;
      startServoMoveImmediate(SERVO_CENTER);
      panel.setStop();
      if (!beginReverseBrake(commandId, 1)) {
        stopMotor();
        sendCommandAck(commandId, "STOPPED");
      }
    }
    else if (work == "lane manual" || work == "lane stop") {
      lane_changing_mode = false;
      hostAdaptiveMode = false;
      Serial.println("LANE MANUAL ACK");
      sendCommandAck(commandId, "LANE_MANUAL");
    }
    else if (work == "lane auto") {
      if (hostAdaptiveMode) {
        Serial.println("LANE AUTO REJECTED ADAPTIVE OWNER");
        sendCommandAck(commandId, "REJECTED");
      } else {
        lane_changing_mode = true;
        sendCommandAck(commandId, "LANE_AUTO");
      }
    }
    else if (work.startsWith("set left ")) {
      String seq = work.substring(9);
      seq.trim();
      if (hostAdaptiveMode) {
        Serial.println("LEFT CONFIG REJECTED ADAPTIVE OWNER");
        sendCommandAck(commandId, "REJECTED");
      } else if (seq.length() > 0 && seq.length() < MAX_LANE_CMD_LEN) {
        seq.toCharArray(currentConfig.leftSequence, MAX_LANE_CMD_LEN);
        Serial.println("LEFT CONFIG UPDATED");
        sendCommandAck(commandId, "LEFT_CONFIG_UPDATED");
      } else {
        Serial.println("LEFT CONFIG REJECTED");
        sendCommandAck(commandId, "REJECTED");
      }
    }
    else if (work.startsWith("set right ")) {
      String seq = work.substring(10);
      seq.trim();
      if (hostAdaptiveMode) {
        Serial.println("RIGHT CONFIG REJECTED ADAPTIVE OWNER");
        sendCommandAck(commandId, "REJECTED");
      } else if (seq.length() > 0 && seq.length() < MAX_LANE_CMD_LEN) {
        seq.toCharArray(currentConfig.rightSequence, MAX_LANE_CMD_LEN);
        Serial.println("RIGHT CONFIG UPDATED");
        sendCommandAck(commandId, "RIGHT_CONFIG_UPDATED");
      } else {
        Serial.println("RIGHT CONFIG REJECTED");
        sendCommandAck(commandId, "REJECTED");
      }
    }
    else if (work == "save") {
      if (hostAdaptiveMode) {
        Serial.println("SAVE REJECTED ADAPTIVE OWNER");
        sendCommandAck(commandId, "REJECTED");
      } else {
        saveConfig();
        sendCommandAck(commandId, "LANE_CONFIG_SAVED");
      }
    }
    else if (hostStopRequested && (work.startsWith("servo ") ||
             (work.startsWith("pwm ") && work != "pwm 0") ||
             (work.startsWith("motor ") && work != "motor 0") ||
             looksLikePulseGroups(work))) {
      Serial.println("MOTION INHIBITED");
      if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
    }
    else if (movingByPulses) {
      // Side-pass pulse phases can outlive hardcodeSequenceActive. They still
      // own the actuators and must report the same explicit deferred status.
      sendCommandAck(commandId, "BUSY_SEQUENCE");
    }
    else if (work == "left") {
      panel.setLeft();
    }
    else if (work == "right") {
      panel.setRight();
    }
    else if (work == "clear" || work == "clear leds" || work == "clearleds") {
      panel.clearPanel();
    }
    else if (work == "allleds" || work == "all leds on") {
      panel.allLedsOn();
    }
    else if (work == "resume") {
      exitForceStop();
    }
    else if (work.startsWith("pwm ") || work.startsWith("motor ")) {
      // PWM is canonical. "motor" remains a legacy alias for older hosts.
      const bool legacyMotorCommand = work.startsWith("motor ");
      const String pwmText = legacyMotorCommand ? work.substring(6) : work.substring(4);
      int requestedPWM = pwmText.toInt();
      const char* appliedAck = legacyMotorCommand ? "MOTOR_APPLIED" : "PWM_APPLIED";
      if (requestedPWM == 0) {
        // Neutral PWM may use the same bounded counter-torque sequence. It
        // does not latch hostStopRequested; explicit STOP remains distinct.
        const bool brakeStarted = beginReverseBrake(commandId, legacyMotorCommand ? 3 : 2);
        if (!brakeStarted) {
          stopMotor();
          if (!hostStopRequested) panel.clearPanel();
          sendCommandAck(commandId, appliedAck);
        }
      } else {
        if (adaptiveEmergencyLatched || adaptiveWatchdogLatched ||
            (hostAdaptiveMode &&
             millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS)) {
          stopMotor();
          Serial.println("PWM REJECTED ADAPTIVE LATCH");
          requestedPWM = 0;
        }
      }
      if (requestedPWM != 0) {
        if (!hostHeartbeatSeen ||
            millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS) {
          Serial.println("PWM REJECTED HOST HEARTBEAT");
          if (commandId) {
            Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED");
          }
        } else if (!controlProgressFresh()) {
          Serial.println("PWM REJECTED CONTROL PROGRESS");
          if (commandId) {
            Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED");
          }
        } else if (requestedPWM > 0 &&
                   currentFrontSensorGate() != FRONT_SENSOR_READY) {
          Serial.println("PWM REJECTED FRONT SENSOR");
          printFrontSensorDiagnostic();
          if (currentMotorSpeed != 0) {
            stopMotor();
            Serial.println("PWM HELD FRONT SENSOR");
          }
          if (commandId) {
            Serial.print("ACK "); Serial.print(commandId);
            Serial.println(" FRONT_SENSOR_BLOCKED");
          }
        } else {
          hostStopRequested = false;
          setMotorSpeed(requestedPWM);
          if (commandId) {
            Serial.print("ACK "); Serial.print(commandId); Serial.print(' ');
            Serial.println(appliedAck);
          }
        }
      }
    }
    else if (work.startsWith("servo ")) {
      startServoMoveImmediate(work.substring(6).toInt());
      if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" SERVO_APPLIED"); }
    }
    else if (hostAdaptiveMode && looksLikePulseGroups(work)) {
      Serial.println("PULSE REJECTED ADAPTIVE OWNER");
    }
    else {
      if (!hostHeartbeatSeen || millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS) {
        Serial.println("PULSE REJECTED HOST HEARTBEAT");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else if (!controlProgressFresh()) {
        Serial.println("PULSE REJECTED CONTROL PROGRESS");
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else if (currentFrontSensorGate() != FRONT_SENSOR_READY) {
        Serial.println("PULSE REJECTED FRONT SENSOR");
        printFrontSensorDiagnostic();
        if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED"); }
      } else {
        abortHardcodeSequence();
        queue.clear();
        queue.parseAndEnqueue(work);
        if (queue.count() > 0) {
          beginHardcodeSequence();
          if (commandId) { Serial.print("ACK "); Serial.print(commandId); Serial.println(" PULSE_ACCEPTED"); }
        } else if (commandId) {
          Serial.print("ACK "); Serial.print(commandId); Serial.println(" REJECTED");
        }
      }
    }
  }

  updateReverseBrake();

  int distSide = ultraSide.getCm();
  int dl = ultraLeft.getCm();
  int dr = ultraRight.getCm();

  bool normalObstacle = (dl > 0 && dl <= STOP_DISTANCE_CM) ||
      (frontSensorGuardEnabled && dr > 0 && dr <= STOP_DISTANCE_CM);
  bool pulseObstacle = (dl > 0 && dl <= PULSE_STOP_DISTANCE_CM) ||
      (frontSensorGuardEnabled && dr > 0 && dr <= PULSE_STOP_DISTANCE_CM);

  const FrontSensorGateResult frontGate = currentFrontSensorGate();
  if (frontSensorGuardEnabled &&
      (currentMotorSpeed > 0 ||
       (movingByPulses && !isPulsePaused && savedPulseSpeed > 0)) &&
      (frontGate == FRONT_SENSOR_INVALID || frontGate == FRONT_SENSOR_STALE)) {
    // A prolonged missing echo holds forward drive without deleting the pulse
    // step or remaining route. Pause preserves remaining encoder distance;
    // existing obstacle logic resumes only after a fresh, clear sample.
    if (movingByPulses && savedPulseSpeed > 0) {
      pausePulseMotor();
    } else {
      stopMotor();
    }
    Serial.println("FRONT_SENSOR_UNAVAILABLE_HOLD");
  }

  if (movingByPulses) {
    long pulseCount = getPulseCount();
    if (pulseCount != pulseLastProgressCount) {
      pulseLastProgressCount = pulseCount;
      pulseLastProgressAt = millis();
    }
    if (!isPulsePaused &&
        (millis() - pulseStepStartedAt > PULSE_STEP_TIMEOUT_MS ||
         (!pulseStartupRetryPending &&
          millis() - pulseLastProgressAt > PULSE_NO_PROGRESS_TIMEOUT_MS))) {
      abortHardcodeSequence();
      queue.clear();
      stopMotor();
      targetPulses = 0;
      hostStopRequested = true;
      pulseFaultLatched = true;
      startServoMoveImmediate(SERVO_CENTER);
      Serial.println("PULSE_PROGRESS_FAULT");
    }
  }

  if (frontSensorGuardEnabled && hostAdaptiveMode && currentMotorSpeed != 0 &&
      ultraRight.sampleValid &&
      (millis() - ultraRight.lastReadMs) <= (2 * ULTRA_INTERVAL_MS) &&
      ultraRight.getCm() <= adaptiveEmergencyDistanceCm) {
    adaptiveEmergencyLatched = true;
    adaptiveFrontStopSampleSeq = ultraRight.sampleSeq;
    hostStopRequested = true;
    stopMotor();
    startServoMoveImmediate(SERVO_CENTER);
    Serial.println("ADAPTIVE EMERGENCY STOP");
  }

  // The stricter stale/invalid front-range watchdog belongs to explicit host-adaptive mode.
  if (frontSensorGuardEnabled && hostAdaptiveMode && currentMotorSpeed != 0 &&
      (!ultraRight.sampleValid || (millis() - ultraRight.lastReadMs) > (2 * ULTRA_INTERVAL_MS))) {
    adaptiveEmergencyLatched = true;
    adaptiveWatchdogLatched = true;
    frontSensorFaultLatched = true;
    hostStopRequested = true;
    stopMotor();
    startServoMoveImmediate(SERVO_CENTER);
    Serial.println("ADAPTIVE FRONT SENSOR INVALID STOP");
  }

  // --- OBSTACLE & PAUSE LOGIC ---
  if (movingByPulses) {
    if (pulseObstacle) {
      if (!isPulsePaused) pausePulseMotor();
    } else {
      if (isPulsePaused &&
          (!frontSensorGuardEnabled ||
           (ultraRight.sampleValid && ultraRight.getCm() > PULSE_STOP_DISTANCE_CM))) {
        resumePulseMotor();
      }
    }
  } else if (!hostAdaptiveMode &&
             !hardcodeSequenceActive && queue.count() == 0) {
    // A host-accepted pulse route owns the queue from ACK until completion.
    // Obstacle lane automation must not silently replace or clear that route.
    if (lane == 'R' && normalObstacle) {
      if (!lane_changing_mode || hostStopRequested) {
        stopMotor();
        queue.clear();
        startServoMoveImmediate(SERVO_CENTER);
      } else if (laneState == LANE_NORMAL) {
        startLaneChangeLeft();
      }
    }
  }

  // Retry the same pulse step after its startup timeout. Do not dequeue or
  // start a later command while this active step is waiting for its retry.
  if (pulseStartupRetryPending && movingByPulses && !isPulsePaused &&
      !pulseObstacle &&
      (long)(millis() - pulseStartupRetryAt) >= 0) {
    pulseStartupRetryPending = false;
    initiateAdaptiveStartup(savedPulseSpeed, true);
  }

  // --- 10-PULSE SIDE SENSOR LOGIC ---
  if (laneState == LANE_LEFT) {
    if (sidePassState == SIDE_WAITING_OBSTACLE) {
      if (ultraSide.sampleValid && distSide > 0 && distSide <= SIDE_RETURN_DISTANCE_CM) {
        sidePassState = SIDE_SEEING_OBSTACLE;
      }
    } else if (sidePassState == SIDE_SEEING_OBSTACLE) {
      if (ultraSide.sampleValid && (millis() - ultraSide.lastReadMs) <= (2 * ULTRA_INTERVAL_MS) && distSide > SIDE_RETURN_DISTANCE_CM) {
        startSideForwardPulseStep();
      }
    } else if (sidePassState == SIDE_MOVING_FORWARD_10_PULSES) {
      if (distSide > 0 && distSide <= SIDE_RETURN_DISTANCE_CM) {
        // Hold this phase until it clears.
      }
    }
  }

  if (laneState == LANE_RETURNING && millis() - laneChangeStart >= 1000UL) finishLaneReturn();

  const bool pulseStartBlocked =
      pulseObstacle ||
      (frontSensorGuardEnabled && frontGate != FRONT_SENSOR_READY);
  if (!movingByPulses && queue.count() > 0 && pulseStartBlocked) {
    // Keep the accepted route intact while an obstacle or invalid guarded
    // front sample prevents the next segment from starting.
    if (currentMotorSpeed != 0) stopMotor();
  } else if (!movingByPulses && queue.count() > 0) {
    PulseCmd cmd;
    if (queue.dequeue(cmd)) startMotorByPulses(cmd.dir, cmd.speed, cmd.pulses, cmd.angle);
  }

  // Backward-compatible absolute completion logic check.
  if (movingByPulses && !isPulsePaused && abs(getPulseCount()) >= targetPulses) {
    completeHardcodeStep();
    if (sidePassState == SIDE_MOVING_FORWARD_10_PULSES && laneState == LANE_LEFT) {
      startReturnToRightLane();
    } else if (queue.count() > 0) {
      PulseCmd nextCmd;
      if (queue.dequeue(nextCmd)) {
        startMotorByPulses(nextCmd.dir, nextCmd.speed, nextCmd.pulses, nextCmd.angle);
      } else {
        stopMotor();
        startServoMoveImmediate(SERVO_CENTER);
        panel.clearPanel();
      }
    } else {
      stopMotor();
      startServoMoveImmediate(SERVO_CENTER);
      panel.clearPanel();
    }
  }

  // Release serial control only after the active pulse and queued commands finish.
  // Drain bytes received during the sequence so they cannot execute afterward.
  if (hardcodeSequenceActive && !movingByPulses && queue.count() == 0) {
    finishHardcodeSequence();
  }

  if (millis() - lastStatusSend >= STATUS_INTERVAL_MS) {
    lastStatusSend = millis();
    sendStatus();
  }
}

/* =========================
SERIAL EVENT
========================= */
void serialEvent() {
  size_t processed = 0;
  while (!stringComplete && Serial.available() && processed++ < 128) {
    char c = Serial.read();
    if (emergencyStopActive) continue;

    if (c == '\n' || c == '\r') {
      if (serialOverflow) {
        serialOverflow = false;
        serialLength = 0;
        serialLine[0] = '\0';
        Serial.println("COMMAND TOO LONG");
      } else if (serialLength) {
        serialLine[serialLength] = '\0';
        stringComplete = true;
      }
    } else if (!serialOverflow) {
      if (serialLength < SERIAL_LINE_MAX && c >= 32 && c < 127) {
        serialLine[serialLength++] = c;
      } else {
        serialOverflow = true;
        serialLength = 0;
      }
    }
  }
}

/* =========================
PARSER CHECK
========================= */
bool looksLikePulseGroups(const String &line) {
  if (line.length() == 0) return false;
  char c = tolower((unsigned char)line.charAt(0));
  return (c == 'f' || c == 'b');
}
