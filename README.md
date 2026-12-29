# Self-Driving Robot

A Python-and-Arduino autonomous robot project for camera-based navigation, lane detection, motion control, and optional traffic-sign/traffic-light behaviors.

[Watch the demo](https://github.com/user-attachments/assets/ad7efa66-dcdb-4234-98d1-214cd702bc16)

## How it works

- **Python runtime** (`python/main.py`) runs on the host computer/Raspberry Pi. It selects City or Race mode, processes camera frames, runs perception and steering logic, and sends motion commands over serial.
- **Arduino firmware** controls the motors, steering servo, encoder and ultrasonic sensors. The host and firmware communicate using line-based serial commands.
- **Tools** under `python/calibration/`, `python/train_sign_detector/`, `python/dataset_connector/` and `python/tools/` support camera calibration, sign-model data collection, and offline lane-detector tuning.

## Quick start

From the repository root, create an environment and install the project dependencies:

```bash
python -m venv .venv
# Linux / Raspberry Pi
source .venv/bin/activate
# Windows PowerShell instead:
# .venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
python python/main.py --help
```

Run a mode:

```bash
# City mode (the default)
python python/main.py --mode city

# Race mode
python python/main.py --mode race

# Run the processing loop at a lower target rate (default: 30 FPS)
python python/main.py --mode race --target-fps 20
```

Camera hardware, operating-system packages, and permissions vary by platform. Verify the selected camera and Arduino connection before testing motion.

## Modes and optional features

**City mode** supports lane following and configurable traffic-sign behavior. The traffic-light crosswalk gate is opt-in:

```bash
python python/main.py --mode city --traffic-lights
```

With this gate enabled, crossing requires 8 GREEN observations among the latest 10 distinct fresh frames, and the newest observation must also be GREEN. The optional `--traffic-light-wait-before-check` flag delays the first observation; it does not bypass confirmation.

**Race mode** provides a separate navigation/control path and configurable race phases. Sign-triggered start/finish behavior is controlled by its flags and configuration; see the Python runtime guide before enabling it.

Other useful options:

```bash
# Experimental classical lane detector in City mode
python python/main.py --mode city --city-lane-detector blsf-beta

# Web dashboard / video stream (opt-in; local-only by default)
python python/main.py --mode race --stream

# For LAN access, configure both credentials and bind explicitly:
# export STREAM_USERNAME=robot-operator
# export STREAM_PASSWORD='replace-with-a-long-unique-password'
# python python/main.py --mode race --stream --stream-host 0.0.0.0

# Show stream HTTP request logs while debugging
python python/main.py --mode race --stream --stream-request-logs

# Detailed application logs
python python/main.py --mode race --log-level DEBUG

# Startup diagnostics without entering the control loop
python python/main.py --mode race --preflight

# Vision/runtime testing without opening the Arduino serial connection
python python/main.py --mode city --without-arduino

# Experimental camera + sign-inference processes with latest-frame handoff
python python/main.py --mode race --without-arduino --performance --target-fps 40 --process-pool
```

### Simulator modes (CARLA and AVIS Engine)

The simulator modes use the same City/Race vision processors through separate adapter/runtime layers. They do not instantiate the physical camera, Arduino serial controller, or hardware encoder.

Install simulator extras on a system that runs the simulator client. The CARLA API wheel is optional; the AVIS Engine TCP client is bundled with this repository:

```bash
python -m pip install -r requirements.txt
python -m pip install -r requirements-simulators.txt
python python/main.py --mode carla --stream --stream-control
python python/main.py --mode avis --stream --stream-control
python python/main.py --mode avis-race --stream --stream-control
```

Use `--stream-control` to save simulator settings from the editor; without it the Stream interface is read-only. Start the CARLA server or AVIS Engine simulator separately. Defaults are `127.0.0.1:2000` for CARLA and `127.0.0.1:25001` for AVIS; override them with `--simulator-host` and `--simulator-port`. CARLA mode creates an RGB camera and, by default, ray-cast LiDAR. AVIS modes expose native left/front/right distance readings instead of pretending they are LiDAR. The editor also exposes a forward-range stop threshold that uses CARLA front-sector LiDAR or the AVIS front distance sensor; set it to `0` to disable that extra range stop.

The simulator dashboard has a dedicated editor and persists to `python/carla.sim.json`, `python/avis.sim.json`, and `python/avis-race.sim.json`; those files do not overwrite the physical `city.json` or `race.json`. Simulator steering/throttle/brake commands and virtual encoder pulses are simulation telemetry, not physical Arduino or encoder measurements. Start at a low target speed and verify steering direction in the simulator.

See [Simulator mode guide](docs/SIMULATORS.md) for adapter contracts, configuration isolation and feature boundaries.

The BLSF detector and supported ML lane models are documented in [`python/README.md`](python/README.md). BLSF is experimental; validate detector changes on representative footage and at low speed before physical use.

## Configuration

Runtime configuration is resolved in this order:

1. Mode defaults in `python/modes/city/config_city.py` or `python/modes/race/config_race.py`.
2. The selected mode's JSON file: `python/city.json` or `python/race.json`.
3. Explicit command-line overrides.

An explicit CLI value takes precedence. The dashboard stream is intentionally opt-in and requires `--stream`.

### Multiprocess latest-frame pipeline

`--process-pool` is the umbrella opt-in for the supported process-perception topology in City/Race: it selects both process-isolated camera capture and traffic-sign inference, and enables the auxiliary detector pool for enabled AprilTag/traffic-light/object detectors. No separate `--sign-execution process` flag is needed. The deprecated `--multiprocess` alias still selects camera+sign processes without the auxiliary pool; `--multiprocess-camera` is camera-only. The YOLO process defaults to one ONNX intra-op CPU thread (`--sign-intra-op-threads N` lets you tune that budget); this leaves more CPU time for camera capture and lane processing on small boards, but is not a guarantee of faster inference. The camera shares only its latest raw/resized frame with the main process; the sign worker keeps only one pending ROI frame and replaces it with newer submissions. This avoids growing backlogs, while the main process continues to own lane perception, STOP/phase decisions, steering and speed control. The `READ_SIGN_THRESHOLD` setting controls sign submissions in control-loop frames for both thread and process backends in City and Race. Process workers still keep one inference in flight and one replaceable pending request; under load, intermediate submissions can be replaced by a newer frame. Model confidence and sign safety checks are unchanged.

With `--performance`, the runtime reports stage percentiles for lane detection, confidence evaluation, sign submission/inference/input age, camera handoff and frame age, control, serial I/O, processing-rate wait, synchronous AprilTag inference and optional debug/object/traffic-light work. This is experimental: compare against a same-settings baseline and use `--without-arduino` before any physical test. A target FPS is a requested processing rate, not a guarantee.

See [Performance and frame freshness](docs/PERFORMANCE.md) for the process layout, measurement workflow and limitations.

### Processing FPS vs camera FPS

`--target-fps` limits the desired rate of complete vision-processing cycles; its default is **30**. It does **not** configure the camera's capture rate. Camera settings and the distinction between requested and measured camera FPS are covered in [`python/README.md`](python/README.md).

## Arduino firmware

For the EEPROM/set-based physical City/Race workflow, the selected Arduino sketch is:

```text
arduino/main/main.ino
```

Open the **`arduino/main` folder** in Arduino IDE. This is the only Arduino firmware sketch in the repository. It is the known-working EEPROM/set-based adaptive-PWM firmware used by physical City and Race modes. Install the two bundled libraries in `arduino/libraries/` (Encoder and PulseQueue) through Arduino IDE's **Sketch → Include Library → Add .ZIP Library**. Servo and EEPROM are provided by the AVR core.

The selected firmware and its Python serial protocol are documented in [`arduino/README.md`](arduino/README.md). The flashed board must run this exact sketch; the Python preflight checks the serial device but does not read back the firmware image.

## Tests

Run the hardware-free unit tests from the repository root:

```bash
PYTHONPATH=python python -m unittest discover -s python/test -p 'test_unit_*.py' -v
```

Tests do not replace hardware validation. Before a real run, check steering direction, sensor readings, stop behavior, and the selected firmware with the wheels raised or at very low speed.

## Documentation map

- [Complete documentation index](docs/README.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Module reference](docs/MODULES.md)
- [Perception pipeline](docs/PERCEPTION.md)
- [Configuration](docs/CONFIGURATION.md)
- [Arduino integration](docs/ARDUINO_INTEGRATION.md)
- [Stream dashboard](docs/STREAM_DASHBOARD.md)
- [Simulator modes](docs/SIMULATORS.md)
- [Performance and frame freshness](docs/PERFORMANCE.md)
- [Dataset collection and camera calibration](docs/DATASET_AND_CALIBRATION.md)
- [Testing and development](docs/TESTING.md)
- [Safety and troubleshooting](docs/SAFETY_AND_TROUBLESHOOTING.md)
- [Python runtime reference](python/README.md)
- [Arduino firmware reference](arduino/README.md)

## License

See [`LICENSE`](LICENSE) for the project license.
