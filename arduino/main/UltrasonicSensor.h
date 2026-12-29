#pragma once
#include <Arduino.h>
#include <stdint.h>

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
