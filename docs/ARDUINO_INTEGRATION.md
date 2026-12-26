# Arduino Integration

## Supported firmware

The repository supports one physical Arduino firmware sketch:

```text
arduino/main/main.ino
```

It targets an Arduino Mega 2560 and is the firmware used by Python City and Race modes. Open the `arduino/main` directory as the sketch in Arduino IDE; do not combine it with other sketch sources.

Install the bundled `Encoder.zip` and `PulseQueue.zip` libraries from `arduino/libraries/` through **Sketch → Include Library → Add .ZIP Library**. The AVR core supplies `Servo` and `EEPROM`.

## Automatic upload at Python startup

Install **Arduino CLI** and make the `arduino-cli` executable available on `PATH` (or set the `ARDUINO_CLI` environment variable). The Python runtime can then prepare missing AVR core/libraries from the repository and flash the firmware without opening Arduino IDE.

From the repository root:

```bash
python python/main.py --mode city --upload-arduino --stream
```

Or from the `python/` directory:

```bash
python main.py --mode city --upload-arduino --stream
```

The uploader uses the configured `SERIAL_PORT`, targets `arduino:avr:mega:cpu=atmega2560`, compiles the single supported `arduino/main` sketch, uploads it and asks Arduino CLI to verify the result. It runs before City/Race constructs `RobotController`, so the Python serial worker does not hold the port during programming. Missing AVR core and sketch libraries are installed on first use; existing installed versions are not upgraded.

This is an explicit opt-in: ordinary starts do not flash the board. The option is unavailable in simulator modes and when Arduino is disabled. A missing CLI, missing port, compile error or upload/verification error aborts startup before the robot control loop is entered. The first run may need an internet connection to install the AVR core and libraries.

## Responsibility boundary

Python owns camera capture, perception, lane/sign decisions, high-level route selection and steering requests. The Arduino owns low-level motor outputs, steering-servo writes, ultrasonic sensor polling, encoder pulse counting, pulse-sequence execution and firmware-side safety behavior.

The main Python boundary consists of:

- `python/arduino/arduino_connection.py`: serial transport, connection state, background telemetry draining, serial heartbeat/reconnect lifecycle, host control-progress lease renewals and command writes.
- `python/controller/controller.py`: high-level movement/steering methods and use of the serial transport.
- `arduino/main/main.ino`: the single supported Mega 2560 firmware.

The transport is asynchronous. Command-write success means the host wrote bytes to the serial connection; it does not prove that the motor moved, the servo reached its requested angle, or an encoder maneuver completed.

## Serial and pulse protocol

The serial rate is 115200 baud. The firmware accepts newline-delimited ASCII commands, including motor/servo control, `stop`, `heartbeat`, `control lease enable`, `control progress`, left/right route configuration, `save` and lane-control commands.

### Connection and motion lease handshake

A serial reconnect is not considered complete until the MCU returns correlated `STOPPED` and `CONTROL_LEASE_ENABLED` acknowledgements. Firmware without the control-progress protocol remains disconnected deliberately; upload the current `arduino/main/main.ino` rather than bypassing this handshake.

The background heartbeat is only a transport watchdog. Python renews the separate 500 ms control-progress lease from the City/Race control loop after a fresh camera frame, perception result and safety arbitration. The MCU inhibits motion when that lease expires, even if the serial heartbeat thread is still running. It also rejects fresh motor/pulse starts until a control-progress renewal has been received.

A pulse group uses four tokens:

```text
f <PWM> <encoder-pulses> <servo-angle>
b <PWM> <encoder-pulses> <servo-angle>
```

Multiple groups can be sent in one sequence line. The firmware validates route commands and executes them through its encoder pulse queue. It stores left/right lane routes in EEPROM.

### Manual commands while software-stopped

`RUN_LVL=STOP` disables movement; it does not disable the connected serial maintenance console. The Stream Arduino Commands panel and `arduino.send` terminal command may still send firmware commands that do not start motion or release a safety latch.

