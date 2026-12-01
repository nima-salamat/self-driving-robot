#include <Servo.h>
#include <ctype.h>
#include <PulseQueue.h>
#include "Encoder.h"
#include <EEPROM.h>

/* ==========================================================================
   Motion Control Configuration
   ========================================================================== */
// Adaptive Startup Parameters
const int STARTUP_PWM_STEP = 5;               // PWM increment step when motor is stalled
const int STARTUP_CHECK_INTERVAL_MS = 400;      // Time interval (ms) between movement checks
const int STARTUP_MIN_PULSES = 3;              // Cumulative pulses required to confirm pulse-step movement
const int MAX_ALLOWED_PWM = 255;               // Maximum allowed PWM during adaptive startup
const int STARTUP_TIMEOUT_MS = 1000;            // One attempt window; a pulse step is never dropped on timeout
const unsigned long PULSE_STARTUP_RETRY_BASE_DELAY_MS = 1000UL;
const unsigned long PULSE_STARTUP_RETRY_MAX_DELAY_MS = 10000UL;
const unsigned long PULSE_STALL_MONITOR_TIMEOUT_MS = 2000UL;
const unsigned long HOST_HEARTBEAT_TIMEOUT_MS = 500UL;
const unsigned int MAX_SERIAL_INPUT_LENGTH = 512U;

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

uint16_t calculateChecksum(const LaneConfig& cfg) {
  uint16_t sum = 0;
  const uint8_t* ptr = (const uint8_t*)&cfg;
  // Sum all bytes except the checksum itself at the end of the struct
  size_t len = sizeof(LaneConfig) - sizeof(cfg.checksum);
  for (size_t i = 0; i < len; i++) {
    sum += ptr[i];
  }
  return sum;
}

void loadConfig() {
  EEPROM.get(EEPROM_ADDR, currentConfig);

  if (currentConfig.magic == CONFIG_MAGIC && currentConfig.checksum == calculateChecksum(currentConfig)) {
    Serial.println("LANE CONFIG LOADED");
  } else {
    // If invalid, corrupted, or first run, load defaults into RAM.
    currentConfig.magic = CONFIG_MAGIC;
    strncpy(currentConfig.leftSequence, "b 255 110 65 b 255 90 120", MAX_LANE_CMD_LEN);
    strncpy(currentConfig.rightSequence, "f 255 70 130 f 255 70 50", MAX_LANE_CMD_LEN);
    currentConfig.leftSequence[MAX_LANE_CMD_LEN - 1] = '\0';
    currentConfig.rightSequence[MAX_LANE_CMD_LEN - 1] = '\0';
    currentConfig.checksum = calculateChecksum(currentConfig);

    // Defaults are intentionally not written to EEPROM automatically.
    Serial.println("EEPROM DEFAULT CONFIG USED");
  }
}

void saveConfig() {
  currentConfig.magic = CONFIG_MAGIC;
  currentConfig.checksum = calculateChecksum(currentConfig);
  // EEPROM.put() updates only bytes that have changed on common Arduino EEPROM implementations.
  EEPROM.put(EEPROM_ADDR, currentConfig);
  Serial.println("LANE CONFIG SAVED");
}

/* =========================
CONFIG
========================= */
const unsigned long ULTRA_INTERVAL_MS = 120UL;
// pulseIn timeout: 10,000 us (roughly 170 cm maximum round-trip range).
const unsigned long ULTRA_TIMEOUT_US  = 10000UL;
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
ACCURATE NON-BLOCKING ULTRASONIC
========================= */
struct NBUltrasonic {
  int trigPin;
  int echoPin;
  unsigned long lastReadMs;
  int distanceCm;
  unsigned long timeoutUs;
  unsigned long intervalMs;
  unsigned long sampleSeq;
  bool sampleValid;

  NBUltrasonic() {}

  void begin(int tPin, int ePin, unsigned long timeout_us, unsigned long interval_msec, unsigned long offset_ms) {
    trigPin = tPin;
    echoPin = ePin;
    timeoutUs = timeout_us;
    intervalMs = interval_msec;
    lastReadMs = millis() + offset_ms;
    distanceCm = -1;
    sampleSeq = 0;
    sampleValid = false;
    pinMode(trigPin, OUTPUT);
    pinMode(echoPin, INPUT);
    digitalWrite(trigPin, LOW);
  }

