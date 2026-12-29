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
| Lifecycle | Configure/activate/deactivate/cleanup/shutdown transitions with bounded transition events |

The topic layer now supports ROS 2-style offered/requested reliability and durability compatibility checks. Publisher and subscriber QoS are independently configured; incompatible endpoints fail at creation rather than silently forming a dead topic. Transient-local publishers retain a bounded per-publisher history and replay it to late-joining transient-local subscriptions on activation. This is deliberately a local approximation: there is no DDS transport, persistence across publisher destruction, or network reliability protocol.

The camera boundary now includes `CameraFramePublisher` and `CameraNode`.
CameraFramePublisher wraps frames into `ImageFrame` messages on node-private
raw/resized topics. CameraNode runs capture on a dedicated I/O thread, publishes
through lifecycle-owned endpoints, rejects invalid/duplicate source frames,
and stops capture before releasing owned resources. It can wrap an existing
Camera instance (not owned by default) or a factory-created camera (owned by
default). It does not duplicate Picamera2 setup or change calibration,
dimensions, FPS or controls. The physical City/Race capture loops now publish
through CameraFramePublisher; independent lane, AprilTag, traffic-light,
object-detection and sign-worker adapters exchange typed requests/results
through their own topics. The mode still consumes each synchronous response
inside the original control cycle.
Default copy mode avoids unsafe reuse of mutable capture buffers.
Optional zero-copy mode requires an explicit buffer-return callback and uses
reference-counted leases across queue, transient-local history and callback
delivery. A consumer that retains pixels beyond its callback must call
`ImageFrame.retain()` and release the returned handle.

The current foundation implements a unified MiddlewareContext that owns the
in-process bus, service/action registries, parameters, state, diagnostics,
node registry, schema registry, transform buffer, metadata journal, runtime
supervisor and executor. Nodes support namespaces/remappings, lifecycle-owned
endpoints, configure/activate/deactivate/cleanup/shutdown transitions, bounded
transition history and failure rollback. The executor advances action
generators, topic callbacks and timers; it also checks publisher liveliness and
supervisor heartbeats. The runtime provides bounded QoS queues, offered/requested
reliability/durability/deadline/liveliness matching, publisher/subscriber
lifespan expiry, reliable fan-out backpressure, transient-local history,
sequence-aware freshness checks, atomic
parameter updates, descriptors/read-only constraints and bounded change events,
typed message contracts, a bounded versioned world-state store, injectable
clocks, node graph snapshots and bounded diagnostics. The schema registry is explicit and versioned; TopicBus checks declared
publisher/subscriber schema identity and producer-version compatibility during
endpoint registration. Both endpoints must declare a schema when either does. The transform buffer is a local timestamped 3-D frame graph, not a
tf2-compatible transport. The event journal stores bounded scalar metadata,
not image blobs or a complete replayable bag. Node parameter helpers namespace
keys by fully qualified node name and permit writes only before activation or
while inactive; live changes to safety-sensitive parameters remain disabled by
default. Remote discovery, cross-process transport and hardware actuation
integration remain deferred. See
[ROS 2 Source Review and Design Decisions](ROS2_RESEARCH_AND_DESIGN_DECISIONS.md)
for the source mapping and rationale.

### Topic naming

- `/sensors/camera/image_raw`
- `/sensors/camera/image_resized`
- `/perception/city/lane` and `/perception/race/lane`
- `/perception/sign/requests` and `/perception/sign/observations`
- `/perception/apriltag/requests` and `/perception/apriltag/observations`
- `/perception/traffic_light/requests` and `/perception/traffic_light/observations`
- `/perception/object/requests` and `/perception/object/observations`
- `/state/odometry`
- `/state/robot`
- `/control/command`
- `/hardware/telemetry`
- `/safety/status`

Messages carry monotonic timestamps, sequence numbers, source identity,
source epoch, and validity. Timestamps must use the same monotonic clock domain
as the receiving bus. Sequence-aware QoS requires a non-empty source identity
and epoch, then rejects duplicates and out-of-order samples per
(source, frame, epoch). Sequence tracking is bounded by the QoS profile and
replaces the previous epoch for a source/frame when a producer restarts; a
producer restart must issue a new source epoch before its sequence counter resets. Actuator commands
additionally carry an exclusive expiry deadline.

