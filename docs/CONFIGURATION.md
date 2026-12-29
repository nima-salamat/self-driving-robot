# Configuration

## Configuration sources and precedence

The general resolution order is:

1. Defaults in the selected profile module: `python/modes/city/config_city.py` or `python/modes/race/config_race.py`.
2. The matching JSON file: `python/city.json` or `python/race.json`.
3. Explicit CLI overrides.

An explicitly supplied CLI value takes priority over the corresponding JSON value. For `--target-fps`, omitting the flag preserves `TARGET_PROCESSING_FPS` saved in the active mode JSON; the default of 30 FPS is used only when no saved value exists. Not every CLI flag behaves like a normal nullable override: several features are deliberate command-line opt-ins and remain disabled unless the documented flag is supplied.

Run `python python/main.py --help` on the current checkout for the authoritative list of flags and accepted values.

## Mode and profile mapping

| CLI mode | Base profile | Main JSON |
|---|---|---|
| `city` | City | `python/city.json` |
| `race` | Race | `python/race.json` |
| `carla` | City | `python/carla.sim.json` |
| `avis` | City | `python/avis.sim.json` |
| `avis-race` | Race | `python/avis-race.sim.json` |

The simulator profiles are intentionally separate from physical City/Race files. Editing simulator steering, throttle or sensor settings must not overwrite physical robot configuration.

## Important opt-in behavior

- **Stream dashboard:** `--stream` enables the dashboard; `--stream-read-only` and `--stream-control` also imply Stream. The server remains off when all these flags are omitted, even if a stale JSON value says otherwise. `--stream` without `--debug` automatically disables local synchronous DEBUG visualization and uses the background preview renderer; add `--debug` only when you explicitly need local diagnostic windows. City preview rendering is demand-driven: it starts only while a browser has requested a frame in the last 2.5 seconds, then stops after the page is closed/hidden. The default producer rate and browser refresh rate are 2 FPS; the City render queue holds at most one waiting frame and drops stale previews. This work runs in a background thread, not in the motor-control path. Use `--performance` to inspect `debug_stream` and `stream_encode` separately.
- **Process-perception topology:** `--process-pool` is the umbrella opt-in for physical City/Race. It selects Process camera capture and Process traffic-sign inference automatically, and enables the auxiliary ProcessPool for configured AprilTag, traffic-light and object detectors. You no longer need to add `--sign-execution process`. If no auxiliary detector is enabled, no auxiliary pool workers are started; camera/sign still run in their selected child processes. `--camera-execution` and `--sign-execution` can explicitly override their individual backends when you need a mixed topology. The deprecated `--multiprocess` still selects camera+sign Process backends without enabling the auxiliary detector pool; `--multiprocess-camera` remains camera-only.
- **Process ownership boundaries:** lane perception/tracking, the lane worker, PID/steering decisions, motor commands, STOP policy and Arduino serial ownership remain single-owner in the main runtime. They are intentionally not moved into the auxiliary process pool.
- **YOLO CPU budget:** The threaded City/Race sign detector uses `YOLO_INTRA_OP_THREADS` (default `1`, valid range `1..16`) to bound ONNX Runtime CPU parallelism. The process-isolated sign worker defaults to one ONNX intra-op thread; adjust it with `--sign-intra-op-threads N` only after benchmarking the Raspberry Pi.
- **City lane-loss STOP and automatic resume:** disabled by default through `CITY_LANE_SAFETY_STOP_ENABLED = False`. When disabled, missing/untrusted lane geometry does not itself issue a Python/firmware STOP or trigger automatic Resume; lane perception diagnostics continue, and City holds the last acknowledged steering angle while keeping the configured speed. This does not disable camera-invalid/obscured handling, middleware faults, actuator ACK checks, Arduino watchdogs, firmware interlocks, emergency stop, STOP-sign holds or crosswalk behavior. Driving without usable lane geometry is inherently uncertain; validate only in a controlled, low-speed test area.
- **Opt in to strict City lane safety:** use `--city-lane-safety-stop`. This enables lane-loss SAFE_STOP, reduced-speed single-boundary operation and automatic reacquisition after four consecutive fresh full-pair frames or eight consecutive fresh single-boundary frames. A missing/invalid frame resets the confirmation count. After confirmation, one-boundary driving uses `LANE_SINGLE_SPEED_FACTOR`; the initial PWM is bounded by `LANE_STARTUP_MIN_SPEED` (default 80). Use `--no-city-lane-safety-stop` to explicitly keep this policy disabled.
- **Bounded lane dropout inside strict mode:** `--city-continue-on-lane-loss` permits at most one second of temporary dropout after a previously valid boundary, using the last acknowledged steering angle and `LANE_LOSS_SPEED_FACTOR` (default 0.25). This flag only has an effect together with `--city-lane-safety-stop`. `--strict-lane-loss-stop` disables the bounded continuation while leaving strict lane STOP enabled.
- **Firmware direct-start fault:** `direct_motor_start` means the MCU did not observe encoder movement during its direct-motor startup window. It now blocks automatic perception resume. Inspect motor wiring, wheel obstruction, encoder wiring and physical movement before using the dashboard's operator-confirmed safety Resume flow. That explicit recovery clears the firmware latch while the Python gate remains closed; normal mode-controlled release still follows afterward. Do not ignore or repeatedly clear this fault without finding its cause.
- **City relaxed perception bench test:** `--city-relaxed-perception-test` is a separate, explicit opt-in for controlled, low-speed bench testing. It permits City to continue even before the first lane is acquired, and after a recoverable lane-request timeout or invalid perception provenance, using the last acknowledged steering angle (or the configured servo center before the first acknowledgement). The fallback is capped by `CITY_TEST_FALLBACK_SPEED` (default 40 PWM); even when lane geometry is available, the test profile caps City speed at `CITY_TEST_SPEED_LIMIT` (default 80 PWM). These values are code defaults in `python/modes/city/config_city.py`, not Stream status fields. The option does **not** bypass an invalid/stale camera frame, a critical middleware graph fault, camera obscuration handling, disconnected/unready Arduino, actuator ACK failure, firmware watchdog, latched E-stop or firmware sensor interlock. It is for wheels-off-ground or a similarly controlled test area, not public roads or normal-speed operation. Omit the flag for normal City safety behavior.
- **City traffic-light gate:** `--traffic-lights` is required; the gate is City-only. The optional `--traffic-light-wait-before-check` flag delays the first observation but does not reduce the GREEN-confirmation requirement.
- **Stream HTTP access logs:** `--stream-request-logs` opts into per-request log output; access logging is quiet by default.
- **Experimental lane detectors:** BLSF is selected with `--city-lane-detector blsf-beta`; ML lane detection is selected with `--ml-lane-model` and a supported model name.