  void update(unsigned long nowMs) {
    if ((long)(nowMs - lastReadMs) >= (long)intervalMs) {
      lastReadMs = nowMs;
      digitalWrite(trigPin, LOW);
      delayMicroseconds(2);
      digitalWrite(trigPin, HIGH);
      delayMicroseconds(10);
      digitalWrite(trigPin, LOW);
      unsigned long durationUs = pulseIn(echoPin, HIGH, timeoutUs);

      if (durationUs == 0) {
        distanceCm = -1;
        sampleValid = false;
      } else {
        int cm = (int)(durationUs / 58UL);
        if (cm <= 0) cm = -1;
        distanceCm = cm;
        sampleValid = cm > 0;
      }
      sampleSeq++;
    }
  }

  int getCm() { return distanceCm; }
};

/* =========================
OBJECTS
========================= */
NBUltrasonic ultraLeft;
NBUltrasonic ultraRight;
NBUltrasonic ultraSide;

/* =========================
MOTOR STATE
========================= */
bool movingByPulses = false;
long targetPulses = 0;
int currentMotorSpeed = 0;
int motorDirection = 1;
// Separate signed estimate; raw segment count remains resettable for PulseQueue.
volatile long cumulativeSignedPulses = 0;
long lastRawForOdometry = 0;
uint16_t odometryEpoch = 1; // host also declares a discontinuity on serial reconnect.
bool encoderTelemetryEnabled = false;
bool hostAdaptiveMode = false;
bool adaptiveEmergencyLatched = false;
bool adaptiveWatchdogLatched = false;
int adaptiveEmergencyDistanceCm = 4;
unsigned long lastHostHeartbeatMs = 0;
bool hostHeartbeatSeen = false;
const unsigned long ADAPTIVE_HEARTBEAT_TIMEOUT_MS = 500UL;
unsigned long adaptiveFrontStopSampleSeq = 0;

bool isPulsePaused = false;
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
uint8_t pulseStartupRetryCount = 0;
long pulseLastProgressCount = 0;
unsigned long pulseLastProgressAt = 0;
bool pulsePauseLeftRequired = false;
bool pulsePauseRightRequired = false;
unsigned long pulsePauseLeftSampleSeq = 0;
unsigned long pulsePauseRightSampleSeq = 0;

// Direct motor commands received from Python use the requested PWM as a FLOOR.
// adaptiveDirectBoostPWM is the extra PWM learned during startup (0..255).
// Repeated host commands do not restart the startup timer.
bool adaptiveDirectControlActive = false;
int adaptiveRequestedSpeed = 0;  // signed, clamped Python motor request
int adaptiveDirectBoostPWM = 0;   // learned extra PWM above the current request

/* =========================
PULSE QUEUE
========================= */
PulseQueue queue(16);

// Ignore serial input for the full lifetime of a queued hardcoded sequence.
bool hardcodeSequenceActive = false;

/* =========================
LANE LOGIC
========================= */
// Do not run EEPROM lane sequences before fresh host SET commands arrive.
bool lane_changing_mode = false;
char lane = 'R';
// A host stop must not be undone by the ultrasonic lane-change automation.
bool hostStopRequested = false;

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
String inputString = "";
bool stringComplete = false;
bool serialInputOverflow = false;

bool emergencyStopActive = false;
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
void pausePulseMotor();
void resumePulseMotor();
void startServoMoveImmediate(int target);
void startMotorByPulses(char dirChar, int speedVal, int pulses, int servoAngle);
void startLaneChangeLeft();
void startReturnToRightLane();
void finishLaneReturn();
void startSideForwardPulseStep();
bool looksLikePulseGroups(const String &line);
bool validatePulseSequence(const String &sequence);
unsigned long nextPulseRetryDelayMs();
void schedulePulseRetry(unsigned long now, const char *reason);
void updatePulsePauseRecovery();
void monitorPulseProgress();
void serviceHardcodeHeartbeatWatchdog();
char motionChar();
void sendStatus();
void serialEvent();
void synchronizeOdometry();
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

  // Initialize Lane Parameters from EEPROM
  loadConfig();

  pinMode(IN1, OUTPUT);
  pinMode(IN2, OUTPUT);
  pinMode(M1, OUTPUT);
  pinMode(M2, OUTPUT);

  encoder.begin();
  lastHostHeartbeatMs = millis();
  hostHeartbeatSeen = false;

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

