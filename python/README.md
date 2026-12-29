# Python Runtime

This directory contains the runtime, configuration system, Arduino transport, vision pipeline, and operational tools for the self-driving robot.

See the [project documentation index](../docs/README.md) for architecture, module responsibilities, configuration, simulator, Stream, performance, testing, and safety guides.

## Quick start

From the repository root:

~~~bash
python python/main.py --mode race
~~~

Or from the \`python/\` directory:

~~~bash
cd python
python main.py --mode race
~~~

The default mode is \`city\`.

### Upload firmware automatically before a physical run

With Arduino CLI installed, add `--upload-arduino` to a physical City/Race startup to compile, flash and verify the repository's Mega2560 firmware before Python opens the serial connection:

```bash
python main.py --mode city --upload-arduino --stream
```

This flag is opt-in; regular runs do not reflash the board. See [Arduino Integration](../docs/ARDUINO_INTEGRATION.md#automatic-upload-at-python-startup) for setup and failure behavior.

## Middleware foundation

The `middleware/` package provides typed in-process topics, bounded freshness-aware queues,
a cooperative executor with periodic timers, node lifecycle and cleanup,
injectable clocks, atomic parameters, cancellable actions, typed services,
a versioned world-state store, graph snapshots and bounded diagnostics.
It is not ROS 2, does not implement DDS, and is not connected to motor actuation.

Read [Robot Middleware Architecture](../docs/ROBOT_MIDDLEWARE.md) before
integrating camera, perception, behavior, controller, or simulator components.
The migration is incremental: current City/Race behavior, Picamera2 setup,
shared-memory capture, Arduino serial transport, and simulator adapters remain
unchanged.

## Command-line help

The exact command-line interface is generated from the checked-out code. Run:

```bash
python python/main.py --help
```

The current mode registry includes physical modes `city` and `race`, plus simulator modes `carla`, `avis`, and `avis-race`. Each mode selects a configuration profile and a runtime path; simulator capabilities are not identical to physical hardware capabilities.

CLI options are grouped around:

- mode selection, logging, FPS display and performance diagnostics;
- camera backend/index and the desired processing-cycle rate;
- optional Stream hosting and read-only/control behavior;
- Arduino serial enablement and telemetry output;
- experimental multiprocessing camera/sign inference and optional lane models;
- simulator endpoint, vehicle, sensor and control settings;
- optional diagnostics and mode-specific safety/behavior features.

Do not copy an old help transcript as the authoritative interface: flags and accepted values evolve with the mode registry. The [Configuration guide](../docs/CONFIGURATION.md) explains configuration precedence and opt-in behavior, while [Simulator Modes](../docs/SIMULATORS.md) describes the simulator-specific switches.

## Runtime execution topology

Camera capture and traffic-sign inference have independent execution backends. Both process backends are experimental and remain disabled by default. In physical City/Race, `--process-pool` automatically selects both Process backends and enables the auxiliary detector pool; no separate sign-execution flag is required:

```bash
# Full process-perception topology: camera + sign + auxiliary detector pool:
python main.py --mode city --process-pool

# Camera only:
python main.py --mode race --without-arduino --camera-execution process

# Sign inference only:
python main.py --mode race --without-arduino --sign-execution process --sign-intra-op-threads 1

