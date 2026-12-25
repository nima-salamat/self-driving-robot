# Robot Middleware

A lightweight, process-local robotics runtime foundation. It borrows useful
ideas from ROS 2 but is not ROS 2, does not implement DDS, and does not claim
hard real-time scheduling.

## Package layout

```text
middleware/
├── core/           # Runtime context, node lifecycle, clocks, registry, parameters
├── communication/  # QoS, publisher, subscription, topic bus, services, actions
├── runtime/        # Cooperative executor and lifecycle-owned timers
├── adapters/       # Camera, perception, detector, and read-only Arduino telemetry nodes
├── safety/         # Fail-closed motion-command validation (not an actuator)
├── messages/       # Typed sensor/actuator contracts and reference-counted frame leases
├── state/          # Versioned world state
├── diagnostics/    # Bounded metrics
├── schema.py       # Explicit message schema/version registry
├── tf.py           # Timestamped 3-D transform buffer
├── journal.py      # Bounded metadata event journal
└── supervisor.py   # Dependency-aware lifecycle supervision
```

The old top-level modules are compatibility shims. New internal code should
depend on the grouped package APIs, not the shims.

## Optional asyncio perception coordinator

The default execution topology remains unchanged. To enable the frame-scoped
async coordinator in physical City/Race modes, pass:

```bash
python main.py --mode city --async-perception
python main.py --mode race --async-perception --process-pool
```

The async flag does not enable multiprocessing. It starts one managed asyncio
event loop in a dedicated Thread and uses it only to coordinate detector
request Futures, frame deadlines, cancellation and result collection. Actual
inference remains in the existing detector worker Threads or in the optional
auxiliary Process Pool. The Middleware Executor remains a separate
single-owner callback dispatcher; City/Race remain the sole owners of PID,
STOP and Arduino commands.

For each lane-admitted camera frame, configured AprilTag, object and
crosswalk-relevant traffic-light requests are submitted before the mode waits
for a matching lane observation when that crosswalk branch has admitted a
lane-backed FrameSession. Crosswalk diagnostic paths that deliberately skip
lane admission retain their existing synchronous traffic-light path. All async
requests retain the same camera FrameKey and capture timestamp. Result
delivery crosses from Middleware callbacks into asyncio using thread-safe
loop scheduling. The task budget
and per-detector queues are bounded. In async mode each detector retains at
most one not-yet-started request: newer frames supersede older queued frames,
while already-running inference is allowed to finish and its late result is
discarded. Stale, late, cancelled or mismatched results are discarded.

A missing AprilTag result never becomes a negative tag observation: the
current decision frame is discarded and the physical mode keeps its safety
STOP latched. Traffic-light uncertainty continues to hold the crosswalk.
Object detection is currently diagnostic-only in the physical mode handler;
a missing object result is skipped rather than fabricated. Stop-hold monitoring
that does not admit a lane frame continues to use its existing synchronous
detector path. The feature is experimental and remains opt-in pending test and
Raspberry Pi performance verification.

## Optional auxiliary detector process pool

The default execution topology is unchanged. To explicitly enable process-based
inference for independent AprilTag, traffic-light and object detections in
physical City/Race modes, pass:

```bash
python main.py --mode race --process-pool
python main.py --mode city --process-pool --process-pool-max-workers 2
```

The worker count is selected from CPUs visible to the running process, taking
CPU affinity and Linux cgroup quotas into account. One CPU slot is reserved
for the main mode process; existing camera-process and sign-process/ONNX thread
budgets are reserved too. The pool is capped by the number of configured
auxiliary detectors and can be further limited with
`--process-pool-max-workers`. If no spare CPU capacity is available, startup
falls back to the existing detector threads.

This pool does not include stateful lane tracking, the existing sign worker,
the middleware executor, the PID/controller, emergency STOP policy, or
Arduino serial I/O. It transports image data and detector settings only.
Pool startup failure falls back to the existing thread path; a timed-out pool
is terminated and the affected detector request fails rather than being
silently rerun. Later requests can use the detector's thread fallback. The
pool is experimental and may not improve latency on every workload because
image arrays must be copied to worker processes.

## Included capabilities

