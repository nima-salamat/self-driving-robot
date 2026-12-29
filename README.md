<div align="center">

# 🤖 Self-Driving Robot

**An autonomous robot powered by computer vision.**

Physical **City** and **Race** modes, Arduino control, and integrations with the **AVIS Engine** and **CARLA** simulators.

[![GitHub stars](https://img.shields.io/github/stars/nima-salamat/self-driving-robot?style=flat-square)](https://github.com/nima-salamat/self-driving-robot/stargazers)
[![License](https://img.shields.io/github/license/nima-salamat/self-driving-robot?style=flat-square)](LICENSE)
[![Python tests](https://github.com/nima-salamat/self-driving-robot/actions/workflows/python-tests.yml/badge.svg?branch=main)](https://github.com/nima-salamat/self-driving-robot/actions/workflows/python-tests.yml)
[![Arduino firmware](https://github.com/nima-salamat/self-driving-robot/actions/workflows/arduino.yml/badge.svg?branch=main)](https://github.com/nima-salamat/self-driving-robot/actions/workflows/arduino.yml)

</div>

## 🎬 Demo

https://github.com/user-attachments/assets/ad7efa66-dcdb-4234-98d1-214cd702bc16

## 🖥️ Web Dashboard

![City and Race dashboard](docs/images/dashboard.png)

The **City and Race web dashboard** is a browser-based control panel for live camera streaming, camera ROI editing, lane-detection tuning, runtime configuration, and live diagnostics.

## ✨ Features

| | Feature | Highlights |
|---|---|---|
| 🛣️ | **Lane detection** | Dedicated City and Race vision pipelines, configurable ROIs and BEV/IPM, experimental BLSF detection, and optional lightweight NCNN U-Net models. |
| 🚦 | **Traffic-sign recognition** | Choose between **SVM** and **YOLO/ONNX** detection, with configurable inference cadence, filtering, and asynchronous workers. |
| 🏷️ | **AprilTag detection** | Alternative marker-based mode with configurable detection regions and tag IDs mapped to driving actions. |
| 🚸 | **Road-feature detection** | Crosswalk processing and optional City traffic-light detection with red/green confirmation. |
| 🌐 | **Web dashboard** | Live video, mode-aware settings, camera ROI editor, runtime controls, Arduino telemetry, performance diagnostics, and command terminal. |
| ⚙️ | **Robot control** | Arduino-based motor and steering control, sensor integration, and runtime telemetry. |
| 🧪 | **Simulation** | Integrations with **CARLA** and **AVIS Engine** for testing perception and driving behavior in simulation. |

## 🚀 Quick start

Install the Python dependencies:

```bash
python -m pip install -r requirements.txt
```

Connect the camera and Arduino, upload the firmware following the [Arduino integration guide](arduino/README.md), then start the robot:

```bash
# City mode
python python/main.py --mode city

# Race mode
python python/main.py --mode race

# City mode with the live dashboard
python python/main.py --mode city --stream
```

For optional simulator dependencies and setup, see the [Simulator Modes guide](docs/SIMULATORS.md).

## 📚 Documentation

| | Guide | What you'll find |
|---|---|---|
| 📖 | [Documentation index](docs/README.md) | Architecture, project map, and all engineering guides. |
| 🐍 | [Python runtime](python/README.md) | Installation, runtime options, configuration, and camera setup. |
| 🔌 | [Arduino integration](docs/ARDUINO_INTEGRATION.md) | Firmware, serial protocol, commands, and telemetry. |
| 🖥️ | [Stream dashboard](docs/STREAM_DASHBOARD.md) | Web workspace, controls, APIs, authentication, and troubleshooting. |
| 👁️ | [Perception pipeline](docs/PERCEPTION.md) | Lane detection, traffic signs, AprilTags, crosswalks, and traffic lights. |
| 🧪 | [Simulator modes](docs/SIMULATORS.md) | CARLA and AVIS setup, profiles, and simulator-specific behavior. |
| ⚡ | [Performance](docs/PERFORMANCE.md) | FPS, latency, profiling, and performance tuning. |
| 🛠️ | [Safety and troubleshooting](docs/SAFETY_AND_TROUBLESHOOTING.md) | Preflight checks, safe testing, and fault diagnosis. |

## 📄 License

This project is released under the [MIT License](LICENSE).
