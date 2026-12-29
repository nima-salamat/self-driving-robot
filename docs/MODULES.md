# Module Reference

This is a navigation guide to the implementation. It groups files by responsibility; read the selected module and its callers before changing behavior.

## Runtime and mode dispatch

| Path | Responsibility |
|---|---|
| `python/main.py` | Parses arguments, selects the mode, loads configuration, validates options, configures logging/health/metrics, and starts the selected runtime. |
| `python/base_config.py` | Shared runtime/configuration state used by modules that consume the active mode profile. |
| `python/utils/parser.py` | CLI flags and argument-value validation. Run `python python/main.py --help` for the live interface. |
| `python/utils/config_mode.py` | Selects the active City or Race configuration module for shared code. |
| `python/utils/json_config.py` | Loads and validates JSON settings, including constrained values and pulse-sequence fields. |
| `python/utils/preflight.py` | Checks startup prerequisites such as dependencies, storage, model files, camera, serial-port enumeration, Stream network security and simulator endpoint. It does not open the Arduino port or inspect the firmware image. |
| `python/modes/registry.py` | Declarative mode metadata: configuration profile, vision profile, runtime kind, backend and editor capabilities. |
| `python/modes/city/` | City defaults and the City control/perception orchestration. |
| `python/modes/race/` | Race defaults and Race control/perception orchestration. |
| `python/modes/simulation/` | Adapter contract, CARLA/AVIS adapters, virtual actuator mapping and simulator runtime. |

## Middleware foundation

| Path | Responsibility |
|---|---|
| `python/middleware/core/` | Unified runtime context, Node lifecycle, validated parameters, injectable clocks and node registry. |
| `python/middleware/communication/` | Central QoS plus separate publisher, subscription, topic bus, service and action implementations. |
| `python/middleware/runtime/` | Cooperative executor, action scheduling and drift-aware periodic timers. |
| `python/middleware/state/` | Versioned world-state snapshots with optimistic concurrency. |
| `python/middleware/diagnostics/` | Bounded counters and latency samples. |
| `python/middleware/adapters/perception.py` | Physical City/Race camera-to-lane Topic pipeline and LanePerceptionNode. |
| `python/middleware/adapters/detectors.py` | Independent AprilTag, traffic-light, object and sign-worker Nodes/clients. |
| `python/middleware/adapters/arduino_telemetry.py` | Best-effort publisher over the existing ArduinoConnection telemetry buffer; it owns no serial I/O. |
| `python/middleware/adapters/runtime_state.py` | Read-only publisher of mode-owned odometry and controller/connection safety snapshots. |
| `python/middleware/messages/perception.py` | Typed lane geometry and control-relevant lane observations. |
| `python/middleware/messages/detectors.py` | Typed detector requests and AprilTag/light/object/sign observations. |
| `python/middleware/messages/` | Timestamped image, perception, hardware telemetry, odometry, safety and expiring motion contracts. |
| `python/middleware/{bus,node,qos,parameters,executor,clock}.py` | Backward-compatible import shims; new code should import from the grouped packages. |
| `docs/ROBOT_MIDDLEWARE.md` | Architecture, safety invariants, migration sequence and performance criteria.

## Camera and perception

| Path | Responsibility |
|---|---|
| `python/vision/camera.py` | Camera backend initialization, capture, calibration integration, frame resizing, frame-rate controls and cleanup. |
| `python/vision/vision_processing.py` | Shared/base lane-processing implementation used where selected by the runtime. |
| `python/vision/lane_tracking/` | Lane boundary state, candidate ranking, pairing, geometry, recovery and tracker orchestration; `lane_boundary_tracking.py` preserves the public import. |
| `python/modes/city/behaviors/crosswalk.py` | City crosswalk STOP, traffic-light gate and firmware-confirmed route state machine, mixed into the existing Robot API. |
| `python/modes/city/diagnostics.py` and `streaming.py` | Inhibited sensing diagnostics and debug rendering/Stream coordination. |
| `python/modes/race/behaviors/` | Race start-gate motion inhibition and adaptive obstacle behavior, mixed into the existing Robot API. |
| `python/modes/race/diagnostics.py` and `streaming.py` | Inhibited sensing diagnostics and debug rendering/Stream output. |
| `python/vision/city_vision_processing.py` | City lane and image-region processing. |
| `python/vision/race_vision_processing.py` | Race lane and image-region processing. |
| `python/vision/blsf_lane/` | Experimental classical BLSF-style lane detector, selectable in City mode. |
| `python/vision/ml_lane/` | Optional learned lane detector implementations. |
| `python/vision/apriltag.py` and related AprilTag modules | Marker detection used by navigation workflows when enabled. |
| `python/vision/traffic_light.py` | Traffic-light color/region detection for the optional City crosswalk gate. |
| `python/vision/shared_memory_capture.py` | Optional process-isolated camera producer and shared-memory latest-frame transport. |
| `python/vision/` | Additional image transforms, lane helpers and visualization helpers; check imports to identify the active path. |