- Typed topics with bounded per-subscriber queues and explicit overflow rules.
- ROS 2-inspired offered/requested QoS matching for reliability, durability,
  deadline, liveliness and lifespan.
- Reliable fan-out uses bounded admission: a full reliable subscriber queue
  rejects the publication atomically instead of silently dropping it.
- Transient-local publishers retain bounded in-memory history and replay it to
  late-joining transient-local subscribers.
- Manual-by-topic liveliness leases are checked by the executor; automatic
  liveliness is renewed while the executor is making progress.
- Source-age and queue-residence limits, sequence ordering per producer epoch,
  and separate freshness policies. Physical auxiliary-detector requests retain
  the original camera-capture timestamp and are rejected if the frame is stale
  before inference or ages out before result publication.
- Cooperative executor with callback error isolation, round-robin queue draining,
  fairness and optional time budget. Each spin continues until all tasks are idle
  for a full pass or the callback/time budget is exhausted.
- Drift-aware periodic timers that coalesce missed ticks instead of creating catch-up bursts; Node-owned timers run only while their Node is ACTIVE and are removed on cleanup.
- Unified `MiddlewareContext` owning the shared bus, services, actions,
  parameters, world state, diagnostics, node registry and executor.
- Node-owned services/actions and full configure/activate/deactivate/cleanup/shutdown
  lifecycle, including bounded transition history and failure rollback.
- A per-Node callback-admission gate shared by subscriptions, timers, service
  handlers and action-generator steps. Deactivation closes admission first,
  requests action cancellation, then waits for admitted work to leave before
  invoking resource-release hooks.
- Node namespaces and endpoint remapping.
- Injectable system/manual clocks for deterministic tests and simulation.
- Validated, versioned parameters with atomic multi-key updates, descriptors,
  read-only constraints, observers and bounded change events.
- Typed request/response services with post-call deadline reporting.
- Cooperative generator-based actions scheduled by the executor with feedback,
  cancellation, deadlines, fair advancement, and bounded active-goal/history retention.
- Versioned state store with optimistic concurrency control.
- Node graph snapshots and automatically integrated, bounded metrics:
  counters, gauges, latency sample windows, and p50/p95/p99 summaries.
- Camera and topic instrumentation for frame/byte counts, queue drops,
  backpressure, callback duration, capture age and copy volume.
- A fail-closed `MotionCommandValidator` with hardware-profile limits,
  source allowlists/epochs, freshness, sequence replay protection, runtime-mode
  matching, actuator readiness, motion inhibit and explicit safe-STOP validation.
  It is a pre-actuation gate only and is not connected to Arduino.
- Optional reference-counted frame leases for explicit zero-copy publication.
  Queue, transient-local history and callback delivery each own a reference;
  a consumer can retain a buffer beyond its callback and release it afterwards.
- Typed image and expiring motion command contracts.
- Explicit message schema names, versions, units, frame semantics and compatibility,
  enforced when publishers and subscribers are created; required fields are
  validated before publication.
- Timestamped 3-D transforms with bounded frame/edge cardinality and history,
  interpolation, quaternion SLERP, latest-common-time lookup and no extrapolation
  by default.
- Bounded metadata event journal; image/tensor payloads are never retained.
- Dependency-aware supervisor with topological startup, heartbeat leases,
  dependent-node deactivation and explicit recovery.
- ROS-style node namespaces, name resolution and endpoint remappings.
- CameraFramePublisher for owned, read-only raw/resized frame payloads and
  CameraNode for optional lifecycle-managed capture. Physical City/Race now use
  CameraFramePublisher at their existing capture handoff and a
  PhysicalPerceptionPipeline for typed lane, AprilTag, traffic-light, object,
  sign-worker, read-only buffered Arduino telemetry, and read-only runtime
  odometry/safety snapshot topics. CameraNode is not started alongside
  the legacy City/Race camera loop.
- Lifecycle transition history, parameter descriptors and runtime graph introspection.

## Minimal topic example

```python
from middleware import Executor, Node, QoSProfile, TopicBus

bus = TopicBus()
sensor = Node("sensor", bus)
consumer = Node("consumer", bus)
publisher = sensor.create_publisher("/demo/value", int)
received = []
consumer.create_subscription(
    "/demo/value", int, received.append, qos=QoSProfile(depth=1)
)
sensor.configure()
consumer.configure()
sensor.activate()
consumer.activate()
publisher.publish(42)
Executor(bus).spin_once()
assert received == [42]
```

