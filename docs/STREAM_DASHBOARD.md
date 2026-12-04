# Stream Dashboard

## Start and access

Start the optional web workspace alongside a physical mode or simulator mode:

```bash
python python/main.py --mode city --stream
# Open the URL printed by the runtime, normally http://<robot-ip>:5000
```

The Stream server is opt-in. Its default bind address is `127.0.0.1`, so the dashboard is local-only by default. For LAN access, configure both `STREAM_USERNAME` and `STREAM_PASSWORD` in `python/.env` or the process environment, then explicitly pass `--stream-host 0.0.0.0`. A non-loopback bind without credentials is rejected. Use the printed address from another device, not `0.0.0.0` as a browser destination.

The Stream server does not own the camera or replace the mode's control loop. It displays the latest published frame and exposes selected runtime state and controls through its API.

## Main implementation areas

| Path | Responsibility |
|---|---|
| `python/stream/__init__.py` | Flask application, server lifecycle, frame/telemetry access and main route registration. |
| `python/stream/template.py` | Main workspace HTML template. |
| `python/stream/templates/` | Dedicated editor and feature templates, including simulator editor views. |
| `python/stream/capabilities.py` | Mode-aware UI/API capabilities. |
| `python/stream/auth_api.py` | Optional login/logout routes, authentication checks and response headers. |
| `python/stream/` API modules | Feature-specific configuration, simulator, camera and runtime endpoints. |

Check the active route-registration code before adding a new endpoint or assuming that a UI control is available in every mode.

## Workspace capabilities

The current workspace includes a CAD-style operational canvas and property editors, mode-specific configuration JSON import/export, presets and configuration history, undo/redo, runtime health/performance details, Arduino telemetry, sign-worker status, confidence and obstacle diagnostics, optional encoder mapping, frame snapshots/comparison, console filtering/export, log search, workspace profiles and a command palette.

The feature set is mode-aware. CARLA provides simulator-specific scene, vehicle, spawn and camera controls; AVIS exposes native distance-sensor configuration and controls supported by its adapter. Use read-only mode when inspecting a run without allowing dashboard configuration mutations.


## Command terminal

The workspace includes a built-in command terminal with its own **Terminal** button beside **Commands** in the main toolbar. Press `Ctrl+K` to open Quick Find; while Quick Find is open, `Ctrl+K` returns focus to its search field. When the Settings page is open, the same shortcut focuses Settings search. These search shortcuts no longer unexpectedly switch to the terminal. The active terminal input is the final shell prompt inside the scrollback, aligned directly after `robot@city:~# Stream Dashboard

## Start and access

Start the optional web workspace alongside a physical mode or simulator mode:

```bash
python python/main.py --mode city --stream
# Open the URL printed by the runtime, normally http://<robot-ip>:5000
```

The Stream server is opt-in. Its default bind address is `127.0.0.1`, so the dashboard is local-only by default. For LAN access, configure both `STREAM_USERNAME` and `STREAM_PASSWORD` in `python/.env` or the process environment, then explicitly pass `--stream-host 0.0.0.0`. A non-loopback bind without credentials is rejected. Use the printed address from another device, not `0.0.0.0` as a browser destination.

The Stream server does not own the camera or replace the mode's control loop. It displays the latest published frame and exposes selected runtime state and controls through its API.

## Main implementation areas

| Path | Responsibility |
|---|---|
| `python/stream/__init__.py` | Flask application, server lifecycle, frame/telemetry access and main route registration. |
| `python/stream/template.py` | Main workspace HTML template. |
| `python/stream/templates/` | Dedicated editor and feature templates, including simulator editor views. |
| `python/stream/capabilities.py` | Mode-aware UI/API capabilities. |
| `python/stream/auth_api.py` | Optional login/logout routes, authentication checks and response headers. |
| `python/stream/` API modules | Feature-specific configuration, simulator, camera and runtime endpoints. |

Check the active route-registration code before adding a new endpoint or assuming that a UI control is available in every mode.

## Workspace capabilities

The current workspace includes a CAD-style operational canvas and property editors, mode-specific configuration JSON import/export, presets and configuration history, undo/redo, runtime health/performance details, Arduino telemetry, sign-worker status, confidence and obstacle diagnostics, optional encoder mapping, frame snapshots/comparison, console filtering/export, log search, workspace profiles and a command palette.

The feature set is mode-aware. CARLA provides simulator-specific scene, vehicle, spawn and camera controls; AVIS exposes native distance-sensor configuration and controls supported by its adapter. Use read-only mode when inspecting a run without allowing dashboard configuration mutations.


## Command terminal

 or `robot@race:~# Stream Dashboard

## Start and access

Start the optional web workspace alongside a physical mode or simulator mode:

```bash
python python/main.py --mode city --stream
# Open the URL printed by the runtime, normally http://<robot-ip>:5000
```

The Stream server is opt-in. Its default bind address is `127.0.0.1`, so the dashboard is local-only by default. For LAN access, configure both `STREAM_USERNAME` and `STREAM_PASSWORD` in `python/.env` or the process environment, then explicitly pass `--stream-host 0.0.0.0`. A non-loopback bind without credentials is rejected. Use the printed address from another device, not `0.0.0.0` as a browser destination.

The Stream server does not own the camera or replace the mode's control loop. It displays the latest published frame and exposes selected runtime state and controls through its API.

## Main implementation areas

