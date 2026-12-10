# Robot Middleware Architecture

## Status and scope

This is the first migration boundary for a lightweight, ROS 2-inspired Python
middleware. It is **not ROS 2**, does not implement DDS, and does not promise
hard real-time behavior.

The initial implementation is an in-process foundation only. Existing City,
Race, CARLA, AVIS, camera, controller, and Arduino runtime paths remain the
owners of their current behavior until each is migrated and validated.

## Current architecture constraints

- `python/main.py` owns CLI parsing, mode selection, configuration loading,
  preflight, health/metrics setup, and runtime startup.
- Physical City and Race modes each construct their own `Camera` and
  `RobotController`; legacy config attributes expose those instances. Preserve
  these compatibility contracts during the first migration.
- `RobotController` currently combines PID setup, serial transport ownership,
  motion inhibition, firmware safety-latch recovery, and motion history.
  Extraction must preserve the host/firmware safety handshake.
- `python/arduino/arduino_connection.py` owns serial reconnect, telemetry,
  heartbeat, and command writes. It must remain the only serial writer.
- Simulator adapters normalize sensor input and actuator output through
  `SensorFrame` and `VehicleCommand`. Keep this HAL boundary separate from
  physical Arduino transport.
- Picamera2 requests the configured capture size (Camera defaults to 640x480),
  RGB888, and `queue=False`. Resize dimensions are independent and default
  to capture dimensions in Camera. Configured camera FPS is a request, not a
  guaranteed sensor rate.
- Optional multiprocess camera capture is off by default and uses a shared
  memory latest-frame slot. Do not assume it is a ring buffer or serialize
  image arrays through Python queues.

## Target logical architecture

```text
Application / Mode Launcher
        |
Mode Behavior (City policy | Race policy | Simulator policy)
        |
Topics / Services / Actions / Parameters / Lifecycle
        |
Perception | World State | Planning | Control
        |
HAL: Camera | Arduino | CARLA / AVIS
```

These are logical responsibilities, not a requirement for one process or
thread per node. Start with one process and a deterministic executor. Add
worker processes only when profiling demonstrates a benefit.

## Communication primitives

| Primitive | Intended use |
|---|---|
| Topic | Continuous sensor, perception, state, telemetry and command streams |
| Service | Bounded request/response such as status or calibration selection |
| Action | Long-running maneuvers with progress, cancellation and terminal result |
| Parameter | Namespaced, validated, versioned configuration |
| Lifecycle | Explicit configure/activate/deactivate/shutdown transitions |

The current foundation implements in-process topics, bounded QoS queues,
cooperative callback scheduling and timers, node lifecycle and cleanup,
atomic parameter updates, typed message contracts, request/response services,
cooperative cancellable actions, a versioned world-state store, injectable
clocks, node graph snapshots, and bounded diagnostics. Remote discovery, cross-process
transport, and hardware actuation integration remain deferred.

### Topic naming

- `/sensors/camera/image_raw`
- `/sensors/camera/image_resized`
- `/perception/lane`
- `/perception/signs`
- `/perception/traffic_light`
- `/perception/crosswalk`
- `/state/odometry`
- `/state/robot`
- `/control/command`
- `/hardware/telemetry`
- `/safety/status`

Messages carry monotonic timestamps, sequence numbers, source identity, and
validity. Actuator commands additionally carry an expiry deadline. Image
payloads remain references in-process. Cross-process images need an explicit
shared-memory ownership and sequence protocol.

## QoS and scheduling rules

- Sensor streams use bounded latest-value queues; old frames are discarded
  rather than accumulating into a latency backlog.
- Perception queues stay shallow and stale results are dropped.
- State queues are bounded. Service calls validate request/response types.
  Synchronous service handlers cannot be forcibly interrupted; deadline
  overruns are reported after the handler returns.
- Actions are cooperative generators advanced by the runtime. They support
  feedback, cancellation, deadlines, bounded active goals, and bounded history.
  A handler must yield regularly; a blocking handler still blocks its executor.
- Callback failures are isolated per subscription, counted, and can trip a
  configurable consecutive-failure breaker. This is fault containment, not
  process-level isolation.
- A node shutdown unregisters its subscriptions and clears queued messages.
  Topic type contracts remain registered so surviving publishers retain their
  type invariant.
- Periodic timers use monotonic deadlines and coalesce missed periods into one
  callback with an explicit missed-period count; they never generate a burst
  of stale catch-up callbacks.
- The executor dispatches callbacks only when asked. Callbacks must be short;
  expensive inference belongs in a measured worker.
- The control loop owns its cadence and rejects stale/expired commands.
  A callback must not perform PID updates or bypass the controller.
- Python/Linux scheduling is not hard real-time. Firmware watchdogs and an
  independent emergency-stop path remain the safety mechanisms.

## Safety invariants

1. Middleware is not an authority to actuate motors by itself.
2. Existing controller/Arduino transport remains the only physical command
   path until a dedicated validator and hardware adapter are reviewed.
3. Invalid, stale, out-of-range, or out-of-order commands must be rejected at
   the future control boundary.
4. Arduino firmware watchdog and motion-release handshake remain mandatory.
5. Simulation commands must never reach physical serial transport.
6. A node startup failure must leave physical runtime in a safe state.

## Migration sequence

1. **Foundation (this branch):** in-process bus, bounded QoS, cooperative
   executor/actions, lifecycle cleanup, atomic parameters, state store,
   injectable clock, graph/metrics, service/action contracts and regression tests.
2. Camera adapter: wrap existing Camera without changing Picamera2 setup,
   calibration, capture dimensions, resizing, or multiprocessing behavior.
3. Perception adapters: publish current lane/sign/light/crosswalk outputs
   without rewriting detector algorithms.
4. Behavior adapters: preserve separate City and Race state machines and
   their ordering, stop-hold, deadlock, and maneuver semantics.
5. Control/HAL split: separate PID, command validation, Arduino transport and
   safety coordination behind explicit contracts.
6. Simulator integration: adapt existing simulator contracts without sharing
   physical serial code.
7. Only after profiling: add shared-memory multi-slot ownership, remote
   transport/discovery, persistent event recording/replay, and optional bridges.

## Performance acceptance criteria

Measure on the actual Raspberry Pi and camera configuration before claiming
an optimization:

- measured camera FPS and capture-to-perception age;
- p50/p95 perception and end-to-end command latency;
- control-loop period and jitter;
- dropped/stale frames and queue depth;
- CPU, memory, and image-copy counts;
- recovery after camera/serial disconnect;
- command expiry and firmware watchdog behavior;
- City/Race behavior equivalence for crosswalk, stop sign, deadlock, and
  maneuver sequences.

Do not claim this middleware is faster than ROS 2 or the current runtime
without repeatable measurements under the same workload.