## Unified runtime example

```python
from middleware import MiddlewareContext

runtime = MiddlewareContext()
camera = runtime.create_node("camera_node")
planner = runtime.create_node("planner_node")

camera.declare_parameter("fps", 60, validator=lambda value: value > 0)
publisher = camera.create_publisher("/sensors/camera/status", str)
planner.create_subscription("/sensors/camera/status", str, print)

camera.configure()
planner.configure()
camera.activate()
planner.activate()

publisher.publish("camera ready")
runtime.executor.spin_once()
runtime.shutdown()
```

For versioned message contracts, register the schema before creating endpoints,
then pass `schema_name` and `schema_version` to both `create_publisher()` and
`create_subscription()`. A subscriber schema explicitly lists producer versions
it accepts; an endpoint without a schema cannot silently connect to a
schema-declared endpoint. TopicBus validates the Python message type and declared schema/version
compatibility at endpoint registration, then validates required field presence
before publication. It does not infer field types, units, or conversions.
Successful publications are indexed in
the bounded event journal as metadata only, never with the message payload.

Publisher and subscription QoS are configured independently. A reliable publisher can satisfy a best-effort or reliable subscriber; a best-effort publisher cannot satisfy a reliable subscriber. A transient-local publisher can satisfy volatile or transient-local subscribers, while a volatile publisher cannot satisfy a transient-local subscriber. Transient-local history is bounded by publisher depth and replayed atomically with subscriber activation; concurrent live publications cannot overtake the retained snapshot. This is an in-process approximation, not DDS durability or a persistence guarantee. A finite subscription deadline is a requested offered/requested QoS contract and therefore requires a publisher that offers a compatible deadline (equal or faster); it is not a consumer-only timeout switch. Publisher/subscriber deadline counters, manual liveliness leases and sample lifespan are evaluated by the local executor/queue path; they cannot detect a stopped executor from inside the same process. Lifespan also expires transient-local history before replay. Schema compatibility is checked at topic endpoint registration whenever either endpoint declares a schema; both sides must declare compatible contracts. The event journal stores scalar metadata only, not camera frames or a complete replayable rosbag. Use `Node.create_service()` and `Node.create_action()` for lifecycle-owned endpoints. Action handlers must be generator functions and are advanced by the same executor as topic callbacks and timers. A camera raw/resized pair can be submitted through `TopicBus.publish_batch()` so reliable admission is all-or-nothing.

## Supervised runtime and frame transforms

```python
from middleware import MiddlewareContext

runtime = MiddlewareContext()
camera = runtime.create_node("camera", heartbeat_timeout_ns=500_000_000)
perception = runtime.create_node("perception", dependencies=("camera",))
runtime.start()
camera.heartbeat()
runtime.executor.spin_once()
runtime.stop()
runtime.shutdown()
```

Transform convention is parent_frame <- child_frame. Supply timestamps from
the same monotonic clock domain used by the runtime:

```python
runtime.transforms.set_transform(
    "base_link", "camera_optical", timestamp_ns=1_000,
    translation=(0.10, 0.0, 0.15), static=True,
)
base_from_camera = runtime.transforms.lookup(
    "base_link", "camera_optical", timestamp_ns=1_000,
)
```

The supervisor does not automatically restart failed nodes. A hardware-owning
node may need a firmware handshake, serial reinitialization, or operator
approval before it can safely be reactivated.

## Execution and safety model

- Standalone runtimes can dispatch manually with `spin_once()`. Physical
  City/Race use one managed ExecutorRunner thread; callbacks remain
  cooperatively single-threaded. The runner polls with a bounded idle wait and
  accepts wake notifications. Callback/time budgets apply between callbacks,
  so a blocked callback cannot be preempted. Executor scheduling,
  ActionRegistry registration/submission and Node lifecycle remain
  single-owner-thread APIs. ActionHandle cancellation is safe from another
  thread.
- Subscriber queues, action feedback/history, timer count, world-state keys
  and diagnostic metric cardinality are bounded.
- A callback exception is isolated from other subscriptions. Repeated failures
  may disable the failing subscription according to its QoS policy.
