# Safety and Troubleshooting

## Safety boundary

This is a prototype robotics stack. Unit tests, camera previews and simulator runs do not establish safe physical behavior. Real steering geometry, braking distance, sensor placement, firmware watchdog behavior, traction, battery state and control latency depend on the hardware and environment.

Use a physical emergency stop or power isolation method appropriate to the robot. The Stream dashboard's STOP action is a software run-level request, not a hardware emergency stop. A serial ACK, successful write or virtual simulator command is not proof that an actuator reached its target.

While a software STOP, STOP-sign hold or Race start gate is active, the Stream raw Arduino terminal rejects motion/resume commands and permits only `stop`, `status` and `heartbeat`. This is a software guard, not a substitute for physical motor-power isolation or a firmware-level emergency interlock.

## Before a physical run

1. Verify the uploaded Arduino sketch and its protocol compatibility with the selected Python command path.
2. Confirm servo center, direction and limits with the wheels raised; the configured center is not a sensor feedback value.
3. Check each ultrasonic/range sensor's orientation and validity. A no-echo/invalid reading must not be interpreted as clear space.
4. Check encoder pulses, sign/lane detector freshness and camera frame age.
5. Run Python preflight and hardware-free checks before enabling motion.
6. Test STOP, resume, power/reset, serial disconnect and reconnection in a controlled area.
7. Start at low speed and keep a person able to physically disable motor power.

Example startup diagnostics and vision-only run:

```bash
python python/main.py --mode race --preflight
python python/main.py --mode race --without-arduino --performance
```

## Common failures

### No camera or black/stale Stream image

- Confirm the selected backend: `picam`, `webcam` or `opencv`.
- For USB/OpenCV backends, check the camera index; `--camera-index` does not select a Picamera2 camera.
- Check camera initialization errors, measured camera FPS, frame sequence/age and JPEG/frame endpoint responses.
- Verify capture dimensions, channel order, resize path and calibration artifact location.
- Compare with the Stream disabled to isolate browser/network overhead from the processing loop.

### Arduino unavailable or reconnect loop

- Check board, cable, serial device path, baud rate and operating-system port permissions.
- A partially failed City/Race startup attempts to close resources it already created; inspect the first initialization error, not only later disconnect messages.
- Confirm that `arduino/main/main.ino` is the sketch uploaded to the Mega 2560. Preflight only enumerates the serial port and cannot inspect the flashed firmware image.
- Lane-sequence setup now requires command-ID-correlated acknowledgements for `lane manual`, both sequence updates, EEPROM save (Race), and `lane auto`. After updating Python, upload the matching `arduino/main/main.ino`; older sketches will not acknowledge this contract and City/Race startup will intentionally abort rather than run stale EEPROM routes.
- Enable `--read-arduino-output` or DEBUG logs to inspect telemetry/connection state.
- Use `--without-arduino` only for diagnostics; it does not validate physical actuation.
- Do not assume a reconnect or a successful serial write means the robot is safely stopped. Test reconnection behavior on the actual firmware with motion constrained.

### CARLA LiDAR unavailable or stale

- If LiDAR is enabled, CARLA now brakes until a fresh sensor packet arrives and continues braking when the last packet exceeds the freshness limit.
- Confirm the LiDAR actor spawned successfully and that the configured rotation frequency is supported by the simulator.
- A stale/empty range display is not proof that the road is clear; test sensor loss with the virtual vehicle and verify that the brake command remains active.

### Steering appears reversed or unstable

- Verify servo minimum/center/maximum, direction mapping and linkage with the wheels raised.
- Confirm the mode is loading the intended JSON profile.
- Inspect lane ROI/BEV geometry and debug overlays before changing PID gains.
- Change one variable at a time and validate City/Race separately.
- For odometry or adaptive obstacle avoidance, use measured pulse distance, wheelbase and road-wheel-angle calibration; generic estimates can be misleading.

### Lane detection is missing or noisy

- Inspect the original and resized frame, calibration state, ROI boundaries and camera mount.
- Compare the default detector on saved frames before switching to BLSF beta or ML lane detection.
- Confirm model files, runtime dependencies, preprocessing and output decoding.
- Avoid solving a performance problem by reducing confidence thresholds or bypassing freshness checks without a focused safety review.

### Sign inference is delayed or stale

- Inspect inference duration, result age and the async/process detector status.
- Compare one setting at a time: target processing rate, ONNX intra-op thread budget, resolution and optional synchronous stages.
- The multiprocessing path is experimental; ensure workers exit and restart cleanly.
- Do not equate the newest available inference result with a current frame unless its age is within the configured limit.

### Stream controls are unavailable or reject changes

- Confirm the Stream server was started with `--stream`.
- Check whether `--stream-read-only` disabled mutation endpoints.
- Check mode capabilities and backend-specific settings before assuming an editor field exists.
- Inspect validation errors and ensure a setting is being written to the active physical or simulator profile.

## Network security

The main Stream server binds to loopback by default. Any non-loopback bind requires both `STREAM_USERNAME` and `STREAM_PASSWORD`; plain HTTP still does not encrypt credentials in transit, so use an HTTPS reverse proxy. Unauthenticated Stream access also rejects non-loopback Host aliases and cross-origin state-changing browser requests.

The Dataset Connector and Calibration Stream have no built-in authentication or TLS. They refuse non-loopback binds by default. Explicit environment opt-ins (`DATASET_CONNECTOR_ALLOW_UNAUTHENTICATED_REMOTE=1` and `CALIBRATION_STREAM_ALLOW_UNAUTHENTICATED_REMOTE=1`) only acknowledge the risk; they do not secure the connection. Prefer an SSH tunnel; a reverse proxy must add authentication and pass the original scheme and host through a trusted WSGI proxy boundary before browser writes are enabled. Forwarded headers are not trusted by default. Never expose these services directly to the public internet.

Use `--stream-read-only` for monitoring that does not require mutations. Keep credentials, private images, raw datasets and calibration artifacts out of public commits unless they are intentionally meant to be shared.

## Firmware safety-latch recovery

The Stream Resume action can request recovery for the firmware's host-watchdog,
pulse-progress and front-range latches only after explicit operator confirmation.
It requires the software run level to be STOP, a fresh valid camera frame, a
fresh front-sonar sample showing clearance, and a fresh MCU STOP acknowledgement.
Python then sends the firmware's allow-listed reset command and waits for the
corresponding reset status before returning control to the normal City/Race
release handshake. A successful reset does not itself command motion.

A reset reply that is missing or rejected leaves the software stop and motion
inhibit active. A physical TM1638 force-stop, power fault or other hardware
interlock is not cleared by the dashboard; use the physical recovery procedure
and emergency power isolation appropriate to the robot. Do not treat dashboard
Resume as a hardware emergency-stop reset.

## Traffic-light gate

The City traffic-light crosswalk gate is disabled unless `--traffic-lights` is specified. With the gate enabled, it requires 8 GREEN observations among 10 distinct fresh frames and the latest result must also be GREEN. The wait-before-check option does not bypass this confirmation. Validate HSV thresholds, lighting, camera exposure and the full gating path using representative recordings and controlled tests before considering physical operation.
