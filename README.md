<div align="center">

# 🤖 Self-Driving Robot

**An autonomous robotics platform powered by computer vision.**

Physical **City** and **Race** driving modes, Arduino-based control, a live dashboard, and simulator integrations.

<p>
  <a href="https://github.com/nima-salamat/self-driving-robot/stargazers"><img src="https://img.shields.io/github/stars/nima-salamat/self-driving-robot?style=flat-square&logo=github&label=Stars" alt="GitHub stars"></a>
  <a href="https://github.com/nima-salamat/self-driving-robot/network/members"><img src="https://img.shields.io/github/forks/nima-salamat/self-driving-robot?style=flat-square&logo=github&label=Forks" alt="GitHub forks"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/nima-salamat/self-driving-robot?style=flat-square" alt="MIT License"></a>
  <a href="https://github.com/nima-salamat/self-driving-robot/actions/workflows/python-tests.yml"><img src="https://github.com/nima-salamat/self-driving-robot/actions/workflows/python-tests.yml/badge.svg?branch=main" alt="Python tests"></a>
  <a href="https://github.com/nima-salamat/self-driving-robot/actions/workflows/arduino.yml"><img src="https://github.com/nima-salamat/self-driving-robot/actions/workflows/arduino.yml/badge.svg?branch=main" alt="Arduino firmware"></a>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/OpenCV-5C3EE8?style=flat-square&logo=opencv&logoColor=white" alt="OpenCV">
  <img src="https://img.shields.io/badge/Arduino-00979D?style=flat-square&logo=arduino&logoColor=white" alt="Arduino">
  <img src="https://img.shields.io/badge/CARLA-Simulator-2D3748?style=flat-square" alt="CARLA simulator">
  <img src="https://img.shields.io/badge/AVIS_Engine-Simulator-2D3748?style=flat-square" alt="AVIS Engine simulator">
</p>

<p>
  <a href="https://github.com/user-attachments/assets/ad7efa66-dcdb-4234-98d1-214cd702bc16">▶️ <strong>Watch the demo</strong></a>
  &nbsp; · &nbsp;
  <a href="docs/README.md">📚 <strong>Explore the documentation</strong></a>
</p>

</div>

---

## 🖥️ Dashboard

![City and Race dashboard](docs/images/dashboard.png)

The **City and Race control panel** brings camera regions of interest (ROIs), lane-detection tuning, runtime settings, live video, and diagnostics together in one place.

## ✨ Features

- 🛣️ **Lane perception and steering** — camera-based lane detection for autonomous driving.
- 🚦 **Traffic behaviors** — optional traffic-sign and traffic-light detection.
- 🛞 **Hardware control** — Arduino-based motor, steering, and sensor integration.
- 📡 **Live dashboard** — camera streaming, runtime controls, logs, and diagnostics.
- 🧪 **Simulator support** — integrations with the **CARLA** and **AVIS Engine** simulators.

## 🏁 Operating modes

| Mode | Description |
|---|---|
| **City** | Physical robot mode for city-style driving scenarios. |
| **Race** | Physical robot mode for track-oriented driving and lane following. |
| **Simulators** | Optional CARLA and AVIS Engine integrations for simulation and development. |

## 🚀 Quick start

### 1. Install Python dependencies

```bash
python -m pip install -r requirements.txt
```

### 2. Connect the hardware

Connect the camera and Arduino, then upload the firmware following the [Arduino integration guide](arduino/README.md).

### 3. Start the robot

```bash
# Physical City mode
python python/main.py --mode city

# Physical Race mode
python python/main.py --mode race

# Start City mode with the live dashboard
python python/main.py --mode city --stream
```

<details>
  <summary>🧪 Install optional simulator dependencies</summary>

  Simulator packages are kept separate from the base hardware installation:

  ```bash
  python -m pip install -r requirements-simulators.txt
  ```

  See the [Simulator Modes guide](docs/SIMULATORS.md) for platform requirements and setup.
</details>

> ⚠️ **Hardware safety:** Test motors, steering, and sensors carefully before running the robot on the ground. A successful software test or simulator run does not guarantee safe physical operation.

## 📚 Documentation

| Guide | What it covers |
|---|---|
| [📖 Documentation index](docs/README.md) | All project guides and architecture references. |
| [🐍 Python runtime](python/README.md) | Runtime commands, options, and development details. |
| [🔌 Arduino integration](docs/ARDUINO_INTEGRATION.md) | Firmware, wiring, and serial communication. |
| [🖥️ Stream dashboard](docs/STREAM_DASHBOARD.md) | Dashboard features, controls, APIs, and logs. |
| [👁️ Perception pipeline](docs/PERCEPTION.md) | Camera, lane, and sign detection. |
| [🧪 Simulator modes](docs/SIMULATORS.md) | CARLA and AVIS Engine setup. |
| [⚡ Performance](docs/PERFORMANCE.md) | FPS, latency, and profiling. |
| [🛠️ Safety and troubleshooting](docs/SAFETY_AND_TROUBLESHOOTING.md) | Preflight checks and fault isolation. |

## 📄 License

This project is released under the [MIT License](LICENSE).
