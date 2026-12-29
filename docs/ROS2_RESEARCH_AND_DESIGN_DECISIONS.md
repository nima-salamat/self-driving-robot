# ROS 2 Source Review and Robot Middleware Decisions

## Purpose

This document records the source-level and literature review used to evolve this
repository's robot middleware. The implementation is **ROS 2-inspired**, not a
ROS 2 implementation: it does not implement the ROS client-library ABI, RCL/RMW,
DDS discovery, DDS wire protocols, or interoperability with ordinary ROS 2 nodes.

The design target is the current robot: a Raspberry Pi 4, Picamera2/OV5647 camera,
Arduino Mega over the existing serial protocol, and a separate CARLA adapter.
The middleware must not replace the current controller, firmware watchdog,
serial writer, emergency stop, or physical/simulation boundary.

## ROS 2 implementation and design material reviewed

### Source code

The review covered the implementation paths below, not only API tutorials:

- `rclcpp/src/rclcpp/executor.cpp`: entity collection, executor ownership,
  notifications, wait-set management, callback dispatch and cancellation.
- `rclcpp/src/rclcpp/experimental/executors/events_executor/events_executor.cpp`:
  event-queue based scheduling and timer integration.
- `rclcpp/src/rclcpp/callback_group.cpp`: callback-group ownership,
  mutually-exclusive scheduling state and entity registration.
- `rcl/src/rcl/node.c`: node initialization, name/namespace validation,
  context ownership and failure cleanup.
- `rcl/src/rcl/publisher.c` and `subscription.c`: endpoint initialization,
  type-support registration, QoS hand-off to RMW and deterministic teardown.
- `rclcpp_lifecycle/src/lifecycle_node_interface_impl.cpp`: lifecycle transition
  validation, transition callbacks, state changes and error handling.
- `rclcpp_action/include/rclcpp_action/server.hpp`: goal acceptance, cancellation,
  feedback publication, result retention and action-server lifecycle.
- ROS 2 design documents for intra-process communication, managed lifecycle,
  QoS, and deadline/liveliness/lifespan status events.
- `ros2_tracing` design documentation for instrumentation points around
  publication, taking messages, callback registration and callback execution.

Primary source links:

- [rclcpp executor](https://github.com/ros2/rclcpp/blob/rolling/rclcpp/src/rclcpp/executor.cpp)
- [Events Executor](https://github.com/ros2/rclcpp/blob/rolling/rclcpp/src/rclcpp/experimental/executors/events_executor/events_executor.cpp)
- [Callback groups](https://github.com/ros2/rclcpp/blob/rolling/rclcpp/src/rclcpp/callback_group.cpp)
- [RCL node initialization](https://github.com/ros2/rcl/blob/rolling/rcl/src/rcl/node.c)
- [RCL publisher](https://github.com/ros2/rcl/blob/rolling/rcl/src/rcl/publisher.c)
- [RCL subscription](https://github.com/ros2/rcl/blob/rolling/rcl/src/rcl/subscription.c)
- [Lifecycle node transition implementation](https://github.com/ros2/rclcpp/blob/rolling/rclcpp_lifecycle/src/lifecycle_node_interface_impl.cpp)
- [ROS 2 action server implementation](https://github.com/ros2/rclcpp/blob/rolling/rclcpp_action/include/rclcpp_action/server.hpp)
- [Intra-process communication design](https://design.ros2.org/articles/intraprocess_communications.html)
- [Managed node lifecycle design](https://design.ros2.org/articles/node_lifecycle.html)
- [QoS policy design](https://design.ros2.org/articles/qos.html)
- [Deadline, liveliness and lifespan design](https://design.ros2.org/articles/qos_deadline_liveliness_lifespan.html)
- [ros2_tracing design](https://github.com/ros2/ros2_tracing/blob/rolling/doc/design_ros_2.md)

### Research

- Macenski et al., *Robot Operating System 2: Design, architecture, and uses
  in the wild*, Science Robotics 7(66), 2022.
  [DOI: 10.1126/scirobotics.abm6074](https://doi.org/10.1126/scirobotics.abm6074)
- Teper et al., *Reconciling ROS 2 with Classical Real-Time Scheduling of
  Periodic Tasks*, RTAS 2025.
  [DOI: 10.1109/RTAS65571.2025.00027](https://doi.org/10.1109/RTAS65571.2025.00027)
- Teper et al., *Bridging the Gap between ROS 2 and Classical Real-Time
  Scheduling for Periodic Tasks*, 2024.
  [arXiv:2408.03696](https://arxiv.org/abs/2408.03696)
- Sobhani, Choi and Kim, *Timing Analysis and Priority-driven Enhancements of
  ROS 2 Multi-threaded Executors*, 2024.
  [arXiv:2408.08440](https://arxiv.org/abs/2408.08440)
- Xu et al., *Real-Time Scheduling and Analysis of Processing Chains on
  Multi-threaded Executor in ROS 2*, RTSS 2022.
  [DOI: 10.1109/RTSS55097.2022.00013](https://doi.org/10.1109/RTSS55097.2022.00013)
- Tang et al., *Timing Analysis of Processing Chains with Data Refreshing in
  ROS 2*, Journal of Systems Architecture, 2024.
  [DOI: 10.1016/j.sysarc.2024.103259](https://doi.org/10.1016/j.sysarc.2024.103259)
- Casini et al., *A Survey of Real-Time Support, Analysis, and Advancements in
  ROS 2*, 2025.
  [arXiv:2601.10722](https://arxiv.org/abs/2601.10722)

The recurring research lesson is that an executor's scheduling semantics,
callback execution time, data age and end-to-end processing-chain latency matter
as much as the nominal message transport. A multi-threaded executor is not
automatically more deterministic; callback grouping and resource contention
must be modelled and measured.

## Source-level findings applied to this design

- `rclcpp::Executor` owns a wait set and rebuilds entity collections when nodes or callback groups change; guard conditions wake it for shutdown and entity updates. The local executor keeps a simpler cooperative polling loop because the current node graph is small and no Raspberry Pi benchmark yet justifies an event queue.
- `EventsExecutor` moves readiness into a queue and uses a timer manager. This is the basis for a future event-driven option, but adopting it now would add wake-up, cancellation and queue-ordering complexity without measured evidence of benefit.
- `CallbackGroup` stores entity ownership and an atomic `can_be_taken_from` gate. The local executor is single-threaded, so mutually-exclusive/reentrant groups would not add concurrency guarantees today. They are deferred until a worker executor is justified and its processing chains can be measured.
- `rcl_node_init` validates names and namespaces before resource setup; `rcl_publisher_init` resolves/remaps the topic, passes requested QoS into RMW, registers type metadata, and has explicit failure cleanup. This project adopts validation, remapping, endpoint contracts and rollback, but replaces RMW/DDS type support with its local SchemaRegistry.
- The ROS 2 intra-process design emphasizes ownership and buffer lifetime. This is why the camera adapter copies by default and exposes no implicit zero-copy/reusable-buffer promise.

The scheduling papers reinforce that end-to-end response time depends on executor policy, callback execution time, callback-group contention and processing-chain dependencies. The 2024 Events Executor work shows how an event queue can make classical periodic-task analysis more applicable; the multi-threaded executor work analyzes the effects of priority scheduling and mutually-exclusive groups. For this robot, the first step is bounded fair single-threaded dispatch, explicit freshness, coalesced timers and profiling; a worker pool is not a default optimization.

## Mapping to this repository

| ROS 2 concept | Repository implementation | Decision and limitation |
|---|---|---|
| Nodes, namespaces and remapping | `core.node.Node`, `core.names`, `NodeRegistry` | Adopted for logical names and endpoint resolution. Nodes remain in one Python process. |
| Composition | `MiddlewareContext.create_node()` | Multiple nodes share one process and one runtime. No per-node process isolation is implied. |
| Lifecycle | `LifecycleState`, `LifecycleEvent`, `Node.configure/activate/deactivate/cleanup/shutdown` | Adopted with bounded transition history and rollback. Hardware recovery still requires the owning HAL/firmware handshake. |
| Topics and type contracts | `TopicBus`, `Publisher`, `Subscription` | Typed, process-local fan-out with bounded per-subscriber queues. Not a DDS/RMW implementation. |
| QoS reliability | `ReliabilityPolicy`, `BackpressureError` | Best-effort can lose samples. A reliable local publish is rejected atomically when a reliable subscriber queue is full; it does not silently discard data or block forever. |
| QoS durability | `DurabilityPolicy` and publisher history | Transient-local history is bounded by depth and lives only as long as the publisher. It is not disk persistence. |
| QoS deadline | `QoSProfile.deadline_ns`, publisher/subscriber deadline counters and `EventJournal` events | Missed intervals are counted on executor checks and late samples; publisher misses are journaled. There is no DDS status-event API. |
| QoS liveliness | `LivelinessPolicy`, `Publisher.assert_liveliness()`, `TopicBus.check_liveliness()` | Manual-by-topic lease detects a publisher that stops publishing/asserting while the executor is running. Automatic liveliness is renewed by executor progress. This is local monitoring, not remote process discovery. |
| QoS lifespan | `QoSProfile.lifespan_ns` plus source-age/queue-age limits | Publisher and subscriber lifespans expire queued samples and transient-local history; this is local expiry, not DDS transport behavior. |
| Services | `ServiceRegistry` | Typed synchronous request/response. Timeouts are observed after a handler returns; Python cannot preempt a blocking handler. |
| Actions | `ActionRegistry` | Cooperative generator handlers with feedback, cancellation and deadlines. A blocking generator step still blocks the executor. |
| Parameters | `ParameterStore`, `ParameterDescriptor`, `ParameterEvent` | Namespaced, validated, atomic updates; read-only metadata and bounded change history. Active-node writes remain disabled by default for safety. |
| Transform tree | `TransformBuffer` | Timestamped 3-D transforms, bounded frame/edge/history cardinality, interpolation bounds and no extrapolation by default. This is a small local transform utility, not full tf2 interoperability. |
| Message schema | `SchemaRegistry` | Explicit version/units/frame metadata and compatibility declarations. TopicBus validates schema identity/version at endpoint registration and required field presence before publish; both endpoints must declare a schema whenever either does. It does not infer field types or unit conversions. |
| Camera lifecycle | `CameraNode`, `CameraFramePublisher` | Dedicated capture I/O thread, lifecycle-owned publishers, duplicate/invalid frame rejection and explicit camera ownership. Not yet wired into City/Race startup. |
| Event tracing | `EventJournal` | Bounded scalar metadata only; image and other large payloads are deliberately excluded. It is not a rosbag replacement. |
| Runtime supervision | `RuntimeSupervisor` | Dependency-ordered startup, heartbeat checks and dependent-node deactivation. No automatic restart of hardware owners. |
| Executors | `runtime.Executor` | Cooperative, single-threaded, fair round-robin dispatch with lifecycle-owned timers. No callback preemption, worker pool or hard real-time guarantee. |

## Robot-specific decisions

### Keep the data plane local and bounded

Camera and perception data are freshness-first. A stale frame is usually less
useful than a dropped frame, so camera/perception topics should use shallow
queues and bounded age. Control commands must also carry an expiry and be
validated again at the controller/HAL boundary.

Messages are passed by reference inside the process. A frozen message wrapper
does not make a NumPy array immutable. The producer must keep a frame buffer
alive and unchanged while consumers may still reference it. The existing
single-slot shared-memory camera path is not a multi-reader lease protocol;
do not recycle that buffer across asynchronous consumers without an explicit
ownership/acknowledgement design.

### Keep control and safety outside general callback scheduling

The executor is for short orchestration callbacks, not for motor PID timing.
The current Arduino connection remains the only serial writer. The middleware
must not issue raw motor commands. The controller must continue validating
command freshness/range, and the firmware watchdog and independent E-stop stay
authoritative.

The Arduino Mega is kept behind the existing serial HAL. Adding DDS or
micro-ROS to this board is not assumed to be practical or necessary for this
project; it would be a separate hardware/firmware decision, not a prerequisite
for the Python middleware.

### Defer multithreading until measured

ROS 2 callback groups and multi-threaded executors provide concurrency, but
they also introduce scheduling and synchronization concerns. This runtime
currently dispatches callbacks on one owner thread. That is deliberate for the
first integration stage: it avoids races in City/Race state machines and
hardware lifecycle code.

Before introducing callback groups or worker threads, profile the actual Pi 4
workload and identify which operations need isolation. Heavy ML inference or
camera capture may move to a worker process, but the control/safety path must
not depend on a general-purpose Python worker pool.

### Use event-driven scheduling only with a measurable reason

ROS 2's Events Executor uses a ready-event queue rather than relying solely on
periodic polling. This can reduce idle polling overhead and make event order
more explicit. The current executor remains a cooperative polling dispatcher.
A future event-queue executor should preserve bounded memory, fair service,
timer coalescing, cancellation and deterministic ManualClock tests. It must not
be introduced as a performance claim without a repeatable benchmark.

## Required validation before connecting real robot nodes

1. Unit-test all message contracts, QoS compatibility, deadline/liveliness
   behavior, lifecycle rollback, parameter transactions, schema versions,
   transform interpolation, journal bounds and supervisor dependency failures.
2. Connect CameraNode to City/Race startup using the existing Camera instance or
   factory; preserve Picamera2 configuration, calibration, capture dimensions
   and resize behavior. Measure frame age, copy cost and dropped frames first.
3. Add perception adapters without rewriting lane/sign/traffic-light/crosswalk
   algorithms; compare outputs against the existing path.
4. Add City and Race behavior adapters separately; compare stop-hold,
   crosswalk, deadlock and maneuver ordering.
5. Keep the controller/Arduino and CARLA adapters separate and test that a
   simulator command can never reach physical serial transport.
6. On the actual Raspberry Pi, measure capture-to-perception age, p50/p95
   processing latency, control-loop jitter, dropped frames, CPU/memory use,
   reconnect behavior and safe command expiry.

No throughput or latency superiority over ROS 2 or the legacy runtime should
be claimed until these measurements are repeated under the same workload.