| Path | Responsibility |
|---|---|
| `python/stream/__init__.py` | Flask application, server lifecycle, frame/telemetry access and main route registration. |
| `python/stream/template.py` | Main workspace HTML template. |
| `python/stream/templates/` | Dedicated editor and feature templates, including simulator editor views. |
| `python/stream/capabilities.py` | Mode-aware UI/API capabilities. |
| `python/stream/auth_api.py` | Optional login/logout routes, authentication checks and response headers. |
| `python/stream/` API modules | Feature-specific configuration, simulator, camera and runtime endpoints. |

Check the active route-registration code before adding a new endpoint or assuming that a UI control is available in every mode.

## Workspace capabilities

The current workspace includes a CAD-style operational canvas and property editors, mode-specific configuration JSON import/export, presets and configuration history, undo/redo, runtime health/performance details, Arduino telemetry, sign-worker status, confidence and obstacle diagnostics, optional encoder mapping, frame snapshots/comparison, console filtering/export, log search, workspace profiles and a command palette.

The feature set is mode-aware. CARLA provides simulator-specific scene, vehicle, spawn and camera controls; AVIS exposes native distance-sensor configuration and controls supported by its adapter. Use read-only mode when inspecting a run without allowing dashboard configuration mutations.


## Command terminal

.

Press `Enter` to execute a command and keep a fresh prompt on the next line. Pressing `Enter` on an empty line creates another prompt, like an interactive PowerShell session. `Ctrl+C` cancels the current input line, prints `^C`, and returns to a fresh prompt; it does not send an interrupt to the robot or stop the Python process. The `clear` command and `Ctrl+L` clear the scrollback while keeping the terminal input focused.

Completion works entirely inside the command input: `Tab` and `Right Arrow` cycle through all candidates matching the current prefix, and `Shift+Tab` cycles backwards. For example, type `robot.` and press `Tab` repeatedly to cycle through `robot.status`, `robot.stop` and the other matching commands. Typing another character resets the candidate cycle. Click anywhere on the terminal card outside an interactive button or the input itself to focus the command line; the caret moves to the end of the current text. `Ctrl+Space` opens or refreshes a compact suggestion panel positioned beside the current text caret (flipping above or below as space requires), rather than at a fixed point in the terminal; it shows a loading state immediately, displays a useful empty/error message, and times out instead of waiting indefinitely for configuration suggestions. Press `Esc` to dismiss the suggestion panel while leaving the terminal open and the input focused. Use `Up`/`Down` and `Enter` to select a suggestion. The suggestion panel does not take keyboard focus away from the prompt.

The prompt, command tokens and output use distinct terminal colors for commands, arguments, flags, settings, values, errors and completion hints.

Examples:

```text
help
robot.status
robot.stop
robot.resume
arduino.status
arduino.auto on
arduino.auto off
arduino.send status
config.list PID
config.get USE_PID
config.set USE_PID false
panel Motion
camera.freeze
camera.live
```

The interpreter dispatches only registered dashboard commands and existing validated Stream APIs; it does not execute operating-system shell commands or evaluate input as code. `arduino.auto` controls `SEND_AUTOMATIC_ARDUINO_COMMANDS`, not the serial connection. Turning it off suppresses ordinary Python-generated commands without an extra confirmation dialog; the terminal prints a warning that this does not stop the robot. The explicit manual serial command path remains separate and can still send allowlisted non-motion maintenance commands while the robot is in software STOP (for example `status`, `set left`, `set right`, `save`, or `encoder telemetry on`). Motor, servo, pulse, firmware-resume and fault-reset commands remain blocked until the dashboard's explicit safety Resume flow releases the active gate.

No third-party JavaScript dependency is required for this feature, so it works without an internet connection once the dashboard's local assets are installed.

## Runtime controls versus browser controls

These operations are distinct:

- The workspace **STOP** action requests a software run-level stop through the active Python mode loop. It is not a hardware emergency stop.
- **Resume** is confirmation-gated in the UI.
- **Pause Dashboard Requests** pauses browser polling for frames, configuration, health, Arduino and extension status. It does not pause the control loop and does not change the robot's run level.
- **File → Exit · Stop Stream Server** shuts down the Stream HTTP server and serving thread. It does not stop the City/Race runtime loop or independently command the robot to stop.

Always use the appropriate robot/firmware stop path for a physical safety condition.

## Access control and network exposure

Unauthenticated access is supported only on loopback. A non-loopback bind requires both login credentials; this protects the HTTP endpoints as well as the workspace page. Because the built-in server uses plain HTTP, use a trusted LAN or place it behind an HTTPS reverse proxy, and do not expose a control-enabled dashboard directly to the public internet. See the [Python runtime guide](../python/README.md) for setup details.

If you need monitoring without mutation endpoints, start the runtime with:

```bash
python python/main.py --mode race --stream --stream-read-only
```

To inspect HTTP request/access logs while troubleshooting browser polling, add `--stream-request-logs`. Those access logs are disabled by default to reduce console I/O; this does not suppress application errors or warnings.

The camera-calibration web service is a separate service from the runtime Stream server. Its capture, clear, FPS-control and calibration endpoints can change camera state and do not have built-in authentication; keep it on a trusted network as described in the Python README.

## Troubleshooting

**Black or stale camera view:** confirm camera initialization and the runtime camera FPS/frame age; check the browser's frame endpoint and server logs; verify dimensions and JPEG encoding; and ensure the mode loop has started publishing frames.

**Controls or editor fields unavailable:** inspect `python/stream/capabilities.py` and the active mode's capability metadata. A visible control may be disabled for a backend that does not implement it.

**Configuration rejected:** check the server response, field range and mode-specific restrictions. Simulator settings should be written to the simulator profile, not to `city.json` or `race.json`.

**Excessive console output:** enable request logs only for a debugging session, and use the normal `--log-level` setting to control application severity.
