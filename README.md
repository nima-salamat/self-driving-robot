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

## 🖥️ Dashboard

![City and Race dashboard](docs/images/dashboard.png)

The **City and Race control panel** lets you edit camera regions of interest (ROIs), tune lane-detection parameters, adjust runtime settings, and monitor the live stream and diagnostics.

## ✨ Features

- Camera-based lane perception and steering.
- Optional traffic-sign and traffic-light detection.
- Arduino-based motor, steering, and sensor control.
- Live dashboard for camera streaming, settings, and diagnostics.
- Optional CARLA and AVIS Engine simulator integrations.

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

- [📖 Documentation index](docs/README.md)
- [🐍 Python runtime](python/README.md)
- [🔌 Arduino integration](docs/ARDUINO_INTEGRATION.md)
- [🖥️ Stream dashboard](docs/STREAM_DASHBOARD.md)
- [👁️ Perception pipeline](docs/PERCEPTION.md)
- [🧪 Simulator modes](docs/SIMULATORS.md)
- [⚡ Performance](docs/PERFORMANCE.md)
- [🛠️ Safety and troubleshooting](docs/SAFETY_AND_TROUBLESHOOTING.md)

## 📄 License

This project is released under the [MIT License](LICENSE).