Copy-mode image payloads are owned, read-only arrays. Optional zero-copy
frames carry an in-process reference-counted `FrameLease`: each matching
subscriber queue and transient-local history takes its own reference; normal
callback dispatch releases the delivery reference automatically; a callback
that needs longer ownership calls `ImageFrame.retain()` and releases the
returned handle. On final release, `CameraFramePublisher` invokes the caller's
`on_buffer_released` callback with the original input buffer object. Until
that callback, the producer must not mutate or recycle the buffer. This callback
runs synchronously on final release and must be fast, non-blocking, and must
not call back into middleware APIs. Cross-process shared-memory still needs
its own inter-process ownership and sequence protocol.

## QoS and scheduling rules

- Sensor streams use bounded latest-value queues; old frames are discarded
  rather than accumulating into a latency backlog. `SENSOR_LATEST` and
  `PERCEPTION_LATEST` request best-effort delivery; publisher/subscriber
  reliability and durability are checked using offered/requested compatibility.
- Volatile endpoints do not retain samples. Transient-local publishers retain
  up to their configured depth and replay retained samples only to transient-local
  subscriptions when those subscriptions activate. History is process-local and
  disappears when the publisher is destroyed.
- Perception queues stay shallow and stale results are dropped.
- Publisher and subscriber lifespan contracts expire samples before delivery
  or transient-local replay when their expiry has elapsed. This is local
  process behavior; it is not a distributed DDS lifespan guarantee.
- Optional deadline contracts count missed expected message intervals. The
  counter is evaluated on executor/take activity and late arrivals; it is not a
  DDS status-event implementation.
- Manual-by-topic liveliness leases are checked during executor spins. A
  publisher can explicitly assert liveliness; normal publication also renews
  it. Automatic liveliness is renewed while the executor is making progress.
  These checks are local and cannot supervise a process after the executor has
  stopped.
- Publisher and subscriber lifespan limits expire queued samples and prevent
  stale transient-local history from being replayed to late joiners.
- State queues are bounded. Service calls validate request/response types.
  Synchronous service handlers cannot be forcibly interrupted; deadline
  overruns are reported after the handler returns.
- Actions require generator-function handlers and are advanced fairly by the
  runtime. They support feedback, cancellation, deadlines, bounded active
  goals, and bounded history. Cancellation and deadlines are checked between
  generator steps; Python cannot preempt a handler that blocks before yielding.
- Callback failures are isolated per subscription, counted, and can trip a
  configurable consecutive-failure breaker. When tripped, the subscription is
  disabled and its pending queue is discarded and counted. This is fault
  containment, not process-level isolation.
- The executor rotates from the task after the last dispatched callback. A
  continuously busy early subscription must not starve later subscriptions.
  The executor is cooperatively single-threaded; callbacks must not block. Physical City and Race select the `low-latency` profile by default: TopicBus readiness notifications wake this same dispatcher immediately, rather than waiting for its polling interval. This does not make callbacks concurrent or move mode/control decisions into the executor; `--middleware-profile balanced` remains available for polling-mode comparisons.
- Node shutdown unregisters its publishers, subscriptions, services and action
  servers and clears queued messages. Topic type contracts remain registered
  while any publisher or subscriber remains; after the final topic endpoint
  closes, the topic contract is released. Publishing through a closed publisher
  always fails as a lifecycle error.
- Node-owned Service and Action endpoints are active only while their owner
  Node is active. Deactivation prevents new service calls/goals; active action
  goals receive cancellation requests and are finalized by the executor.
- Periodic timers use monotonic deadlines and coalesce missed periods into one
  callback with an explicit missed-period count; they never generate a burst
  of stale catch-up callbacks. Node-owned timers are disabled until activation,
  paused on deactivation, re-phased on reactivation and removed during cleanup.
- The executor dispatches callbacks only when asked. Callbacks must be short;
  expensive inference belongs in a measured worker.
- The executor, ActionRegistry scheduling/registration, and Node lifecycle are
  single-owner-thread APIs. Keep configure/activate/deactivate/shutdown and
  action submission on the runtime thread. ActionHandle cancellation is
  cross-thread safe; topic publication, service lookup, parameter/state stores,
  metrics, node registry snapshots and the manual clock are synchronized.
  In-flight synchronous service handlers are not preempted by deactivation.
- The control loop owns its cadence and rejects stale/expired commands.
  A callback must not perform PID updates or bypass the controller.