# Camera + sign without the auxiliary detector pool (legacy alias):
python main.py --mode race --without-arduino --multiprocess
```

`--multiprocess-camera` is a camera-only shortcut. The deprecated `--multiprocess` flag enables camera and sign Process backends without the auxiliary detector pool. `--process-pool` is the recommended umbrella flag: camera and sign inference automatically use Process, while eligible AprilTag/traffic-light/object detectors are assigned to the auxiliary pool. Explicit `--camera-execution` and `--sign-execution` selectors can still override one backend for a mixed topology.

An optional, versioned `runtime-execution.json` in the `python/` directory stores these worker selections separately from `city.json` and `race.json`. Start from `runtime-execution.example.json` if you want a persistent profile. CLI selections override the file for that run. Old mode JSON cannot silently turn on experimental process workers.

The process camera uses a shared-memory latest-frame slot; the sign process replaces stale waiting requests rather than accumulating a backlog. Lane perception remains a serial worker, the middleware executor remains a single-dispatch-owner, and the mode's main thread retains PID/steering/STOP decisions and Arduino serial ownership. These controls are not configurable through the runtime profile.

The sign process defaults to one ONNX intra-op thread to leave more CPU time for the camera and lane detector on small boards; use `--sign-intra-op-threads 2` or higher only after measuring the target device. The `READ_SIGN_THRESHOLD` setting controls sign submissions in control-loop frames for both thread and process backends. Process workers still keep one inference in flight and one replaceable pending request; this bounds ONNX load without introducing a separate wall-clock cadence. Measure complete-loop FPS, stage p95, frame age, CPU use and temperature. Do not actuate the robot during initial performance comparisons; use `--without-arduino`.

See [Performance and frame freshness](../docs/PERFORMANCE.md) for the process layout, measurement workflow and current limitations.

## Stream preview performance

City Stream previews default to 2 FPS and are demand-driven. Using
`--stream` without `--debug` disables the inherited local DEBUG renderer and
uses a low-priority background thread instead. A bounded one-frame queue drops
old previews, and the renderer pauses after 2.5 seconds without a browser frame
request. This keeps closing or hiding the dashboard from consuming ongoing CPU
in the City control runtime. With `--performance`, compare
`debug_stream` (overlay rendering) and `stream_encode` (JPEG encoding) before
raising `STREAM_PREVIEW_FPS` above its default.

## Stream request logging

The stream's HTTP access lines are disabled by default to avoid console-I/O
overhead when the dashboard polls frames and telemetry. Enable them only while
debugging browser/network requests:

~~~bash
# Stream runs without per-request access-log spam (default)
python main.py --mode race --stream

# Explicitly show stream HTTP request/access lines
python main.py --mode race --stream --stream-request-logs
~~~

This flag gates access-log lines for the robot dashboard server only. It does
not suppress Flask application errors or Werkzeug warnings/errors. The global
`--log-level` still controls which severities are displayed.

## Stream dashboard workspace

Start the workspace with:

~~~bash
python main.py --mode city --stream
# Open the URL printed by the runtime, normally http://<robot-ip>:5000
# Scan the private-LAN QR code printed below the URL to open it on a phone.
~~~

The CAD-style workspace includes:
- Fixed operational ROI / BEV point editing, layer visibility/color/opacity, zoom/pan, grid, snap, and crosshair. On phones, the tool dock becomes a horizontally scrollable touch toolbar; View Lock sits beside Select/Pan/Zoom, while zoom percentage and the selected-object label stay in the footer below the camera frame.
- Note/marker annotations and a live-preview pixel ruler. Operational ROI regions (RL/LL/CW/ST/OBJ) are edited directly through Properties; custom preview-only ROI drawing is intentionally not offered because it does not affect perception or steering.
- Full mode-specific configuration JSON import/export, preset save/apply/compare, configuration history, and undo/redo.
- Runtime-health charts/details, Arduino telemetry, sign-worker status, confidence/obstacle diagnostics, City traffic-light or Race lifecycle status, and an embedded encoder map when `--encoder-map` is enabled.
- Picamera2-supported exposure/gain/auto-control settings, live processing-cycle FPS limiting, session-only frame snapshots/comparison, console filters/export, runtime log search, workspace profiles, and a command palette (`Ctrl+K`).
- Runtime Stream JPEG quality (30–100) for smaller or clearer dashboard images; it is separate from browser display FPS, camera sensor FPS, and robot perception/processing.
- Terminal QR codes for detected private LAN addresses. Each QR encodes the actual dashboard URL, including the server's selected port; loopback and public IP addresses are intentionally not encoded. QR output uses Unicode blocks on UTF-8 terminals and ASCII blocks on legacy Windows terminals.
- `File → Exit · Stop Stream Server…` opens a custom confirmation dialog and then shuts down only the Stream HTTP server and its serving thread; it does not stop the City/Race runtime loop or robot motion.
- The robot software STOP and Resume controls stay in the workspace toolbar, independently of the settings dock. STOP requests `RUN_LVL=STOP` through the active Python mode loop; it is not a hardware emergency stop. Resume remains confirmation-gated.
- `Pause Dashboard Requests` pauses browser-side frame, configuration, health, Arduino and extension status polling. It never changes `RUN_LVL` or pauses the City/Race control loop. Runtime status charts share the core health response instead of polling `/api/health` independently.

After confirmation, the active process sets `STREAM=False` so dashboard-only frame generation stops too. The current browser page disconnects; restarting the dashboard requires launching the program again with `--stream`. This runtime action is disabled when launched with `--stream-read-only`.

The JPEG quality control is available under `Settings → Stream Display Performance` and requires dashboard controls to be enabled. It changes only the JPEG encoding used by the two Stream frame endpoints; the default is 85 and values are kept for the current running process only. It does not resize the camera frame or alter vision inputs.

The dashboard control endpoints respect `STREAM_ALLOW_CONTROL` and the CLI's
`--stream-read-only` option. Either `--stream-read-only` or
`--stream-control` is also sufficient to start the dashboard; you do not have
to pass `--stream` separately:

~~~bash
# Start the dashboard with mutation endpoints disabled
python main.py --mode city --stream-read-only

# Start the dashboard with runtime controls enabled
python main.py --mode city --stream-control
~~~

For compatibility, `--stream --stream-read-only` is also valid. The two
control-mode flags are mutually exclusive.

**Network and safety:** the dashboard binds to `127.0.0.1` by default and is
available only from the same machine. Binding to a non-loopback address (including
`0.0.0.0`) requires both `STREAM_USERNAME` and `STREAM_PASSWORD`, unless the
operator explicitly opts into unauthenticated access with `--stream-insecure`.
For normal trusted-LAN access, configure unique credentials and pass
`--stream-host 0.0.0.0`. The insecure alternative is shown below and must be used
only on a trusted, isolated LAN. The built-in server uses HTTP, so login credentials
and session cookies are not encrypted in transit without an HTTPS reverse proxy.
**Force Stop** sets the robot's
`RUN_LVL=STOP` through the active Python mode loop. `Ctrl+Shift+Space` toggles
motion: when the robot is moving it requests STOP; when already stopped it
requests MOVE after explicit confirmation that the track is clear. Neither is a
hardware emergency stop or a substitute for a physical power cutoff. This is
separate from **Pause Sign Requests** in the dashboard: that control blocks new frames
from being submitted to the asynchronous sign-inference worker and clears its
queued frame, reducing perception compute without changing `RUN_LVL`. An
inference already in progress may finish, and sign-based detection is unavailable
while requests are paused. Features that need startup construction or compatible
firmware are displayed as restart-required rather
than being enabled through an unsafe generic toggle. Runtime camera tuning is
available only when the active Picamera2 camera reports support for each control.

### Optional Stream login

The dashboard can optionally require a username and password. The Stream server reads
`python/.env` automatically when it starts; process environment variables take precedence.
No extra Python package is required.

~~~bash
cd python
cp .env.example .env
# Edit .env and replace both placeholder values with unique credentials.
chmod 600 .env
python main.py --mode race --stream --stream-host 0.0.0.0
~~~

The example explicitly enables authenticated LAN access. For a deliberate
no-login setup on a trusted, isolated LAN, remove both credential values from
`.env` (or leave both unset) and explicitly acknowledge the risk:

~~~bash
python main.py --mode race --stream --stream-host 0.0.0.0 --stream-insecure
~~~

Add `--stream-read-only` instead of enabling dashboard controls when you only need
telemetry. Read-only mode disables dashboard write endpoints, but it does not hide
telemetry from other devices on the network.

Set both variables in `python/.env` (or in the process environment):

~~~dotenv
STREAM_USERNAME=your-dashboard-username
STREAM_PASSWORD=use-a-long-unique-password
~~~

With both variables absent or empty, no-login access is allowed only when Stream
is bound to a loopback address (the default), unless `--stream-insecure` is
explicitly supplied. That flag disables login for every client that can reach the
non-loopback Stream address; do not use it on public Wi-Fi, guest networks, or a
network exposed to the internet. If dashboard controls are enabled, reachable
clients can also use those controls. HTTP does not encrypt telemetry or requests.
When valid credentials are configured, authentication remains enabled even if
`--stream-insecure` is present. If only one credential is set, startup fails and
asks you to configure both or remove both; the insecure flag does not override a
partial login configuration. Credentials are not committed: `.env` files are
ignored by Git, while `.env.example` is only a template. The login is rate-limited,
uses a server-side-verified signed session cookie, expires after 12 hours of inactivity,
and rejects cross-origin state-changing requests. Restarting the Stream process
invalidates existing sessions.

**Transport warning:** the built-in server uses HTTP, not HTTPS. Login credentials and
session cookies are therefore not encrypted on the network. Use it only on a trusted
network, or put it behind an HTTPS reverse proxy; for local-only access, bind to
`127.0.0.1`. An optional `STREAM_COOKIE_SECURE=1` environment setting marks the
session cookie Secure when HTTPS is available.

## Central logging and retention

All Python application modules use the root logger and the shared `utils.logging_setup` sink. The main process writes to the console and `output/robot.log`; spawned camera and sign-inference workers send records through a multiprocessing queue to that same main-process collector. A single process owns the rotating file, preventing concurrent worker processes from racing each other during writes or rotation. Records include the process name/PID and logger name so the source remains identifiable.

`robot.log` is append-only between rotations. The current file is capped at 5 MiB and up to 10 rotated files are retained (about 55 MiB total); older rotations are removed only after this configured retention limit is reached. Stream exposes a recent in-memory tail (up to 1,000 records) for live filtering and diagnostics, but that tail is not a substitute for the durable file.

The standalone camera-calibration tools and manual controller now use the same central logger instead of independent `basicConfig` handlers.

## Log verbosity

Logging defaults to `INFO`, so `DEBUG` records are hidden from both the terminal
and `output/robot.log`. Choose a level per run with `--log-level`:

~~~bash
# Normal operation: INFO and above
python main.py --mode race

# Troubleshoot lane detection with DEBUG records enabled
python main.py --mode race --log-level DEBUG

# Only warnings and errors
python main.py --mode race --log-level WARNING
~~~

The `--debug` flag is separate: it controls diagnostic image overlays and does
not set the logging threshold. Picamera2's high-frequency internal logs remain
limited to `WARNING` to avoid flooding the real-time control loop.

## Configuration precedence

Configuration is loaded in this order:

~~~text
1. Mode defaults from config_city.py or config_race.py
2. python/city.json or python/race.json
3. Explicit command-line flags
~~~

A value supplied by an explicit CLI flag always has priority over the value loaded from JSON.

For most optional flags, an omitted value does not overwrite the JSON value. **The stream is intentionally different:** it is opt-in and remains disabled unless `--stream` is supplied. This CLI rule overrides a stale `"STREAM": true` value in either mode JSON file.

For example, even if `race.json` contains:

~~~json
{
  "STREAM": true,
  "CAMERA_MODE": "picam",
  "USBCAM_ADDR": 0
}
~~~

this command keeps the dashboard stream disabled:

~~~bash
python main.py --mode race
~~~

Pass `--stream` to enable it:

~~~bash
python main.py --mode race --stream
~~~

Other optional settings, such as camera mode, continue to use the normal configuration precedence:

~~~bash
python main.py --mode race --camera-mode webcam
~~~

## Experimental multiprocessing camera capture

The optional --multiprocess-camera flag starts one child process that owns the camera,
performs the existing capture/calibration/resize path, and publishes the latest raw
and resized frame pair through multiprocessing.shared_memory. City/Race perception,
steering and stop decisions, Arduino communications, and the main control loop remain
in the existing process. The shared slot is protected by a short lock; stale frames
are skipped instead of building an unbounded queue. Small camera-setting commands use
a multiprocessing queue, but frame bytes never do. Picamera2 runtime controls are
forwarded to the camera-owning child process.

The feature is off by default. It is an experiment for reducing camera-I/O stalls,
not a guarantee that total perception FPS will increase. Compare the same mode,
resolution, target FPS, lane model, and debug/stream settings with and without it.
Start with Arduino communication disabled so no motor commands are sent:

```bash
python python/main.py --mode race --without-arduino --performance --target-fps 40
python python/main.py --mode race --without-arduino --performance --target-fps 40 --multiprocess-camera
```

Repeat each run for the same duration and compare measured camera FPS, complete-loop
FPS, and camera/perception p95 latency. Hardware-free tests cannot validate a physical
camera backend; test on the target Raspberry Pi before considering a merge.

## Camera configuration

Camera settings are available in both JSON configuration and CLI overrides.

### JSON

The active mode loads its JSON from:

~~~text
python/city.json
python/race.json
~~~

Relevant settings:

~~~json
{
  "CAMERA_MODE": "picam",
  "USBCAM_ADDR": 0,
  "CAM_WIDTH": 640,
  "CAM_HEIGHT": 480,
  "resize_width": 380,
  "resize_height": 230
}
~~~

Supported camera modes:

- \`picam\`: Raspberry Pi Camera through Picamera2.
- \`webcam\`: OpenCV \`VideoCapture\`.
- \`opencv\`: Alias for the OpenCV backend.

### CLI

Select the camera backend at runtime:

~~~bash
python main.py --mode race --camera-mode webcam
~~~

Select a specific USB camera index:

~~~bash
python main.py --mode race --camera-mode webcam --camera-index 1
~~~

The CLI camera options override the corresponding JSON values. On Windows,
the physical runtime defaults to CAMERA_MODE="webcam" even when the saved
mode JSON contains picam; an explicit --camera-mode option overrides that
platform default. Raspberry Pi/Linux defaults remain unchanged.

When \`CAMERA_MODE=picam\`, \`--camera-index\` has no effect.

## Common run examples

### City

~~~bash
python main.py --mode city
~~~

### City with BLSF beta lane detection

~~~bash
python main.py --mode city --city-lane-detector blsf-beta
~~~

### Camera calibration web stream

Start the raw camera calibration interface instead of the legacy local camera window:

~~~bash
python -m calibration.stream --host 0.0.0.0 --port 5050 --camera-mode picam --fps 30
~~~

Open the Raspberry Pi address in a browser. The page exposes live chessboard detection, raw-frame capture, calibration execution, measured FPS, and a configurable requested camera FPS. The web calibration UI includes board-size inputs, detector selection, quality-threshold controls, automatic capture, a captured-image gallery, and a live preview through the generated calibration model.

Run the offline calibration step directly when images are already captured:

~~~bash
python -m calibration.calibrate --image-dir assets/images --square-size 1.0
~~~

The `--square-size` value is the physical side length of one chessboard square in any consistent unit. Intrinsic calibration does not depend on that unit, but storing it keeps the calibration metadata physically meaningful.

### Race

~~~bash
python main.py --mode race
~~~

### Race with a USB webcam

~~~bash
python main.py --mode race --camera-mode webcam --camera-index 0
~~~

### Hardware-free run

~~~bash
python main.py --mode race --without-arduino
~~~

### Startup diagnostics

~~~bash
python main.py --mode race --preflight
~~~

Preflight enumerates the configured serial port without opening it because
opening some Arduino boards resets the MCU. It does not read back the firmware
binary or identify the sketch flashed on the board; before physical operation,
upload the single supported sketch at `arduino/main/main.ino`. When Stream is
enabled, preflight also checks that non-loopback binding has both login
credentials configured.

### Performance diagnostics

~~~bash
python main.py --mode race --performance
~~~

### Print Arduino telemetry

~~~bash
python main.py --mode race --read-arduino-output
~~~

## Encoder map and odometry calibration

The separate `/encoder-map` page uses cumulative encoder telemetry from Arduino and the **final servo command** applied by the controller. When `USE_PID=True`, this is the command produced after the PID correction—not the unprocessed angle proposed by vision. The page reports a calibrated road-wheel-angle estimate and uses it to integrate a 2D path; Arduino does not provide physical servo-angle feedback, so this remains an estimate.

Calibration may be configured independently for each active mode in `modes/city/config_city.py` / `city.json` and `modes/race/config_race.py` / `race.json`:

- `ENCODER_PULSE_DISTANCE_CM`: measured travel per encoder pulse.
- `ENCODER_WHEELBASE_CM`: measured wheelbase.
- `ENCODER_ROAD_ANGLE_MIN_DEG` and `ENCODER_ROAD_ANGLE_MAX_DEG`: measured road-wheel angles at that mode's minimum and maximum servo commands.

The pulse-distance value is required. Wheelbase and both road-angle values are needed for 2D path estimation; without them, the map can still show pulse/distance telemetry but does not fabricate X/Y coordinates. Race intentionally leaves pulse distance, wheelbase and road-angle calibration blank: Adaptive obstacle avoidance cannot start until these are measured and saved. The City profile retains its existing pulse-distance and wheelbase starting values for compatibility, but they must be checked against the physical robot and must not be assumed to be measurements. Explicit `--encoder-*` CLI values override the active mode's JSON/config values.

Enable the map and Stream server with:

~~~bash
python main.py --mode race --stream --encoder-map
~~~

The selected mode's Arduino telemetry must support the explicit `encoder telemetry on` command. In this repository, `arduino/main/main.ino` emits the `ODOM2` extension when requested.

## Classical BLSF lane detection — City beta

The repository includes an experimental classical lane detector following the BLSF-style pipeline: existing City BEV/IPM, weighted grayscale, median-local thresholding, LSD line segments, binary line-segment filtering, column projection, sliding windows, and quadratic RANSAC fitting.

City keeps the current vision detector by default. The beta detector is opt-in:

~~~bash
python main.py --mode city --city-lane-detector blsf-beta
~~~

`--city-lane-detector default` keeps the existing City detector. `blsf-beta` selects the experimental detector. The option is restricted to City mode and does not change Race mode or the existing ML lane detector.

The BLSF implementation reuses the existing `USE_BEV` and `BEV_SRC_*` configuration values from `modes/city/config_city.py`. BLSF-specific tuning values are grouped under the `BLSF_*` names in that same file.

**Beta note:** this implementation is for controlled evaluation and comparison first; it should not be treated as the production City detector until it has been validated on the robot's recorded runs.

## ML lane detection

ML lane detection is opt-in:

~~~bash
python main.py --mode race --ml-lane-model unet_depthwise_nano
~~~

Supported models:

~~~text
unet_depthwise_nano
unet_depthwise_small
~~~

## Tests

Run the hardware-free unit suite from the repository root:

~~~bash
# Hardware-free application and unit suites
PYTHONPATH=python python -m unittest discover -s python/test -p 'test_unit_*.py' -v

# Middleware component, adapter, QoS and supervision regression suites
PYTHONPATH=python python -m unittest discover -s python/test -p 'test_middleware_*.py' -v
~~~

The GitHub Actions Arduino build compiles the single supported firmware sketch at `arduino/main/main.ino` for the Mega 2560.

## Project structure

~~~text
python/
├── main.py
├── base_config.py
├── city.json
├── race.json
├── arduino/
│   └── arduino_connection.py
├── controller/
├── modes/
├── vision/
├── utils/
└── test/
~~~

## Design notes

The current serial transport is asynchronous. Telemetry is drained by a background reader, and the controller does not wait for a response after every command.


## Traffic-sign dataset collection

The traffic-sign collector now lives under `python/train_sign_detector/`. The canonical training dataset and newly collected data are deliberately separate:

```text
python/train_sign_detector/
├── dataset/              # existing canonical training dataset
├── collected_dataset/    # newly captured samples
├── dataset_collector.py
├── classification.py
├── labels.py
└── main.py
```

The authoritative class mapping is numeric and shared by the collector, trainer, and runtime detector:

```text
0 ERROR
1 STOP
2 TURN RIGHT
3 TURN LEFT
4 STRAIGHT
5 PARK
```

Collect samples without depending on the shell working directory:

```bash
python python/train_sign_detector/dataset_collector.py --mode race
```

By default new data is saved under `python/train_sign_detector/collected_dataset/`. To train directly from a collected set, pass it explicitly:

```bash
python python/train_sign_detector/main.py --train --dataset python/train_sign_detector/collected_dataset --file_name video.mp4
```

The existing `dataset/` is not overwritten by the collector. The old root `python/dataset_collector.py` wrapper has been removed; use `python/train_sign_detector/dataset_collector.py` directly.

### Dataset Connector Web UI

The repository also includes a standalone web workspace for collecting camera images without modifying the canonical training dataset:

~~~bash
cd python
python -m dataset_connector --host 127.0.0.1 --port 5051 --camera-mode picam --fps 30
~~~

The connector has no built-in authentication or TLS and is loopback-only by default. To explicitly allow unauthenticated exposure on a trusted, isolated LAN, set `DATASET_CONNECTOR_ALLOW_UNAUTHENTICATED_REMOTE=1` before using a non-loopback bind. Prefer an SSH tunnel, which avoids direct network exposure. A reverse proxy must add authentication and pass the original scheme and host through a trusted WSGI proxy boundary before browser writes are enabled; forwarded headers are not trusted by default. The opt-in adds no authentication or encryption.

The connector:

- keeps captured source images under `python/assets/dataset_connector/`;
- provides a live camera view and responsive image gallery;
- captures, previews, deletes, clears, and downloads the captured images as `dataset.zip`;
- optionally accepts a validated `camera_calibration.npz` file for Raw/Calibrated preview;
- never overwrites captured source images when applying calibration;
- keeps connector storage separate from `train_sign_detector/dataset` and `train_sign_detector/collected_dataset`.

The default connector storage is runtime data and is ignored by Git.

### Camera FPS semantics

The runtime distinguishes requested camera FPS from measured camera delivery FPS. The control/vision loop FPS remains a separate runtime metric, and the HTTP stream consumes the newest published frame instead of acting as the camera producer. For Picamera2, requested frame rate is expressed through `FrameDurationLimits` for the configured camera mode. Requests above the mode's maximum are clamped to the supported maximum and logged as a warning; requests below the minimum are rejected. The reported requested rate reflects the rate actually applied, not an unsupported target.

### Calibration network exposure

`python -m calibration.stream --host 127.0.0.1` keeps the calibration service local. It has no built-in authentication or TLS and refuses non-loopback binds unless `CALIBRATION_STREAM_ALLOW_UNAUTHENTICATED_REMOTE=1` is set explicitly. That opt-in only acknowledges unauthenticated exposure; prefer an authenticated HTTPS reverse proxy or SSH tunnel.



## Optional City traffic-light crosswalk gate

Disabled by default and City-only. JSON cannot enable it; explicit `--traffic-lights` is required.

```bash
python main.py --mode city
python main.py --mode city --traffic-lights
python main.py --mode city --traffic-lights --traffic-light-wait-before-check
```

The delayed option waits `CROSSWALK_SLEEP` before the first observation; it does not bypass confirmation. Crossing requires 8 GREEN observations among the latest 10 distinct fresh frames, with the newest also GREEN. RED, UNKNOWN, invalid frames, and detector errors must hold indefinitely. The wait flag requires `--traffic-lights`.

Image thresholds are separate from temporal confirmation. Configure `TL_RED_HSV_RANGES`, `TL_GREEN_HSV_RANGES`, `TL_MIN_SATURATION`, `TL_MIN_VALUE`, `TL_MIN_CONTOUR_AREA`, and `TL_MIN_ACTIVE_BRIGHTNESS` in `modes/city/config_city.py`. The normalized ROI uses `TL_TOP_ROI`, `TL_BOTTOM_ROI`, `TL_LEFT_ROI`, `TL_RIGHT_ROI`, satisfying `0 <= top < bottom <= 1` and `0 <= left < right <= 1`. Temporal defaults are `TL_CONFIRMATION_WINDOW=10` and `TL_CONFIRMATION_GREEN_REQUIRED=8`. Thresholds are not camera-calibrated; validate with the real camera before physical operation.

## Offline PNG lane tuning GUI

Use the Tkinter tool to inspect saved camera PNGs and tune the actual Race or City Hough lane detector without starting a camera or connecting to an Arduino.

From the repository's `python/` directory:

```bash
python tools/lane_tuning_gui.py
```

Open a directory containing PNG images from **Open PNG folder**, choose `race` or `city`, select an image, tune the lane threshold, Hough vote threshold, minimum segment length, maximum segment gap, blur kernel, preprocessing method, morphology, BEV transform, lane ROI shape, each left/right ROI boundary, and trapezoid top-width factors, then press **Apply detection**.

Available views are the original frame, all raw Hough candidates, the best candidate selected for each lane ROI, and left/right edge maps. **Save displayed PNG** exports the current view. **Save preset to mode JSON** merges the detector settings into `race.json` or `city.json` after confirmation and creates a sibling `.bak` backup first.

The image is resized to the mode's configured runtime dimensions by default. Turn that option off to run the detector on the original image dimensions. Tuning is offline and does not start camera or Arduino hardware. Validate saved settings on representative recordings and at low speed before using them on the robot.