- Deactivating a node clears pending input; `cleanup()` releases configured
  endpoints and returns the node to `UNCONFIGURED`; shutting down unregisters
  its subscriptions.
- `RuntimeSupervisor.start_all()` can order startup by declared dependencies.
  Heartbeat faults deactivate dependent nodes; automatic restart is deliberately
  disabled for hardware owners. Fault history is bounded. Lifecycle callbacks and
  capture-thread joins run outside the supervisor registry lock. After an ERROR,
  `recover()` is allowed only when the node's `on_cleanup()` rollback completed
  successfully; it then explicitly resets to UNCONFIGURED, configures and
  activates. `recover_subtree()` performs this recovery in dependency order.
- Service handlers are synchronous. Their request timeout uses the runtime's
  injected clock and is detected after return, not used to preempt Python code.
  Node-owned handlers also participate in the owner's callback-quiescence gate.
- Node deactivation closes callback admission before disabling subscriptions,
  timers, services and actions. Work admitted earlier is allowed to finish;
  pending subscription samples are cleared and active Node-owned action goals
  receive cancellation. on_deactivate(), on_cleanup() and on_shutdown() do not
  release resources until the common barrier is idle.
- Node defaults callback_quiescence_timeout_s to 5 seconds. Configure a
  different finite non-negative timeout with
  runtime.create_node("worker", node_options={"callback_quiescence_timeout_s": 2.0}).
  If admitted work does not finish before the deadline, the Node fails closed
  into ERROR, raises CallbackQuiescenceTimeout, and does not run cleanup hooks
  or claim recovery is safe. Python callbacks are never forcibly preempted.
  If MiddlewareContext.shutdown() is called while a timed-out callback is still
  executing, it returns with the affected Node still registered and keeps the
  Executor and shared registries open; it does not pretend shutdown completed.
  Once the callback exits, call shutdown() again. The Node then runs its
  deferred on_cleanup() hook, followed by on_shutdown(), and the Context can
  close the shared runtime. This is intentionally a retryable, fail-closed
  shutdown sequence rather than forced resource release under live user code.
- Synchronous lifecycle transitions and Supervisor operations from inside a
  Node-owned callback are rejected before mutating lifecycle/fault state.
  Request those transitions through an external coordinator instead.
- Standalone ServiceRegistry and ActionRegistry registrations without a
  Node-owned callback gate retain their registry-local synchronous drain and
  cancellation behavior.
- Action handlers must be generator functions and yield progress frequently.
  Cancellation and deadlines are checked between yields; a blocking step still
  blocks the cooperative executor.
- Deadline misses and manual publisher-liveliness leases are checked by the
  executor; automatic liveliness is renewed while the executor is running.
  These local contracts do not provide a network watchdog.
- The middleware does not directly control motors. Existing controller,
  Arduino transport, firmware watchdog, and physical emergency-stop path remain
  authoritative.
- The bus is process-local; no remote transport, DDS discovery, or serialization
  is implemented. Copy-mode image payloads are owned, read-only arrays. Optional
  `copy_payload=False` requires an `on_buffer_released` callback and uses
  reference-counted leases across subscriber queues, callbacks and transient-local
  publisher history. A callback that needs to keep pixels after returning must
  call `frame.retain()` and later `release()` the returned handle. The producer
  must not mutate or recycle the original buffer until the release callback is
  invoked. That callback runs synchronously on final release and must be fast,
  non-blocking, and must not re-enter middleware APIs; use it only to return the
  buffer/token to a thread-safe pool. This in-process lease does not define
  cross-process shared-memory ownership.

See [Robot Middleware Architecture](../../docs/ROBOT_MIDDLEWARE.md) for the
migration plan and invariants, [Middleware Implementation Notes](../../docs/MIDDLEWARE_IMPLEMENTATION_NOTES.md)
for the new metrics, command-validation and frame-lease designs, and
[ROS 2 Source Review and Design Decisions](../../docs/ROS2_RESEARCH_AND_DESIGN_DECISIONS.md)
for the source-level mapping, research references and deliberate omissions.


## Physical City/Race perception graph

