# Middleware Implementation Notes

## Purpose

This document records the three capabilities added after the middleware foundation audit. The designs were checked against working robotics and observability implementations, then adapted to the repository's process-local Python runtime.

These additions do not convert the foundation into ROS 2, DDS, a hard real-time scheduler, or a motor driver. City/Race control-loop orchestration, `RobotController`, and `ArduinoConnection` remain in their existing ownership layers; selected mode behaviors now live in focused mixins.

## Research basis

| External implementation | Observed engineering principle | Python adaptation |
|---|---|---|
| [ros2_control joint limiting](https://github.com/ros-controls/ros2_control/blob/master/hardware_interface/doc/joint_limiting.rst) | Physical command limits are configured at the hardware interface and enforced before actuator writes. | Mandatory `MotionCommandLimits`; no guessed hardware limits and no silent clamping. |
| [iceoryx shared-memory communication](https://github.com/eclipse-iceoryx/iceoryx/blob/main/doc/shared-memory-communication.md) | A sample is returned to its owner only after every consumer has finished with it. | Reference-counted `FrameLease`, one reference per queue/history/delivery, and explicit consumer retention. |
| [rclcpp loaned messages](https://github.com/ros2/rclcpp/blob/rolling/rclcpp/include/rclcpp/publisher.hpp) | Loaned-message lifetime belongs to the publisher/middleware contract, not just the immutability of a wrapper. | `ImageFrame.retain()` plus queue-managed release; this remains in-process and is not DDS loaning. |
| [OpenTelemetry metrics cardinality](https://opentelemetry.io/docs/concepts/signals/metrics/) | Unbounded attribute sets can produce unbounded metric series and memory consumption. | Fixed metric names, a configurable series limit, bounded sample windows, and dropped-measurement accounting. |
| [ROS diagnostic_updater](https://github.com/ros/diagnostics) | Runtime diagnostics are snapshots produced separately from the control decision path. | The existing graph snapshot now includes metrics automatically; no exporter or aggregator is added yet. |

## 1. Runtime metrics

A single `Metrics` object is owned by `MiddlewareContext` and injected into the local data path:

- TopicBus: published/matched/accepted samples, drops, backpressure, callback errors and duration, queue high-water mark, publisher/subscriber deadline and liveliness events.
- Executor and timers: spin count and duration, dispatched callbacks, errors, timer duration, missed periods and fired callbacks.
- Services and actions: call/handler duration/errors/deadline, goal submissions/steps/outcomes and active-goal gauge.
- Camera adapter: frames, copied/published bytes, capture age, skipped frames and capture errors.

`Metrics.snapshot()` keeps the existing `counters` and `samples_ns` fields and adds `gauges`, `summaries_ns`, the current sample window, series count, maximum series and `dropped_measurements`. Timing summaries use nearest-rank percentiles. The collector does not accept arbitrary per-topic or per-node labels from callbacks; stable names keep cardinality bounded.

Diagnostics use `try_increment`, `try_observe_ns` and `try_set_gauge`. If a series limit is reached or a measurement is malformed, the sample is dropped and counted. A diagnostics failure must never reject a topic message or interrupt a service/action callback.

Read a live snapshot:

```python
snapshot = context.graph()["metrics"]
print(snapshot["counters"])
print(snapshot["summaries_ns"].get("executor.spin_duration_ns"))
```

This is an in-process snapshot API. A Prometheus/OpenTelemetry exporter, histogram temporality, resource attributes and remote collector are not implemented.

## 2. Motion command safety gate

`MotionCommand` now carries an explicit boolean `is_stop` marker. The new `MotionCommandValidator` is a pure, side-effect-free decision boundary.

Construction requires:
- hardware-profile steering, target-speed and brake ranges;
- the configured stop speed and minimum braking value;
- maximum command validity, command source-age and safety-snapshot-age windows;
- an allowlist of command-producing node identities and an explicit runtime mode.

Before accepting motion, validation checks the safety snapshot's own timestamp
and expiry first, then the message header, producer timestamp, command expiry,
source allowlist, registered producer epoch, strictly increasing per-source
sequence, runtime mode, actuator readiness, configured physical ranges, and the
armed/motion-inhibit/E-stop state. A stale or future safety snapshot is rejected.
Out-of-range commands are rejected; they are never clamped.

A STOP can pass through motion inhibit only when the caller explicitly marks `is_stop=True`, target speed equals the configured stop target, and brake meets the configured minimum. Actuator readiness is still mandatory. The validator does not unlock an MCU latch, clear an E-stop, arm the robot, or send a command.

Example wiring at a future pre-actuation boundary:

```python
limits = MotionCommandLimits(
    steering_min=profile.steering_min,
    steering_max=profile.steering_max,
    target_speed_min=profile.speed_min,
    target_speed_max=profile.speed_max,
    brake_min=profile.brake_min,
    brake_max=profile.brake_max,
    stop_target_speed=profile.stop_speed,
    minimum_stop_brake=profile.stop_brake,
    max_validity_ns=profile.command_ttl_ns,
    max_source_age_ns=profile.max_command_age_ns,
    max_safety_state_age_ns=profile.max_safety_state_age_ns,
)
validator = MotionCommandValidator(
    limits,
    allowed_sources=("/city/controller", "/race/controller"),
    mode="physical",
)
validator.register_source_epoch("/city/controller", handshake.source_epoch)

safety_state = CommandSafetyState(
    mode="physical",
    timestamp_ns=context.clock.now_ns(),
    valid_until_ns=context.clock.now_ns() + profile.max_safety_state_age_ns,
    armed=controller.is_armed(),
    motion_inhibited=controller.motion_inhibited,
    emergency_stop_latched=controller.emergency_stop_latched,
    actuator_ready=controller.actuator_ready,
)
decision = validator.validate(
    command, safety_state, now_ns=context.clock.now_ns()
)
```

The example shows the contract only. The current repository does not expose all these profile/controller properties through this API, and this branch does not connect the validator to the physical control path. Do not copy guessed values into a hardware profile. Before integration, derive ranges and state from the selected servo/motor/firmware profile, add a single audited adapter, and test the actual controller plus firmware handshake. The Arduino connection must remain the only serial writer. Simulation and physical commands must retain separate adapters.

## 3. Reference-counted frame ownership

Copy mode remains the default and is the recommended migration setting.

When `copy_payload=False`, the caller must supply `on_buffer_released`. The adapter publishes a read-only NumPy view, but read-only flags alone do not prevent the original producer from mutating the underlying memory. Instead, the adapter creates a `FrameLease` with one producer reference.

Each successful subscriber queue admission takes one reference. A transient-local publisher history takes another. When a queue message is taken, its reference follows the delivery object and is released automatically when `Subscription.dispatch_one()` completes. A callback that must retain pixels after returning does this explicitly:

```python
def on_frame(frame):
    retained = frame.retain()
    worker_queue.put(retained)

# The consumer that owns the retained handle releases it after processing.
def worker(retained):
    try:
        process(retained.data)
    finally:
        retained.release()
```

The producer's `on_buffer_released(original_input)` callback runs only after the producer, every queued/delivered consumer and every transient-local history entry have released their references. The callback receives the original input object, not just the read-only view stored in `ImageFrame`.

**Release callback contract:** final release is synchronous. The callback must be fast, non-blocking and must not call back into TopicBus, Node lifecycle, or other middleware APIs. Its job is only to return the buffer/token to a thread-safe pool. If a pool operation may block, enqueue a return token to the pool's own non-blocking handoff queue. Do not reuse the buffer until this callback occurs.

`Subscription.take()` is a lower-level ownership transfer: a caller that takes a leased frame directly must call `frame.release()` or retain it and release the handle. Normal executor callback dispatch does this automatically. A callback that retains but never releases intentionally keeps the buffer leased; pool capacity must therefore be bounded and monitored.

This is process-local reference ownership, not a cross-process shared-memory protocol. It does not replace an inter-process sequence/slot protocol, and it does not guarantee real-time scheduling.

## Tests

Run from the repository root:

```bash
PYTHONPATH=python python -m unittest discover -s python/test -p 'test_unit_middleware.py' -v
PYTHONPATH=python python -m unittest discover -s python/test -p 'test_middleware_*.py' -v
```

The first command includes end-to-end instrumentation checks. The second includes command-limit, sequence/epoch, STOP/inhibit, lease lifecycle, queue overflow, expiry, transient-local ownership and camera adapter tests. CI runs both groups separately.

## Deliberate non-goals

No controller, City/Race behavior, serial protocol, Arduino firmware, E-stop, motor limit, camera calibration or sensor rate was changed. The validator is not wired to actuation. There is no metrics exporter, process transport, zero-copy cross-process slot protocol, hard real-time claim or automatic physical recovery. Those require separate hardware-aware design and validation.


## Physical camera-to-lane integration

Physical City and Race now publish valid frames from their existing capture
loops to the camera image topics. A `LanePerceptionNode` invokes the same
stateful lane processor and publishes a typed observation; the mode consumes
the matching sequence synchronously before continuing its existing decision
cycle. This changes the image/result transport boundary, not the detector
algorithm, behavior policy, motor command path, or Arduino protocol.

The node uses safe owned copies and a writable processing copy. Its latency,
copy volume, CPU and memory overhead still need measurement on the target
Raspberry Pi. AprilTag, traffic-light and object detection now have independent Nodes and
typed request/result topics; sign inference uses a topic facade around its
existing asynchronous/process worker. Crosswalk confirmation, STOP policy,
Race gates, Stream, controller/PID and hardware transport remain in the mode
or hardware layers.


## Independent detector adapters

The physical graph now separates AprilTag, Traffic Light, Object and Sign
inference from the City/Race call sites. AprilTag, Traffic Light and Object
are synchronous request/result Nodes on the shared cooperative executor,
dispatched by one managed ExecutorRunner in physical City/Race. Clients wait
with bounded timeouts and cancel pending work during deactivation or shutdown.
AprilTag and traffic-light debug images stay in local request-sequence
handoffs. ObjectDetectionNode consumes and discards the full binary mask
inside its own boundary and publishes only the detection percentage and
localized component; Race retains the existing full-frame ROI translation and
lane-relation/planning logic.

SignDetectionNode is deliberately a different adapter: it forwards typed
submit/poll/pause/resume commands to the already-existing AsyncSignDetector
or ProcessSignDetector worker and publishes typed completion observations.
The worker still owns its bounded latest-frame queue, optional shared-memory
transport and lifecycle; the robot runtime remains responsible for closing it.

This vertical slice changes detector transport/ownership boundaries, not the
City/Race interpretation policies. GreenConfirmationWindow, StopSignHold,
RaceStartGate, RaceFinishState, adaptive obstacle planning, PID, Arduino and
firmware remain outside the detector Nodes. The synchronous Nodes do not
create parallel inference workers, and hardware performance still needs to
be measured on the target Raspberry Pi.


### Crosswalk extraction boundary

The `LanePerception` message carries City crosswalk classification, color
and geometry metadata. The line-extraction algorithm itself remains in the
City lane processor because it consumes the same perspective-transformed
frame and configured crosswalk ROI used by that processor and contributes
geometry to the existing debug overlay. A second independent image subscriber
would need a sequence-matched transformed-frame handoff to avoid duplicating
or drifting that geometry. Green confirmation, dwell timing and crossing
permission remain City behavior policy in `modes/city/behaviors/crosswalk.py`; image processing remains in the City processor because it depends on transformed-frame geometry. A separate Crosswalk Node still requires an explicit sequence-matched transformed-frame handoff.


## Current integration status

The topic implementation is separated into publisher, subscription, and topic
bus modules with compatibility re-exports. Physical image, lane, and detector
endpoints declare registered version `1.0` schemas. Those schemas declare same-version compatibility only.
Node lifecycle methods are
serialized across concurrent transitions without holding the transition
condition lock while hooks or endpoint drains execute. City crosswalk, inhibited diagnostics and Stream rendering, and Race
start-gate/obstacle, inhibited diagnostics and Stream rendering now live in
mode-specific mixins. Controller steering, actuation, safety and status parsing
are separated into mixins behind the existing RobotController facade.

The physical graph publishes typed Arduino telemetry by sampling the existing
connection buffer; it does not add a serial reader/writer or feed control. A
read-only runtime-state adapter publishes typed odometry snapshots from the
mode-owned `EncoderOdometry.snapshot()` and safety snapshots from the existing
controller/connection state. It never ingests encoder records or changes the
motion inhibit, STOP acknowledgement, or firmware state. The Stream API exposes `/api/middleware/graph` under the existing
authentication guard. It returns a bounded, read-only view and journal counters
rather than journal event payloads, and includes the latest parsed hardware
status without image/tensor data. Motion-command integration remains outside
middleware because the command contract has no safe exact mapping to the
firmware grammar.