- Python/Linux scheduling is not hard real-time. Firmware watchdogs and an
  independent emergency-stop path remain the safety mechanisms.

## Safety invariants

1. Middleware is not an authority to actuate motors by itself.
2. Existing controller/Arduino transport remains the only physical command
   path. `MotionCommandValidator` is implemented as a pre-actuation contract,
   but this branch does not route any validator result to the controller or
   serial transport.
3. Invalid, stale, out-of-range, or out-of-order commands must be rejected by
   the future control adapter. The validator requires explicit hardware-derived
   limits and a trusted source epoch; it does not clamp values.
4. Arduino firmware watchdog and motion-release handshake remain mandatory.
5. Simulation commands must never reach physical serial transport.
6. A node startup failure must leave physical runtime in a safe state.

## Migration sequence

1. **Foundation (this branch):** in-process bus, bounded QoS (including local
   deadline/liveliness checks), cooperative executor/actions, namespace/remapping,
   lifecycle cleanup/events, parameter descriptors/change history, state store,
   schema registry, transform buffer, metadata journal, supervisor, graph/metrics,
   service/action contracts and regression tests.
2. **Camera + lane-perception vertical slice (implemented):** the existing
   City/Race capture loops publish raw/resized frames through CameraFramePublisher;
   LanePerceptionNode runs the existing VisionProcessor and publishes a typed
   result. Capture ownership, calibration, dimensions, resizing and camera
   cadence remain with the legacy runtime.
3. **Independent detector adapters (implemented):** AprilTag, Traffic Light
   and Object have separate synchronous Nodes and typed request/result topics.
   Sign has a topic facade around the existing bounded asynchronous/process
   worker, preserving latest-frame replacement, freshness, and pause/resume.
   Debug images and object masks remain local to their detector boundary.
   Crosswalk confirmation, STOP interpretation, Race gates and behavior remain
   in the mode-specific runtime.
4. Behavior adapters: preserve separate City and Race state machines and
   their ordering, stop-hold, deadlock, and maneuver semantics.
5. Control/HAL split: separate PID, command validation, Arduino transport and
   safety coordination behind explicit contracts.
6. Simulator integration: adapt existing simulator contracts without sharing
   physical serial code.
7. Only after profiling: add shared-memory multi-slot ownership, callback groups
   and/or event-queue scheduling, remote transport/discovery, payload recording/
   deterministic replay, and optional bridges.


## Where this design deliberately goes beyond a basic ROS-like bus

The goal is not to recreate ROS 2's breadth or claim universal superiority.
The goal is a robot-specific runtime whose defaults are stricter around
freshness, bounded work, deterministic diagnosis, and safe degradation.

| Capability | Design direction | Why it matters on this robot |
|---|---|---|
| Freshness-first data plane | Source timestamp, queue age, sequence and expiry are distinct contracts. | A late camera frame can be more dangerous than a dropped frame. |
| Deterministic time | Every scheduler and test can use an injected monotonic or simulation clock. | City/Race and CARLA behavior can be replayed without wall-clock sleeps. |
| Multi-rate scheduling | Cooperative periodic timers coalesce missed ticks and report overruns. | Camera, perception, behavior and control have different cadence requirements. |
| Fault containment | Callback breakers, per-node lifecycle, bounded queues and bounded diagnostics. | One failing observer should not stall unrelated work or create an unbounded backlog. |
| Transactional configuration | Atomic multi-parameter commits, validators and change observers. | A partially applied PID or camera configuration is not acceptable. |
| Goal-oriented behavior | Cooperative actions expose progress, deadlines and cancellation. | Crosswalk and maneuver sequences need explicit state, not hidden blocking loops. |
| Versioned world state | Optimistic concurrency protects small shared state snapshots. | Perception and behavior can detect stale decisions instead of silently overwriting newer state. |
| Replay and provenance (metadata journal implemented; persistent replay planned) | Record event metadata, configuration version, model identity and clock domain; keep image blobs out of the in-memory event journal. | Reproduce a field failure with the exact detector/configuration context. |
| Transform graph (3-D timestamped buffer implemented) | Timestamped frame transforms with interpolation limits and validity windows. | Camera, wheel, IMU and map geometry need explicit frame semantics. |
| Adaptive compute budget (planned) | Measure p95 age/latency and shed optional debug, visualization or secondary inference work first. | Preserve the core control path under Raspberry Pi CPU pressure. |
| Transport plug-ins (planned) | In-process default; ownership-safe shared-memory slots locally; optional remote transport later. | Avoid serialization and network discovery overhead until a real use case exists. |