\`PhysicalPerceptionPipeline\` keeps the legacy Camera as capture owner and
composes independent Nodes for lane, AprilTag, traffic light, object and sign
inference. Lane, AprilTag, traffic-light and object clients synchronously
consume their matching typed result inside the existing control cycle. Object
masks remain inside the ObjectDetectionNode; only the compact component and
percentage cross the Topic boundary.

The SignDetectionNode is a topic facade around the existing bounded
AsyncSignDetector/ProcessSignDetector worker. It preserves latest-frame queue
replacement, freshness filtering, and phase/operator pause controls instead
of replacing that worker with a new inference thread. Debug images stay in
local per-sequence handoffs, not result messages.

The mode still owns camera capture, City/Race STOP and crosswalk behavior,
Race start/finish gates, obstacle planning, Stream, controller/PID and Arduino
transport. All Middleware callbacks currently run on the same cooperative
executor; this is a process-local architecture boundary, not parallel
inference or DDS. See \`docs/ROBOT_MIDDLEWARE_CAMERA_ADAPTER.md\` for topics,
ownership and hardware benchmark requirements.


Physical perception schemas are registered by `MiddlewareContext` and bound to
the image, lane and detector topic endpoints. Current contracts use version
`1.0`; version `1.0` producers and consumers interoperate, and no cross-version
compatibility is declared. Odometry and safety status remain outside middleware
until their stateful mode-owned update paths have explicit contracts. The authenticated Stream API exposes a
read-only, bounded diagnostics snapshot at `/api/middleware/graph` while the
physical perception context is available.


## Runtime profiles, freshness and tracing

Physical City/Race can select a validated middleware profile before hardware
startup:

| Option | Default | Meaning |
|---|---|---|
| `--middleware` / `--no-middleware` | enabled | Select the process-local middleware path or the legacy direct perception path. |
| `--middleware-profile` | `balanced` | `balanced`, `low-latency`, or `diagnostic`. |
| `--middleware-executor` | profile-defined | `cooperative` or `event-wakeup`. |
| `--middleware-trace` | profile-defined | `off`, `summary`, or `detailed`. |
| `--middleware-trace-file PATH` | unset | Export the retained metadata trace as JSONL on shutdown. Requires tracing. |
| `--middleware-max-frame-age-ms` | 250 | Maximum capture-to-consumption age for the required lane frame/result. |
| `--middleware-request-timeout-ms` | 2000 | Maximum wall/clock budget for a lane result. |
| `--no-middleware-telemetry` | enabled | Disable the optional read-only Arduino telemetry node. |

The `balanced` profile preserves the cooperative dispatcher and disables trace
collection. `low-latency` enables event notifications from TopicBus to the
managed runner, but dispatch remains single-owner and cooperative; it is not a
preemptive EventsExecutor and makes no latency guarantee. `diagnostic` enables
a bounded detailed trace. All profiles retain copy-mode frame ownership.

Each captured frame is identified by `(run_id, source_epoch, sequence)`.
The bounded `PipelineCoordinator` tracks capture, lane queue, lane inference
and mode-result wait stages. `FreshnessGuard` rejects future timestamps,
expired pipeline deadlines and source ages beyond the configured bound before
a lane result is returned to City/Race. A rejected or timed-out required lane
result still travels through the existing physical-mode SAFE_STOP path.

The trace is metadata-only: it does not store images, tensors or arbitrary
callback objects. The runtime graph exposes recent trace events, bounded
per-frame stage timings, and separate camera/lane/telemetry input freshness
alongside Node/worker execution liveness. Arduino telemetry freshness is
diagnostic only and does not change motor policy.

For a normal lane-following cycle, the camera FrameKey
(run_id, camera_source_epoch, sequence) is retained alongside the lane
message's own safety header. The trace links lane_result_delivered,
control_input_accepted, and ordinary actuator_command events to that
same camera key. Actuator events contain the command kind, bounded numeric
target (or pulse segment count), validation result, duration and firmware
acknowledgement outcome; raw serial command text and image payloads are not
stored. The trace's frame_role=lane_freshness_guard explicitly means this
is the lane frame used by the final motion freshness gate.

AprilTag requests retain their source camera key; after the matching result
passes freshness validation, the trace records auxiliary_detector_result.
City/Race then emit detector_decision_consumed for the actual tag decision,
including whether a tag was selected and STOP-related interpretation. The
asynchronous sign worker maps the middleware command sequence to the
worker's returned request ID, associates the matching sign observation with
the camera key, and records the City/Race sign-filtering decision separately.
These events distinguish inference output from the later decision that
consumed it.

In Race adaptive obstacle avoidance, the object detector result is now linked
to its original camera capture and a detector_decision_consumed event records
whether the localized component was accepted as an in-lane obstacle, classified
outside the lane, or left unconfirmed. The subsequent obstacle_planner_decision
records planner state, reason, selected path and target speed/steering. The
camera FrameKey identifies the image/lane input only; front ultrasonic evidence
keeps its own telemetry sample sequence, received timestamp and age, while
odometry keeps its own encoder sample timestamp, age and validity. A missing
camera key is recorded as missing rather than inferred from the sensor or
encoder sequence. Planner decisions are recorded before ordinary steering/
speed writes, so a later actuator_command distinguishes intended target from
firmware-acknowledged application. A steering/speed acknowledgement failure
emits a second SAFE_STOP planner transition. Mode-level overrides for stale/
missing lane, unsupported lane-loss pulse recovery and serial reconnect are
recorded as adaptive_obstacle_override events, explicitly tagged as safety
overrides rather than ordinary planner.update() decisions.

City crosswalk traffic-light decisions also emit detector_decision_consumed
against the exact capture FrameKey. The event differentiates red hold,
unknown hold, green pending confirmation, green confirmed while the dwell
timer is still running, and crossing permission; it includes the rolling
green count/window and dwell completion state. Thus a detector classification
is distinguishable from the policy decision that allowed (or withheld)
crossing. Firmware-owned pulse-route choices still keep their own semantic
source and are not yet joined to a full multimodal causal record. The trace is
metadata-only and does not change planner behavior, the emergency STOP path or
Arduino serial ownership.


Emergency STOP remains on its existing controller/firmware safety path and
is not converted into an ordinary motion trace event.

Example:

```bash
python main.py --mode city --middleware-profile diagnostic \
  --middleware-trace-file output/middleware-trace.jsonl