## Control and hardware integration

| Path | Responsibility |
|---|---|
| `python/controller/controller.py` | Stable RobotController facade and ArduinoConnection owner. |
| `python/controller/actuation.py`, `safety.py`, `steering.py`, `protocol.py` | Existing command methods, inhibit/release rules, PID steering and status parsing mixed into RobotController without adding another transport owner. |
| `python/controller/pid_controller.py` | PID update/reset logic for steering correction. |
| `python/controller/odometry.py` and related controller helpers | Encoder-derived path estimates and motion/planning helpers when enabled. Confirm the exact helper selected by the mode before changing behavior. |
| `python/arduino/arduino_connection.py` | Thread-safe serial connection, background telemetry reading, heartbeat/reconnect lifecycle and command writes. |
| `arduino/main/main.ino` | The single supported Arduino Mega 2560 firmware sketch for physical City/Race modes. |
| `arduino/README.md` | Setup, library installation, serial command and telemetry contract for the selected firmware. |

## Asynchronous work, health and output

| Path | Responsibility |
|---|---|
| `python/traffic_sign_detector/` | Runtime traffic-sign detector and its result filtering, asynchronous worker and process-worker implementations. |
| `python/utils/health.py` | Runtime lifecycle and fault snapshots. |
| `python/utils/runtime_metrics.py` | Bounded-window timing samples and summary statistics. |
| `python/utils/processing_rate.py` | Requested processing-cycle rate limiting. This does not set the physical camera sensor rate. |
| `python/utils/fps.py` | FPS-oriented utility support. |
| `python/manager/output_manager.py` | Image output and asynchronous video-recording queue/writer lifecycle. |
| `python/visualization/` | Diagnostic overlays and frame display helpers. |

## Web workspace and calibration

| Path | Responsibility |
|---|---|
| `python/stream/__init__.py` | Flask Stream server, runtime state access, endpoints and shutdown lifecycle. |
| `python/stream/template.py` and `python/stream/templates/` | Browser workspace and dedicated editor UI templates. |
| `python/stream/capabilities.py` | Mode-aware capabilities and marker-mode metadata used by the UI/API. |
| `python/stream/auth_api.py` | Optional Stream authentication, login throttling, request checks and response security headers. |
| `python/stream/` feature-specific API modules | Separated routes for configuration, telemetry, simulator editing and other dashboard features; follow registration/imports in the current checkout. |
| `python/calibration/` | Camera-calibration image capture, solving and optional calibration web UI. |
| `python/assets/camera_calibrations/` | Runtime calibration artifacts; verify the configured path because asset layouts may differ between deployments. |

## Dataset, training and offline tools

| Path | Responsibility |
|---|---|
| `python/train_sign_detector/dataset_collector.py` | Collects new traffic-sign samples into the collected-data area. |
| `python/train_sign_detector/labels.py` | Authoritative numeric traffic-sign labels shared by collection, training and runtime. |
| `python/train_sign_detector/classification.py` and `main.py` | Model/training and classification workflow. |
| `python/train_sign_detector/dataset/` | Canonical training dataset; do not treat this as the collector's output directory. |
| `python/train_sign_detector/collected_dataset/` | Default destination for newly collected sign samples. |
| `python/dataset_connector/` | Standalone web workspace to capture, inspect and export image datasets without overwriting the training dataset. |
| `python/tools/lane_tuning_gui.py` | Offline GUI to tune lane thresholds, Hough settings, ROIs and BEV-related settings against saved PNGs. |
| `python/replay.py` and `python/tools/` | Offline replay, diagnosis and benchmarking tools; check each tool's help before use. |

## Tests and automation

| Path | Responsibility |
|---|---|
| `python/test/` | Hardware-free unit tests for core behavior, API contracts and simulator logic. |
| `.github/workflows/python-tests.yml` | Python compilation, hardware-free test suite and Stream UI smoke checks in CI. |
| `.github/workflows/arduino.yml` | Compile check for the single supported Arduino firmware sketch. |

## Change-impact guide

- **Changing CLI behavior:** update `python/utils/parser.py`, test argument validation, and update [Configuration](CONFIGURATION.md).
- **Changing lane output:** inspect the active mode processor and its consumers; update [Perception](PERCEPTION.md).
- **Changing a serial command:** verify both Python and the exact firmware generation; update [Arduino Integration](ARDUINO_INTEGRATION.md).
- **Changing a dashboard control:** inspect mode capabilities, API validation and template behavior; update [Stream Dashboard](STREAM_DASHBOARD.md).
- **Adding simulator support:** implement the adapter contract, register its factory and mode capabilities, add tests, and update [Simulator Modes](SIMULATORS.md).