Allowed examples while stopped:

```text
status
heartbeat
stop
motor 0
lane manual
lane stop
set left f 120 50 95
set right b 120 50 95
save
encoder telemetry on
encoder telemetry off
clear leds
```

Left/right route updates are checked against the firmware's four-token group format, PWM/encoder/servo ranges and EEPROM buffer size before they are sent. Route updates change stored configuration only; `save` persists it to EEPROM. They do not start the configured route.

Motion or safety-release commands remain blocked while a Python software stop, controller inhibit, STOP-sign hold or Race start gate is active. This includes non-zero `motor`, `servo`, pulse groups, `lane auto`, `resume`, `motion enable` and fault-reset commands. Use the dashboard's explicit safety Resume flow to release the mode-owned gate; do not use a raw serial command to bypass it.

Manual serial transmission reports the host-side write only. It does not confirm that firmware accepted the command or that EEPROM persistence/motion completed; verify the Arduino telemetry before relying on a configuration change.

## Telemetry and odometry

The default status output is the legacy seven-field line consumed by the Python controller. The explicit `encoder telemetry on` command enables the optional `ODOM2` extension. It preserves the prior cumulative signed pulse estimate, raw segment counter, last servo command, counter epoch and ultrasonic validity/sample-age metadata, and appends hardcode route progress (sequence ID/state, total/completed/current/queued steps and active-step pulse target/progress). The legacy seventh field reports any pulse-motion ownership; the ODOM2 hardcode state distinguishes a queued hardcode route from an autonomous single-step pulse maneuver. The cumulative total is emitted as a signed 64-bit decimal value; raw segment count remains a resettable 16-bit counter.

The signed pulse estimate uses the commanded motor direction at synchronization boundaries. It is not quadrature direction sensing; wheel slip, coast, reversal, missed encoder edges and host disconnection remain sources of uncertainty. Likewise, the servo field is the last command sent to the servo, not physical angle feedback.

## Startup and safety

The firmware retains an active pulse step when encoder startup feedback is late. It increases PWM and retries that same step rather than moving to the next sequence entry. The separate serial-heartbeat and control-progress watchdogs, obstacle pause logic, physical TM1638 force-stop (when wired), and external power cutoff remain safety controls. A host-accepted pulse route keeps queue ownership until it finishes; obstacle handling pauses the route instead of replacing or clearing it.

A pulse command cannot make a mechanically jammed motor move or repair a defective encoder. High-PWM repeated retries can heat the motor and driver. Perform initial validation with the wheels raised, direct supervision and a reachable physical power cutoff.

## Python runtime and preflight

Useful commands:

```bash
# Normal physical City/Race runtime
python python/main.py --mode city
python python/main.py --mode race

# Vision/runtime checks without opening the Arduino serial connection
python python/main.py --mode city --without-arduino

# Enumerate the serial port and run other startup diagnostics
python python/main.py --mode race --preflight

# Print lines received from the Arduino
python python/main.py --mode race --read-arduino-output
```

Preflight enumerates the configured serial device without opening it because opening some Arduino boards resets the MCU. It does not read back or identify the flashed firmware. Confirm that the board has `arduino/main/main.ino` uploaded before a physical run.

## Hardware validation checklist

1. Confirm the board is an Arduino Mega 2560 and upload the single supported sketch.
2. Install the bundled Encoder and PulseQueue libraries and compile successfully.
3. Confirm serial device path and 115200 baud.
4. Verify servo center/limits and motor direction with the wheels raised.
5. Check every ultrasonic sensor's location and validity; no-echo must not be interpreted as clear space.
6. Verify encoder pulse counting and pulse completion at low speed.
7. Test STOP, obstacle pause/resume and host disconnect behavior before normal driving.

A successful compile or software test does not establish that the real robot has safe stopping distance or correctly wired sensors. Never substitute a software STOP or serial write for a physical emergency stop.