## Camera FPS versus processing FPS

These settings describe different parts of the pipeline:

- `CAMERA_FPS` is a requested camera capture rate. The actual rate depends on the camera backend and the selected sensor mode.
- `--target-fps N` sets the desired rate of complete processing/control cycles. If neither the CLI nor mode JSON supplies a value, the default is 30 FPS. A value changed in Stream is persisted and reused on the next run unless an explicit `--target-fps` overrides it.
- The Stream JPEG/display rate is separate from both and affects dashboard presentation/network use, not the camera sensor's delivery rate.

Use measured values from the performance output to reason about the effective rate. A requested target is not a guarantee.

## Configuration domains

Common groups of settings include:

- **Camera and calibration:** backend, device index, capture dimensions, resized processing dimensions, camera frame rate, calibration toggle and calibration file.
- **Lane geometry:** ROI edges, ROI shape, BEV/IPM source points, lane threshold and Hough parameters.
- **Steering:** servo min/max/center, PID gains, derivative filtering and controller timing limits.
- **Signs and traffic lights:** model/detector selection, confidence or area filters, result freshness and traffic-light HSV/contour/temporal confirmation settings.
- **Motion and sensors:** speed settings, serial timeouts, telemetry buffer sizing, obstacle thresholds and pulse-sequence strings.
- **Stream:** host/port, mutation/read-only behavior, logging, recording, dashboard presentation and optional encoder map.
- **Simulation:** host/port/timeout, vehicle/map/spawn parameters, native sensor settings, target speed, throttle limit and lost-lane policy.

Use the JSON validator in `python/utils/json_config.py` and CLI validation in `python/main.py` as the constraints when changing a field. Pulse-sequence fields are command strings with a strict group format; do not put shell-like syntax or arbitrary text into them.

## Recommended workflow for a configuration change

1. Identify the active mode and the profile file it loads.
2. Check the setting's default, accepted range and any coupled settings in code.
3. Make the smallest change possible and use `--preflight` when relevant.
4. Start without physical actuation (for example, `--without-arduino`) if the change can be evaluated without the robot moving.
5. Inspect logs, perception output and performance metrics before physical tests.
6. If the Stream editor persists the setting, check which profile it writes to and export a copy before a larger edit.

Avoid copying physical tuning values into simulator profiles or treating a simulator value as a measured property of the real robot. Keep credentials and other secrets out of JSON files and commits.
