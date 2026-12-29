# Arduino Firmware

## The only supported firmware

The physical City/Race modes use one Arduino Mega 2560 sketch:

```text
arduino/main/main.ino
```

Open the **`arduino/main` folder** in Arduino IDE. The sketch file and folder deliberately share the name `main`, as required by the Arduino sketch layout. The ultrasonic sampler is embedded in `main.ino`, so the sketch also compiles when copied alone into another sketch folder. Do not select or upload an older sketch from a previous checkout.

### Required libraries

Install the bundled custom libraries from the repository using **Sketch → Include Library → Add .ZIP Library**:

- `arduino/libraries/Encoder.zip`
- `arduino/libraries/PulseQueue.zip`

`Servo` and `EEPROM` are supplied by the Arduino AVR Mega core. The build workflow compiles this exact sketch for `arduino:avr:mega:cpu=atmega2560`.

### Python serial protocol

The firmware uses 115200 baud and line-based ASCII commands. On every serial connection, Python requires a correlated `STOPPED` acknowledgement followed by `CONTROL_LEASE_ENABLED` before exposing the transport as connected. The normal Python controller sends canonical PWM/servo commands, stop, heartbeat, control-progress renewals and configured pulse routes. Direct motor output uses `pwm <signed-value>` (−255..255); the firmware keeps `motor <signed-value>` as a legacy alias only.

The background `heartbeat` proves serial communication is alive; it does **not** authorize continued motion. City/Race renew `control progress` only after a fresh camera/perception/safety/control cycle. The MCU stops and latches motion if either the serial heartbeat or the 500 ms control-progress lease expires. The progress signal is deliberately not emitted by the heartbeat thread, so a blocked vision/control loop cannot mask its own stall.

The main sequence configuration commands are:

```text
set left <pulse groups>
set right <pulse groups>
save
lane auto
lane manual
lane stop
```

Each pulse group has exactly four tokens:

```text
f <PWM> <encoder-pulses> <servo-angle>
b <PWM> <encoder-pulses> <servo-angle>
```

Several groups can be sent in one line. The selected firmware uses an encoder-backed pulse queue and EEPROM-backed left/right route storage. Keep the route strings compatible with the four-token format.

The read-only `rpm` command returns `RPM <signed-rpm> PPR <count>`. The active sketch currently defines `ENCODER_PULSES_PER_REVOLUTION = 8` and uses it in the RPM calculation. Python exposes this query through `RobotController.read_rpm()` (also available as `get_rpm()`). The configured value is 8 pulses per wheel revolution; physical calibration still requires checking the encoder against one measured wheel revolution.

### Telemetry

The default status line preserves the seven-field format used by the Python City/Race controller:

```text
<lane> <motion> <right_cm> <left_cm> <side_cm> <loop_hz> <pulse_active>
```

Sending `encoder telemetry on` enables the optional `ODOM2` extension. It preserves the ODOM1 fields (cumulative signed pulse estimate, raw segment count, last servo command, odometry epoch, and ultrasonic sample validity/age) and adds a 64-bit decimal pulse total plus hardcode sequence progress: sequence ID/state, total steps, completed steps, current step, queued steps, active-step pulse target/progress, and pulse-motion ownership. State values are 0=idle/other pulse motion, 1=active hardcode route, 2=completed, and 3=aborted/faulted. The base `pulse_active` field reports any pulse-motion ownership; `doing_hardcode` is derived separately from the sequence state in Python. Direction is estimated from commanded motor direction, not quadrature sensing, and servo is the last command rather than physical feedback.

### Ultrasonic range and diagnostics

The non-blocking HC-SR04 sampler uses a 25 ms echo timeout, enough for the nominal 400 cm range (about 23.2 ms round trip). The three sensors remain trigger-staggered by 40 ms, so the full-range echo window ends before the next sensor trigger. Forward motion remains inhibited when the right-front sample is invalid, older than 240 ms, or at/below 10 cm; a missing echo is never treated as a clear path. A correlated motor ACK uses `FRONT_SENSOR_BLOCKED` for this temporary interlock so the Python runtime can retry at a bounded interval without masking real serial/actuator faults.

Send `sensor status` over the serial console to print trigger/echo pins, configured timeout, acquisition state, validity, distance, sample age, invalid-sample count, and sequence for the right, left, and side sensors. A rejected forward motor/pulse command also prints the right-front gate reason and sample details.

### Startup and recovery behavior

Pulse startup raises PWM in bounded steps. If encoder progress is not confirmed within the startup window, the same active pulse step is retained and retried at PWM 255 after a motor-off cooldown. A separate progress monitor also detects stalls after movement has started. The route queue does not advance past an incomplete step.

Emergency STOP, obstacle pauses, the serial-heartbeat watchdog and the independent control-progress watchdog remain authoritative. A pulse route accepted by the host owns the pulse queue until completion; obstacle arbitration may pause it, but must not silently replace it with an automatic lane-change route. If the board is mechanically jammed or the encoder does not work, software cannot guarantee physical movement; the sequence will remain pending rather than pretending the step completed. Repeated high-PWM attempts can heat the motor or driver, so first tests must use raised wheels, supervision, and a reachable physical power cutoff.

### Verification boundary

The Git repository identifies the intended source, but it cannot prove which binary is currently flashed on a physical board. Before motion testing, upload `arduino/main/main.ino` to the Mega 2560 and verify the serial output and sensor wiring. `--without-arduino` remains available for vision/runtime checks that must not open the serial connection.