long getPulseCount() {
  return encoder.getCount();
}

// Counts each raw delta once, assigning sign from commanded motor direction.
// This is not quadrature direction sensing; coast/reversal pulses are uncertain.
void synchronizeOdometry() {
  long raw = getPulseCount();
  long delta = raw - lastRawForOdometry;
  // Encoder.h exposes AVR `int` storage (16-bit on the target Mega). Repair
  // only its natural signed wrap; discontinuities are otherwise left to host.
  if (delta > 30000L) delta -= 65536L;
  else if (delta < -30000L) delta += 65536L;
  if (delta > 0 || delta < 0) {
    int direction = motorDirection;
    if (currentMotorSpeed < 0) direction = -1;
    else if (currentMotorSpeed > 0) direction = 1;
    cumulativeSignedPulses += (long long)abs(delta) * direction;
  }
  lastRawForOdometry = raw;
}

void resetPulseCount() {
  synchronizeOdometry();
  encoder.reset();
  lastRawForOdometry = 0;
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

void stopMotor() {
  safeMotorDirectionChange(0);
  movingByPulses = false;
  isPulsePaused = false;
  inAdaptiveStartup = false;
  pulseStartupRetryPending = false;
  pulseStartupRetryCount = 0;
  pulsePauseLeftRequired = false;
  pulsePauseRightRequired = false;
  adaptiveDirectControlActive = false;
  adaptiveRequestedSpeed = 0;
  adaptiveDirectBoostPWM = 0;
}

void pausePulseMotor() {
  pulsePauseLeftRequired =
    ultraLeft.sampleValid && ultraLeft.getCm() > 0 &&
    ultraLeft.getCm() <= PULSE_STOP_DISTANCE_CM;
  pulsePauseRightRequired =
    ultraRight.sampleValid && ultraRight.getCm() > 0 &&
    ultraRight.getCm() <= PULSE_STOP_DISTANCE_CM;
  pulsePauseLeftSampleSeq = ultraLeft.sampleSeq;
  pulsePauseRightSampleSeq = ultraRight.sampleSeq;

  safeMotorDirectionChange(0);
  isPulsePaused = true;
  inAdaptiveStartup = false;
  pulseStartupRetryPending = false;

  // Track ONLY the remaining distance.
  long pulsesTravelled = abs(getPulseCount());
  targetPulses = targetPulses - pulsesTravelled;
  if (targetPulses < 0) targetPulses = 0;

  // Reset encoder so resume starts from 0 counting towards remaining distance.
  noInterrupts();
  resetPulseCount();
  interrupts();
  pulseStartupInitialEncoderCount = getPulseCount();
  pulseLastProgressCount = getPulseCount();
  pulseLastProgressAt = millis();
}

void resumePulseMotor() {
  pulseStartupInitialEncoderCount = getPulseCount();
  pulseLastProgressCount = getPulseCount();
  pulseLastProgressAt = millis();
  pulseStartupRetryPending = false;
  pulsePauseLeftRequired = false;
  pulsePauseRightRequired = false;
  initiateAdaptiveStartup(savedPulseSpeed, true);
  isPulsePaused = false;
}

void startServoMoveImmediate(int target) {
  if (target < SERVO_MIN) target = SERVO_MIN;
  if (target > SERVO_MAX) target = SERVO_MAX;
  myServo.write(target);
  servoCurrent = target;
}

void startMotorByPulses(char dirChar, int speedVal, int pulses, int servoAngle) {
  if (hostAdaptiveMode || pulses <= 0) return;

  noInterrupts();
  resetPulseCount();
  interrupts();

  targetPulses = pulses;
  movingByPulses = true;
  isPulsePaused = false;
  pulseStartupInitialEncoderCount = getPulseCount();
  pulseStartupRetryPending = false;
  pulseStartupRetryCount = 0;
  pulseLastProgressCount = getPulseCount();
  pulseLastProgressAt = millis();
  pulsePauseLeftRequired = false;
  pulsePauseRightRequired = false;
  adaptiveDirectControlActive = false;
  adaptiveRequestedSpeed = 0;
  adaptiveDirectBoostPWM = 0;
  motorDirection = (tolower((unsigned char)dirChar) == 'f') ? 1 : -1;

  int boundedSpeed = abs(clampPWM(speedVal));
  if (boundedSpeed == 0) boundedSpeed = 1;
  savedPulseSpeed = boundedSpeed * motorDirection;
  initiateAdaptiveStartup(savedPulseSpeed, true);
  startServoMoveImmediate(servoAngle);
}

/* =========================
FORCE STOP / RESUME
========================= */
void clearSerialBuffers() {
  inputString = "";
  stringComplete = false;
  serialInputOverflow = false;
  while (Serial.available()) Serial.read();
}

void enterForceStop() {
  emergencyStopActive = true;
  if (hostAdaptiveMode) adaptiveWatchdogLatched = true;
  hostAdaptiveMode = false;
  hostStopRequested = true;
  queue.clear();
  hardcodeSequenceActive = false;
  stopMotor();
  targetPulses = 0;
  laneState = LANE_NORMAL;
  lane = 'R';
  laneChangeStart = 0;
  sidePassState = SIDE_WAITING_OBSTACLE;
  startServoMoveImmediate(SERVO_CENTER);
  clearSerialBuffers();
  panel.setForceStop();
}

void exitForceStop() {
  emergencyStopActive = false;
  clearSerialBuffers();
  panel.clearPanel();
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
  if (laneState != LANE_NORMAL || movingByPulses ||
      hardcodeSequenceActive || queue.count() > 0 || hostStopRequested) return;

  String sequence(currentConfig.leftSequence);
  if (!validatePulseSequence(sequence)) {
    stopMotor();
    queue.clear();
    hostStopRequested = true;
    panel.setStop();
    Serial.println("LANE LEFT SEQUENCE REJECTED");
    return;
  }

  queue.clear();
  queue.parseAndEnqueue(sequence);
  if (queue.count() == 0) {
    hostStopRequested = true;
    panel.setStop();
    Serial.println("LANE LEFT SEQUENCE EMPTY");
    return;
  }

  hardcodeSequenceActive = true;
  laneState = LANE_LEFT;
  lane = 'L';
  laneChangeStart = millis();
  sidePassState = SIDE_WAITING_OBSTACLE;
  panel.setLeft();
}

void startReturnToRightLane() {
  if (laneState == LANE_RETURNING || hostStopRequested) return;

  if (movingByPulses) {
    if (isPulsePaused || abs(getPulseCount()) < targetPulses) return;
    stopMotor();
  } else if (queue.count() > 0) {
    return;
  }

  String sequence(currentConfig.rightSequence);
  if (!validatePulseSequence(sequence)) {
    queue.clear();
    hardcodeSequenceActive = false;
    hostStopRequested = true;
    panel.setStop();
    Serial.println("LANE RIGHT SEQUENCE REJECTED");
    return;
  }

  queue.clear();
  queue.parseAndEnqueue(sequence);
  if (queue.count() == 0) {
    hardcodeSequenceActive = false;
    hostStopRequested = true;
    panel.setStop();
    Serial.println("LANE RIGHT SEQUENCE EMPTY");
    return;
  }

  hardcodeSequenceActive = true;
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
  if (movingByPulses) return;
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
  Serial.print(movingByPulses ? 1 : 0);
  if (encoderTelemetryEnabled) {
    synchronizeOdometry();
    Serial.print(" ODOM1 ");
    Serial.print(cumulativeSignedPulses);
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
  }
  Serial.println();
}

/* ==========================================================================
   MOTION LOGIC
   ========================================================================== */

bool ensureMotorIsMoving(long currentCount, long lastCount, int minPulses) {
  return abs(currentCount - lastCount) >= minPulses;
}

unsigned long nextPulseRetryDelayMs() {
  if (pulseStartupRetryCount < 255U) ++pulseStartupRetryCount;
  unsigned long delayMs = PULSE_STARTUP_RETRY_BASE_DELAY_MS;
  for (uint8_t i = 1; i < pulseStartupRetryCount &&
                       delayMs < PULSE_STARTUP_RETRY_MAX_DELAY_MS; ++i) {
    if (delayMs > PULSE_STARTUP_RETRY_MAX_DELAY_MS / 2UL) {
      delayMs = PULSE_STARTUP_RETRY_MAX_DELAY_MS;
      break;
    }
    delayMs *= 2UL;
  }
  if (delayMs > PULSE_STARTUP_RETRY_MAX_DELAY_MS) delayMs = PULSE_STARTUP_RETRY_MAX_DELAY_MS;
  return delayMs;
}

void schedulePulseRetry(unsigned long now, const char *reason) {
  unsigned long delayMs = nextPulseRetryDelayMs();
  pulseStartupRetryPending = true;
  pulseStartupRetryAt = now + delayMs;
  pulseLastProgressCount = getPulseCount();
  pulseLastProgressAt = now;

  Serial.print("PULSE RETRY ");
  Serial.print(reason);
  Serial.print(" #");
  Serial.print(pulseStartupRetryCount);
  Serial.print(" PWM ");
  Serial.print(MAX_ALLOWED_PWM);
  Serial.print(" DELAY_MS ");
  Serial.println(delayMs);
}

// Encoder startup timeout never dequeues or discards the active pulse step.
void applyAdaptiveStartupPWM() {
  if (!inAdaptiveStartup) return;
  unsigned long now = millis();
  if (now - lastStartupCheckTime < (unsigned long)STARTUP_CHECK_INTERVAL_MS) return;

  long currentCount = getPulseCount();
  bool movementDetected = false;
  if (isAdaptiveStartupPulseMode && movingByPulses) {
    long requiredPulses = STARTUP_MIN_PULSES;
    if (targetPulses > 0 && targetPulses < requiredPulses) requiredPulses = targetPulses;
    if (requiredPulses < 1) requiredPulses = 1;
    movementDetected =
      abs(currentCount - pulseStartupInitialEncoderCount) >= requiredPulses;
  } else {
    movementDetected = ensureMotorIsMoving(currentCount, startupLastEncoderCount, STARTUP_MIN_PULSES);
  }

  if (movementDetected) {
    inAdaptiveStartup = false;
    if (isAdaptiveStartupPulseMode && movingByPulses) {
      savedPulseSpeed = startupCurrentPWM * (startupDirectionPositive ? 1 : -1);
      pulseStartupRetryCount = 0;
      pulseLastProgressCount = currentCount;
      pulseLastProgressAt = now;
    } else if (adaptiveDirectControlActive) {
      int requestedPWM = abs(adaptiveRequestedSpeed);
      adaptiveDirectBoostPWM = startupCurrentPWM - requestedPWM;
      if (adaptiveDirectBoostPWM < 0) adaptiveDirectBoostPWM = 0;
    }
  } else if (now - startupStartTime >= (unsigned long)STARTUP_TIMEOUT_MS) {
    inAdaptiveStartup = false;
    if (isAdaptiveStartupPulseMode && movingByPulses) {
      startupCurrentPWM = MAX_ALLOWED_PWM;
      savedPulseSpeed = MAX_ALLOWED_PWM * (startupDirectionPositive ? 1 : -1);
      safeMotorDirectionChange(0);
      schedulePulseRetry(now, "STARTUP");
    } else {
      stopMotor();
    }
  } else {
    int requestedPWM = adaptiveDirectControlActive ? abs(adaptiveRequestedSpeed) : 0;
    if (startupCurrentPWM < requestedPWM) startupCurrentPWM = requestedPWM;
    if (startupCurrentPWM < MAX_ALLOWED_PWM) {
      startupCurrentPWM += STARTUP_PWM_STEP;
      if (startupCurrentPWM > MAX_ALLOWED_PWM) startupCurrentPWM = MAX_ALLOWED_PWM;
    }
    safeMotorDirectionChange(startupCurrentPWM * (startupDirectionPositive ? 1 : -1));
  }

  startupLastEncoderCount = currentCount;
  lastStartupCheckTime = now;
}

void monitorPulseProgress() {
  if (!movingByPulses || isPulsePaused || inAdaptiveStartup ||
      pulseStartupRetryPending || currentMotorSpeed == 0) return;

  unsigned long now = millis();
  long currentCount = getPulseCount();
  if (currentCount != pulseLastProgressCount) {
    pulseLastProgressCount = currentCount;
    pulseLastProgressAt = now;
    return;
  }
  if (now - pulseLastProgressAt < PULSE_STALL_MONITOR_TIMEOUT_MS) return;

  startupDirectionPositive = savedPulseSpeed >= 0;
  savedPulseSpeed = MAX_ALLOWED_PWM * (startupDirectionPositive ? 1 : -1);
  pulseStartupInitialEncoderCount = currentCount;
  startupLastEncoderCount = currentCount;
  safeMotorDirectionChange(0);
  schedulePulseRetry(now, "STALL");
}

void updatePulsePauseRecovery() {
  if (!isPulsePaused) return;
  if (pulsePauseLeftRequired &&
      ultraLeft.sampleSeq != pulsePauseLeftSampleSeq &&
      ultraLeft.sampleValid && ultraLeft.getCm() > PULSE_STOP_DISTANCE_CM) {
    pulsePauseLeftRequired = false;
  }
  if (pulsePauseRightRequired &&
      ultraRight.sampleSeq != pulsePauseRightSampleSeq &&
      ultraRight.sampleValid && ultraRight.getCm() > PULSE_STOP_DISTANCE_CM) {
    pulsePauseRightRequired = false;
  }
  if (!pulsePauseLeftRequired && !pulsePauseRightRequired) resumePulseMotor();
}

void serviceHardcodeHeartbeatWatchdog() {
  if (!hostHeartbeatSeen ||
      (!hardcodeSequenceActive && !movingByPulses) || hostAdaptiveMode) return;
  unsigned long now = millis();
  if (now - lastHostHeartbeatMs <= HOST_HEARTBEAT_TIMEOUT_MS) return;

  queue.clear();
  stopMotor();
  targetPulses = 0;
  hardcodeSequenceActive = false;
  laneState = LANE_NORMAL;
  lane = 'R';
  laneChangeStart = 0;
  sidePassState = SIDE_WAITING_OBSTACLE;
  startServoMoveImmediate(SERVO_CENTER);
  clearSerialBuffers();
  panel.setStop();
  Serial.println("HOST HEARTBEAT STOP");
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
  if (hostAdaptiveMode && currentMotorSpeed != 0 &&
      millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS) {
    stopMotor();
    startServoMoveImmediate(SERVO_CENTER);
    adaptiveWatchdogLatched = true;
    hostStopRequested = true;
    Serial.println("ADAPTIVE WATCHDOG STOP");
  }

  // Serial commands are processed here only when no hardcoded queue owns motion.
  if (stringComplete) {
    inputString.trim();
    String work = inputString;
    work.toLowerCase();

    inputString = "";
    stringComplete = false;

    if (work == "heartbeat") {
      lastHostHeartbeatMs = millis();
      hostHeartbeatSeen = true;
    }
    else if (hardcodeSequenceActive && work != "stop" && work != "motor 0") {
      // The active route owns actuators; heartbeat and STOP are serviced above.
    }
    else if (work == "motion enable") {
      if (adaptiveEmergencyLatched || adaptiveWatchdogLatched) {
        Serial.println("MOTION ENABLE REJECTED ADAPTIVE LATCH");
      } else if (movingByPulses || queue.count() > 0 || currentMotorSpeed != 0) {
        Serial.println("MOTION ENABLE REJECTED BUSY");
      } else {
        hostStopRequested = false;
        panel.clearPanel();
        Serial.println("MOTION ENABLE ACK");
      }
    }
    else if (work == "encoder telemetry on") {
      encoderTelemetryEnabled = true;
      synchronizeOdometry();
      Serial.println("ENCODER TELEMETRY ODOM1 ON");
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
        hostStopRequested = false;
        lastHostHeartbeatMs = millis();
        Serial.println("LANE ADAPTIVE ACK");
      }
    }
    else if (work == "lane adaptive release") {
      if (!hostAdaptiveMode || !adaptiveEmergencyLatched || !ultraRight.sampleValid || ultraRight.getCm() <= adaptiveEmergencyDistanceCm) {
        Serial.println("LANE ADAPTIVE RELEASE REJECTED");
      } else {
        adaptiveEmergencyLatched = false;
        hostStopRequested = false;
        Serial.println("LANE ADAPTIVE RELEASE ACK");
      }
    }
    else if (work == "stop" || work == "motor 0") {
      queue.clear();
      stopMotor();
      targetPulses = 0;
      laneState = LANE_NORMAL;
      lane = 'R';
      laneChangeStart = 0;
      sidePassState = SIDE_WAITING_OBSTACLE;
      hostStopRequested = true;
      startServoMoveImmediate(SERVO_CENTER);
      panel.setStop();
    }
    else if (work == "lane manual" || work == "lane stop") {
      lane_changing_mode = false;
      hostAdaptiveMode = false;
      Serial.println("LANE MANUAL ACK");
    }
    else if (work == "lane auto") {
      if (hostAdaptiveMode) {
        Serial.println("LANE AUTO REJECTED ADAPTIVE OWNER");
      } else {
        lane_changing_mode = true;
      }
    }
    else if (work.startsWith("set left ")) {
      String seq = work.substring(9);
      seq.trim();
      if (hostAdaptiveMode) {
        Serial.println("LEFT CONFIG REJECTED ADAPTIVE OWNER");
      } else if (seq.length() > 0 && seq.length() < MAX_LANE_CMD_LEN &&
                 validatePulseSequence(seq)) {
        seq.toCharArray(currentConfig.leftSequence, MAX_LANE_CMD_LEN);
        Serial.println("LEFT CONFIG UPDATED");
      } else {
        Serial.println("LEFT CONFIG REJECTED INVALID SEQUENCE");
      }
    }
    else if (work.startsWith("set right ")) {
      String seq = work.substring(10);
      seq.trim();
      if (hostAdaptiveMode) {
        Serial.println("RIGHT CONFIG REJECTED ADAPTIVE OWNER");
      } else if (seq.length() > 0 && seq.length() < MAX_LANE_CMD_LEN &&
                 validatePulseSequence(seq)) {
        seq.toCharArray(currentConfig.rightSequence, MAX_LANE_CMD_LEN);
        Serial.println("RIGHT CONFIG UPDATED");
      } else {
        Serial.println("RIGHT CONFIG REJECTED INVALID SEQUENCE");
      }
    }
    else if (work == "save") {
      if (hostAdaptiveMode) Serial.println("SAVE REJECTED ADAPTIVE OWNER");
      else saveConfig();
    }
    else if (movingByPulses) {
      // Preserve ownership of motion by the active encoder pulse sequence.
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
    else if (work.startsWith("motor ")) {
      int requestedSpeed = work.substring(6).toInt();
      if (requestedSpeed == 0) {
        queue.clear();
        stopMotor();
        targetPulses = 0;
        laneState = LANE_NORMAL;
        lane = 'R';
        laneChangeStart = 0;
        sidePassState = SIDE_WAITING_OBSTACLE;
        hostStopRequested = true;
        startServoMoveImmediate(SERVO_CENTER);
        panel.setStop();
      } else {
        if (adaptiveEmergencyLatched || adaptiveWatchdogLatched || (hostAdaptiveMode && millis() - lastHostHeartbeatMs > ADAPTIVE_HEARTBEAT_TIMEOUT_MS)) {
          stopMotor();
          Serial.println("MOTOR REJECTED ADAPTIVE LATCH");
          requestedSpeed = 0;
        }
      }
      if (requestedSpeed != 0) {
        hostStopRequested = false;
        // Adaptive PWM applies in BOTH manual and host-adaptive modes.
        setMotorSpeed(requestedSpeed);
      }
    }
    else if (work.startsWith("servo ")) {
      startServoMoveImmediate(work.substring(6).toInt());
    }
    else if (hostAdaptiveMode && looksLikePulseGroups(work)) {
      Serial.println("PULSE REJECTED ADAPTIVE OWNER");
    }
    else if (looksLikePulseGroups(work) && !validatePulseSequence(work)) {
      Serial.println("PULSE SEQUENCE REJECTED INVALID FORMAT");
    }
    else {
      queue.clear();
      queue.parseAndEnqueue(work);
      if (queue.count() > 0) hardcodeSequenceActive = true;
      else if (looksLikePulseGroups(work)) Serial.println("PULSE SEQUENCE REJECTED EMPTY QUEUE");
    }
  }

  serviceHardcodeHeartbeatWatchdog();

  int distSide = ultraSide.getCm();
  int dl = ultraLeft.getCm();
  int dr = ultraRight.getCm();

  bool normalObstacle = (dl > 0 && dl <= STOP_DISTANCE_CM) || (dr > 0 && dr <= STOP_DISTANCE_CM);
  bool pulseObstacle = (dl > 0 && dl <= PULSE_STOP_DISTANCE_CM) || (dr > 0 && dr <= PULSE_STOP_DISTANCE_CM);

  if (hostAdaptiveMode && currentMotorSpeed != 0 && ultraRight.sampleValid &&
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
  if (hostAdaptiveMode && currentMotorSpeed != 0 &&
      (!ultraRight.sampleValid || (millis() - ultraRight.lastReadMs) > (2 * ULTRA_INTERVAL_MS))) {
    adaptiveEmergencyLatched = true;
    adaptiveWatchdogLatched = true;
    hostStopRequested = true;
    stopMotor();
    startServoMoveImmediate(SERVO_CENTER);
    Serial.println("ADAPTIVE FRONT SENSOR INVALID STOP");
  }

  // --- OBSTACLE & PAUSE LOGIC ---
  if (movingByPulses) {
    if (pulseObstacle && !isPulsePaused) pausePulseMotor();
    if (isPulsePaused) updatePulsePauseRecovery();
  } else if (!hostAdaptiveMode) {
    if (!movingByPulses && !hardcodeSequenceActive && queue.count() == 0 &&
        lane == 'R' && normalObstacle) {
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
    // Keep pulseStartupInitialEncoderCount unchanged across startup retries:
    // slow progress from earlier attempts still counts toward this step.
    initiateAdaptiveStartup(savedPulseSpeed, true);
  }

  monitorPulseProgress();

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

  if (laneState == LANE_RETURNING && !movingByPulses &&
      queue.count() == 0 && millis() - laneChangeStart >= 1000UL) {
    finishLaneReturn();
  }

  if (!movingByPulses && queue.count() > 0) {
    PulseCmd cmd;
    if (queue.dequeue(cmd)) startMotorByPulses(cmd.dir, cmd.speed, cmd.pulses, cmd.angle);
  }

  // Backward-compatible absolute completion logic check.
  if (movingByPulses && !isPulsePaused && abs(getPulseCount()) >= targetPulses) {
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
    clearSerialBuffers();
    hardcodeSequenceActive = false;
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
  if (stringComplete) return;
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') {
      if (serialInputOverflow) {
        serialInputOverflow = false;
        inputString = "";
        Serial.println("SERIAL COMMAND REJECTED LINE TOO LONG");
        return;
      }
      if (inputString.length() > 0) stringComplete = true;
      return;
    }
    if (serialInputOverflow) continue;
    if (inputString.length() < MAX_SERIAL_INPUT_LENGTH) {
      inputString += c;
    } else {
      inputString = "";
      serialInputOverflow = true;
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

bool validatePulseSequence(const String &sequence) {
  if (sequence.length() == 0 || sequence.length() > MAX_SERIAL_INPUT_LENGTH) return false;
  unsigned int position = 0;
  unsigned int tokenCount = 0;
  while (position < sequence.length()) {
    while (position < sequence.length() &&
           isspace((unsigned char)sequence.charAt(position))) ++position;
    if (position >= sequence.length()) break;
    unsigned int start = position;
    while (position < sequence.length() &&
           !isspace((unsigned char)sequence.charAt(position))) ++position;
    unsigned int tokenLength = position - start;
    if (tokenLength == 0 || tokenLength > 5 || tokenCount >= 64) return false;
    String token = sequence.substring(start, position);
    if ((tokenCount % 4) == 0) {
      if (tokenLength != 1 ||
          (token.charAt(0) != 'f' && token.charAt(0) != 'b')) return false;
    } else {
      unsigned long value = 0;
      for (unsigned int i = 0; i < tokenLength; ++i) {
        char digit = token.charAt(i);
        if (!isDigit(digit)) return false;
        value = value * 10UL + (unsigned long)(digit - '0');
      }
      if ((tokenCount % 4) == 1 && value > 255UL) return false;
      if ((tokenCount % 4) == 2 && (value < 1UL || value > 10000UL)) return false;
      if ((tokenCount % 4) == 3 && value > 180UL) return false;
    }
    ++tokenCount;
  }
  return tokenCount >= 4 && tokenCount <= 64 && (tokenCount % 4) == 0;
}