```

The `low-latency` and `event-wakeup` names describe a selectable experimental
wakeup strategy, not an asserted performance improvement. Compare it against
`balanced` under the same Raspberry Pi workload before adopting it as a
default. `FrameLease` remains an API-level opt-in; the physical runtime keeps
safe copy mode until a measured buffer-pool/release contract is introduced.


## Latest-frame mailbox and managed workers

Physical lane perception uses a one-slot `LatestFrameMailbox` between the
topic callback and inference worker. New samples replace an unprocessed sample;
the displaced frame is marked superseded and accepted/replaced/taken/cleared
counters are visible in diagnostics. This is only for replaceable sensor
samples, never motor commands or reliable events.

A shared `WorkerManager` owns the lane worker thread lifecycle. Shutdown wakes
an idle mailbox wait, records worker errors, and reports blocked callbacks.
A timed-out worker is not overlapped by a second worker during reactivation.
\n## Performance benchmarking

The process-local middleware microbenchmark is intentionally hardware-free:

~~~bash
python python/tools/benchmark_middleware.py --iterations 20000 --warmup 2000 --trace-mode off --json /tmp/middleware-off.json
python python/tools/benchmark_middleware.py --iterations 20000 --warmup 2000 --trace-mode detailed --json /tmp/middleware-detailed.json
~~~

Run it on the target Raspberry Pi to compare its Python/CPU/thermal environment
and the Subscription, Timer, Service and Action dispatch paths. In summary
and detailed modes, each measured callback/handler also records a
stage_completed event inside the timed path; off mode records none. The JSON
report separates total trace events from retained-ring events and dropped
events, so buffer saturation is visible rather than mistaken for missing
samples. Compare off, summary and detailed on the same target and workload to
estimate the cost of each trace mode. The report also includes throughput,
median/p95/p99/max round-trip latency, available thermal zones and peak RSS
where the platform exposes it. It does not access the
camera, Arduino, sensors or motors and is not a substitute for a physical
camera-to-actuator benchmark. Use the middleware trace from a real robot run
for end-to-end camera/lane/planner/actuator latency; do not infer those costs
from this synthetic microbenchmark.

