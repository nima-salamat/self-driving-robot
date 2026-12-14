#include <cstdlib>
#include <iostream>
#include <map>
#include <string>
#include <vector>
#include "UltrasonicSensor.h"

namespace {
struct EchoModel {
  int triggerPin = -1;
  int echoPin = -1;
  int distanceCm = -1; // Negative means no echo / disconnected sensor.
  bool triggerHigh = false;
  bool scheduled = false;
  unsigned long echoRiseUs = 0;
  unsigned long echoFallUs = 0;
};

unsigned long simulatedUs = 0;
std::vector<EchoModel> models;
std::map<int, int> pinModes;

EchoModel* byTrigger(int pin) {
  for (auto& model : models) if (model.triggerPin == pin) return &model;
  return nullptr;
}
EchoModel* byEcho(int pin) {
  for (auto& model : models) if (model.echoPin == pin) return &model;
  return nullptr;
}
void fail(const std::string& message) {
  std::cerr << "FAIL: " << message << "\n";
  std::exit(1);
}
void check(bool condition, const std::string& message) {
  if (!condition) fail(message);
  std::cout << "PASS: " << message << "\n";
}
void resetSimulation() {
  simulatedUs = 0;
  models.clear();
  pinModes.clear();
}
void registerSensor(int triggerPin, int echoPin, int distanceCm) {
  models.push_back(EchoModel{triggerPin, echoPin, distanceCm});
}
int sampleOne(int distanceCm, unsigned long timeoutUs) {
  resetSimulation();
  registerSensor(6, 7, distanceCm);
  NBUltrasonic sensor;
  sensor.begin(6, 7, timeoutUs, 120, 0);
  simulatedUs = 120000;
  sensor.update(millis()); // Trigger the simulated sensor.
  const unsigned long deadline = simulatedUs + timeoutUs + 1000;
  while (simulatedUs <= deadline && sensor.sampleSeq == 0) {
    simulatedUs += 10;
    sensor.update(millis());
  }
  return sensor.sampleValid ? sensor.getCm() : -1;
}
}

unsigned long millis() { return simulatedUs / 1000UL; }
unsigned long micros() { return simulatedUs; }
void pinMode(int pin, int mode) { pinModes[pin] = mode; }
void digitalWrite(int pin, int value) {
  EchoModel* model = byTrigger(pin);
  if (!model) return;
  if (value == HIGH) {
    model->triggerHigh = true;
  } else if (model->triggerHigh) {
    model->triggerHigh = false;
    if (model->distanceCm > 0) {
      model->echoRiseUs = simulatedUs + 100;
      model->echoFallUs = model->echoRiseUs +
                          (unsigned long)model->distanceCm * 58UL;
      model->scheduled = true;
    }
  }
}
int digitalRead(int pin) {
  EchoModel* model = byEcho(pin);
  if (!model || !model->scheduled) return LOW;
  return simulatedUs >= model->echoRiseUs &&
         simulatedUs < model->echoFallUs ? HIGH : LOW;
}
void delayMicroseconds(unsigned int us) { simulatedUs += us; }

int main() {
  check(sampleOne(250, 10000UL) == -1,
        "regression reproduced: 250 cm echo fails with the old 10 ms timeout");

  const int at250cm = sampleOne(250, 25000UL);
  check(at250cm >= 249 && at250cm <= 251,
        "250 cm echo is acquired with the 25 ms timeout");

  const int at400cm = sampleOne(400, 25000UL);
  check(at400cm >= 399 && at400cm <= 401,
        "400 cm nominal maximum HC-SR04 range is acquired");

  check(sampleOne(-1, 25000UL) == -1,
        "disconnected/no-echo sensor remains invalid after timeout");

  check(evaluateFrontSensorGate(true, 30, 10, 240, 10) == FRONT_SENSOR_READY,
        "fresh clear front reading permits forward motion");
  check(evaluateFrontSensorGate(true, 9, 10, 240, 10) == FRONT_SENSOR_TOO_CLOSE,
        "valid obstacle at 9 cm keeps the forward gate closed");
  check(evaluateFrontSensorGate(true, 30, 241, 240, 10) == FRONT_SENSOR_STALE,
        "a reading older than 240 ms keeps the forward gate closed");
  check(evaluateFrontSensorGate(false, 30, 10, 240, 10) == FRONT_SENSOR_INVALID,
        "invalid echo keeps the forward gate closed even if the last distance looks safe");

  std::cout << "All ultrasonic firmware simulation scenarios passed.\n";
  return 0;
}
