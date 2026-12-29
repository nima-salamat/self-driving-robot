# Self-Driving Robot

A Python- and Arduino-based autonomous robot project with computer vision, physical **City** and **Race** modes, and integrations with the **AVIS Engine** and **CARLA** simulators.

## Demo

[▶ Watch the project demo](https://github.com/user-attachments/assets/ad7efa66-dcdb-4234-98d1-214cd702bc16)

## Screenshots

<!-- Add the dashboard image as docs/images/dashboard.png, then uncomment:
![City and Race dashboard](docs/images/dashboard.png)
-->

The **City and Race control panel** lets you edit camera regions of interest (ROIs), tune lane-detection parameters, adjust other runtime settings, and monitor the live stream and diagnostics.

## Features

- Camera-based lane perception and steering.
- Optional traffic-sign and traffic-light behaviors.
- Arduino-based motor, steering, and sensor control.
- Live web dashboard for camera streaming, diagnostics, and settings.
- Optional CARLA and AVIS Engine simulator modes.

## Quick start

Install the Python dependencies:

```bash
python -m pip install -r requirements.txt
```

Connect the camera and Arduino, upload the firmware described in the [Arduino guide](arduino/README.md), then start City mode:

```bash
python python/main.py --mode city
```

Other common commands:

```bash
# Race mode
python python/main.py --mode race

# Start the web dashboard
python python/main.py --mode city --stream
```

Check the guides below for hardware setup, camera configuration, simulator requirements, and safe testing before running the robot.

## Documentation

- [Documentation index](docs/README.md) — all project guides.
- [Python runtime](python/README.md) — commands, runtime options, and development details.
- [Arduino integration](docs/ARDUINO_INTEGRATION.md) — firmware, wiring, and serial communication.
- [Stream dashboard](docs/STREAM_DASHBOARD.md) — dashboard features and controls.
- [Perception pipeline](docs/PERCEPTION.md) — camera, lane, and sign detection.
- [Simulator modes](docs/SIMULATORS.md) — CARLA and AVIS Engine setup.
- [Performance](docs/PERFORMANCE.md) — FPS, latency, and profiling.
- [Safety and troubleshooting](docs/SAFETY_AND_TROUBLESHOOTING.md) — preflight and hardware checks.

## License

See [LICENSE](LICENSE).