The first version must stay small. Features marked planned are design targets,
not implemented claims. In particular, adaptive scheduling must never silently
reduce safety checks, and replay must preserve sensor timestamps and model/config
identities rather than merely saving rendered video.

## Future extension contracts

Before implementing the next stage, define and test these contracts:

1. **Schema-to-topic binding:** make publishers and subscriptions declare a
   schema identity/version and reject incompatible endpoints at setup.
2. **Transform integration:** connect the transform buffer to sensor/perception
   messages and define canonical frames/units for the actual robot.
3. **Journal replay:** add deterministic event replay and a separate bounded blob
   store for large sensor payloads, preserving config/model/clock provenance.
4. **Adaptive workload manager:** shed noncritical work in a documented order
   (debug overlays, stream encoding, optional detector frequency) while keeping
   the control and safety loops isolated.
5. **Callback groups/event executor:** add only when the measured workload needs
   concurrency or event-queue scheduling; preserve single-owner control state.
6. **Transport contract:** every transport defines ownership, copy count,
   backpressure, ordering, loss behavior, shutdown and stale-buffer recovery.
   A shared-memory transport is not complete until its slot ownership protocol
   is race-tested under producer/consumer restarts.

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

## Implementation update: ROS 2 research and implemented extensions

The original roadmap above was written before the latest extension work. The
following items are now implemented in this branch and supersede the earlier
planned labels:

- **Schema registry:** stable dotted message names, MAJOR.MINOR versions,
  units/frame metadata, and explicit producer-version compatibility. The
  registry does not infer compatibility from Python annotations.
- **Transform buffer:** bounded parent/child 3-D frame tree, normalized
  quaternions, composition/inversion, translation interpolation, quaternion
  SLERP, latest-common-time lookup, graph validation, and no extrapolation by
  default. It is not a complete tf2 replacement.
- **Event journal:** bounded metadata-only ring with monotonic sequence,
  timestamp, node/topic, schema/config version, source sequence and trace ID.
  Image/tensor payloads are rejected and must use a separate blob-retention path.
- **Runtime supervisor:** dependency validation and topological startup,
  reverse-order deactivation, heartbeat leases, fault propagation to dependent
  nodes, and explicit manual recovery. Automatic restart is intentionally
  omitted because hardware-owning nodes may require a firmware recovery
  handshake or operator approval.
- **Runtime graph:** nodes, endpoint/QoS state, parameter descriptors, schemas,
  transform edges, supervisor state, metrics and retained journal metadata.
- **QoS health contracts:** deadline misses and manual publisher-liveliness
  leases are monitored by the executor. Publisher/subscriber lifespan expiry,
  source-age and queue-residence limits are separate policies. These are local
  process contracts, not DDS status events or network watchdog guarantees.

## New implementation update: metrics, command gate and buffer leases

The following additions are now implemented and covered by dedicated tests:

- **Runtime metrics:** the same bounded Metrics instance is injected into the
  topic bus, executor, timers, service/action registries and camera adapter.
  Snapshots expose counters, gauges, bounded timing samples and nearest-rank
  p50/p95/p99 summaries. Fixed metric names avoid unbounded label cardinality;
  failed measurements are counted and never interrupt message delivery.
- **Motion command validation:** `MotionCommandValidator` checks configured
  steering/speed/brake limits, source allowlist and registered producer epoch,
  strict sequence progression, command and safety-snapshot freshness, command TTL,
  runtime mode,
  actuator readiness, armed/inhibit/E-stop state, and an explicit STOP marker.
  A STOP command is accepted through motion inhibit only when it has the
  configured zero-speed target and minimum brake. No values are silently
  clamped. This validator is not connected to `RobotController` or Arduino;
  those remain the sole physical actuation path.
- **Zero-copy frame ownership:** `FrameLease` starts with a producer reference.
  Each subscriber queue and transient-local history owns its own reference;
  dispatch releases the queue reference automatically; `ImageFrame.retain()`
  gives a consumer an explicit handle for longer retention. The producer's
  `on_buffer_released` callback runs only after every owner releases. Copy mode
  remains the default. The release callback must be fast, non-blocking and must
  not re-enter middleware APIs.

Research-to-implementation mapping:

- [ros2_control joint limiting](https://github.com/ros-controls/ros2_control/blob/master/hardware_interface/doc/joint_limiting.rst):
  physical command bounds are configured per hardware interface and enforced
  at the actuator boundary. The Python equivalent uses mandatory explicit
  `MotionCommandLimits`; it intentionally does not guess servo or motor ranges.
- [iceoryx shared-memory communication](https://github.com/eclipse-iceoryx/iceoryx/blob/main/doc/shared-memory-communication.md)
  and [rclcpp loaned messages](https://github.com/ros2/rclcpp/blob/rolling/rclcpp/include/rclcpp/publisher.hpp):
  consumers must finish or explicitly retain a loan before the buffer returns
  to its owner. The Python `FrameLease` mirrors that lifetime contract without
  claiming DDS loaning or inter-process support.
- [OpenTelemetry metrics cardinality](https://opentelemetry.io/docs/concepts/signals/metrics/):
  dynamic attributes can grow time-series cardinality and memory. The local
  metrics collector instead uses a fixed set of names, a configurable series
  ceiling and bounded sample windows.
- [ROS diagnostic_updater](https://github.com/ros/diagnostics):
  periodic diagnostic updates informed the use of snapshots and metrics; this
  branch does not yet expose an exporter, aggregator or Prometheus endpoint. The authenticated Stream API does provide a read-only `/api/middleware/graph` snapshot.

Tests:
`test_middleware_command_safety.py`, `test_middleware_frame_lease.py`,
`test_middleware_camera_adapter.py` and the extended
`test_unit_middleware.py` cover limits, epochs, replay, inhibit/STOP,
producer/consumer ownership, queue overflow, transient-local history,
automatic instrumentation and bounded summaries.

## ROS 2 source and research references

The implementation choices were checked against the ROS 2 design documents,
client-library source, and real-time scheduling literature:

- [rclcpp Executor implementation](https://github.com/ros2/rclcpp/blob/rolling/rclcpp/src/rclcpp/executor.cpp)
  and [ROS 2 executor documentation](https://github.com/ros2/ros2_documentation/blob/rolling/source/ROS-Framework/client-libraries/About-Executors/About-Executors.rst):
  execution is separated from node logic; scheduling behavior and callback
  concurrency are explicit design concerns.
- [ROS 2 QoS design](https://github.com/ros2/design/blob/gh-pages/articles/qos.md)
  and [Deadline, Liveliness, Lifespan design](https://github.com/ros2/design/blob/gh-pages/articles/qos_deadline_liveliness_lifespan.md):
  offered/requested compatibility and freshness/health contracts informed the
  local QoS model.
- [Managed-node lifecycle design](https://design.ros2.org/articles/node_lifecycle.html):
  lifecycle transitions and external supervision informed dependency-aware
  startup and safe deactivation.
- [Intra-process communication design](https://github.com/ros2/design/blob/gh-pages/articles/intraprocess_communication.md):
  per-subscriber buffering and avoiding unnecessary serialization informed
  the local in-process path; this Python implementation does not claim
  ownership-transfer zero-copy semantics.
- [A Survey of Real-Time Support, Analysis, and Advancements in ROS 2](https://arxiv.org/abs/2601.10722)
  and [Reconciling ROS 2 with Classical Real-Time Scheduling of Periodic Tasks](https://doi.org/10.1109/RTAS65571.2025.00027):
  scheduling research motivates measuring reaction time, response time, data
  age, dropped jobs and end-to-end latency instead of assuming a fair executor
  alone provides hard real-time guarantees.
- [PiCAS: Priority-Driven Chain-Aware Scheduling for ROS 2](https://doi.org/10.1109/RTAS52030.2021.00028):
  callback-chain timing motivates preserving timestamps and traceability
  across perception-to-control stages.

These references are design inputs, not claims that this middleware implements
DDS, rclcpp, tf2, or the schedulability guarantees studied in those papers.



## Current physical perception migration status

The City/Race camera-to-lane, AprilTag, Traffic Light and Object detector
boundaries now use independent Middleware Nodes. Their clients synchronously
consume sequence-matched observations at the legacy call sites. Sign
requests/results also pass through a dedicated topic pair, while the
AsyncSignDetector/ProcessSignDetector worker continues to own asynchronous
inference and its existing lifecycle controls.

City/Race continue to own marker interpretation, STOP-hold transitions,
crosswalk green-confirmation policy, Race start/finish gates, obstacle planning,
control and Stream. The pipeline uses a process-local cooperative executor
managed by one bounded-polling Runner thread and owned image copies. Callback
budgets cannot preempt blocking code. Raspberry Pi performance and physical behavior still
require hardware validation.


## Current architecture integration update

Communication implementations now live in `communication/publisher.py`,
`subscription.py`, and `topic_bus.py`; `topics.py` and `middleware/bus.py`
remain import facades. `Node` lifecycle entry points serialize concurrent
transitions with a condition gate, while the gate lock is released during
lifecycle hooks and service/action draining. Reentrant lifecycle transitions
from a hook raise an explicit error.

Lane tracking now separates candidate selection, lane pairing, geometry,
recovery, boundary state, and tracker orchestration. City crosswalk and Race
start-gate/obstacle decisions are extracted into behavior mixins while their
mode `Robot` APIs and control-loop ownership remain in place.

The physical perception graph registers and binds schema version `1.0` for
image, lane, implemented detector messages, Arduino telemetry, odometry
snapshots, and safety status. The telemetry adapter samples the existing locked
connection buffer with a best-effort latest-value topic; it does not create a
serial reader or writer. The runtime-state adapter publishes read-only snapshots
from the mode-owned odometry and controller/connection state; only the mode
continues ingesting encoder records and owning safety transitions. Stream's authenticated
`GET /api/middleware/graph` endpoint returns a read-only graph, QoS, supervisor,
metrics, schema, transform and journal summary, plus the latest parsed telemetry
status. The odometry and safety topics are diagnostic snapshots, not new state
authorities. Controller methods are separated behind mixins, while PID timing and
actuation remain on the existing mode control path. The motion validator remains infrastructure-only and is not connected
to Arduino commands.


## Runtime controls added on feat/robot-middleware-foundation

The physical middleware path now resolves an immutable `MiddlewareRuntimeOptions`
object before creating the perception graph. See
[`python/middleware/README.md`](../python/middleware/README.md) for all CLI flags.
The initial implementation deliberately keeps the following constraints:

- The `balanced` profile is behavior-compatible: cooperative dispatch, copy-mode
  camera frames, no trace file, and the current detector adapter semantics.
- `low-latency` is an event-wakeup notification mode over the existing fair,
  cooperative single-thread dispatcher. It does not create worker callback
  concurrency or preempt blocking callbacks.
- `diagnostic` enables a bounded metadata-only TraceRecorder and JSONL export.
- Frame identity is `(run_id, source_epoch, sequence)`; pipeline freshness and
  the lane-result deadline are checked before the mode consumes a result.
- Runtime graph health separates execution liveness from camera, lane-result,
  and buffered Arduino telemetry freshness. Telemetry freshness is not a new
  motor interlock.
- `--no-middleware` intentionally selects the legacy direct lane path. It does
  not modify City/Race behavior, controller ownership, Arduino serial ownership,
  firmware watchdog or E-stop behavior.


## Latest-frame backpressure and worker lifecycle

The physical required lane path uses a one-slot `LatestFrameMailbox` between
the topic callback and the lane inference worker. The mailbox stores at most
one unprocessed frame: a newer frame replaces the pending frame, the displaced
frame is marked superseded, and counters expose accepted, replaced, taken,
cleared and rejected-after-close samples. This bounds queue residence instead
of allowing a slow detector to accumulate an image backlog. It is a policy for
replaceable sensor samples only; commands, STOP signals, telemetry events and
other non-droppable messages must use their own delivery contracts.

`WorkerManager` owns the lane worker thread lifecycle. A worker receives a
cooperative stop event, and mailbox wakeup breaks an idle wait during shutdown.
A detector call already executing cannot be preempted. If it exceeds the
configured shutdown timeout, the runtime reports the timeout and refuses to
start a second worker while the old thread remains alive. The thread remains
daemonized as before so a permanently blocked third-party detector cannot
prevent process exit; this is fault reporting, not forced thread termination.

The physical diagnostics graph exposes the worker lifecycle snapshot and
mailbox counters under `input_health.lane_worker`. The worker remains separate
from the cooperative middleware executor: it runs only the existing required
lane inference callback. This does not introduce parallel executor callbacks,
change the control-cycle sequence, or alter controller/Arduino Serial ownership,
firmware watchdog, STOP policy or the physical emergency-stop path.
