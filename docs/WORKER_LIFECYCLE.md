# Worker Lifecycle Registry

## Purpose

The Worker Registry is a **read-only diagnostic index** for runtime workers.
It gives the Stream dashboard and middleware health snapshot a consistent
view of workers that are still owned by their existing runtime components.

The registry does not create, start, stop, join, restart, terminate, or replace
workers. It invokes only snapshot providers. A provider failure is reported
for that worker as `unknown` and does not prevent other workers from being
reported.

## Registered runtime components

| Registry name | Component owner | Backend | Queue / scheduling policy |
|---|---|---|---|
| `camera_capture` | Physical City/Race mode | In-process mode loop or camera child process | Mode loop or shared-memory latest frame |
| `lane_perception` | `LanePerceptionNode` / `WorkerManager` | Thread | One-slot latest-only mailbox |
| `sign_inference` | Existing sign detector behind `SignDetectionNode` | Thread or process | Latest-only request handoff |
| `apriltag_detector` | `AprilTagDetectionNode` | Thread | Bounded FIFO, capacity 8 |
| `traffic_light_detector` | `TrafficLightDetectionNode` | Thread | Bounded FIFO, capacity 8 |
| `object_detector` | `ObjectDetectionNode` | Thread | Bounded FIFO, capacity 8 |
| `middleware_executor` | `MiddlewareContext` / `ExecutorRunner` | One thread | Cooperative sequential dispatch |
| `stream_renderer` | City Stream preview runtime | Thread when enabled | Latest-only preview queue |

The optional detector entries exist only when their corresponding detector is
configured. The City preview renderer is reported as `not_started` when the
mode does not create it.

## Lifecycle and queue contracts

The registry reports state; it is not a lifecycle state machine. Existing
component lifecycle hooks remain authoritative:

- `WorkerManager` owns the Lane worker thread and its bounded shutdown.
- The sign detector owns its existing thread or spawn-based process.
- Synchronous auxiliary detectors own their current FIFO queues and worker
  threads. Their request/rejection behavior is unchanged.
- `ExecutorRunner` remains the single cooperative dispatcher for the local
  Middleware context.
- Physical City/Race modes retain camera capture, control-loop sequencing and
  cleanup ownership. City alone creates the preview renderer.

Queue policies are intentionally visible because they are not interchangeable.
Latest-only queues may replace stale sensor/preview samples. The auxiliary
detector request queues are bounded FIFO and preserve their existing order and
capacity. The registry does not introduce a global executor, process pool,
extra queue, or cross-process middleware transport.

The mode/main process remains the sole owner of PID and motion decisions,
STOP sequencing, steering commands, and Arduino serial communication. These
safety-critical responsibilities are not registered as background workers.

## Snapshot schema

The top-level snapshot contains:

- `schema_version`: registry schema version (currently 1).
- `worker_count`: number of registered providers.
- `workers`: stable, name-sorted entries.

Each entry contains a stable `name`, descriptive `component`, `backend`,
`owner`, `queue_policy`, `critical` flag, normalized `state`, `available`
flag, and a bounded JSON-compatible `details` snapshot.

Recognized normalized states include `running`, `paused`, `stopping`,
`stopped`, `not_started`, `not_attached`, `not_initialized`,
`disabled`, `unavailable`, `unknown`, and `error`. A missing or
unreadable worker is not automatically considered a failure. A failed
snapshot provider is represented by `state: unknown` with
`details.snapshot_error`; other providers continue to be sampled.

Providers are called outside the registry lock. Snapshot values are copied
and bounded before they are returned so diagnostics do not expose mutable
internal data structures or unbounded error payloads.

## Stream and middleware integration

The registry snapshot is included in:

- `GET /api/runtime-execution` as `worker_registry`, alongside the existing
  `workers.camera_capture` and `workers.sign_inference` compatibility fields.
- `PhysicalPerceptionPipeline.input_health()` as `worker_registry`.

The Runtime & Execution settings panel renders registry entries dynamically.
It uses text nodes for diagnostic values and keeps motion control and Arduino
serial ownership as fixed main-process responsibilities.

This endpoint is diagnostic. Saving backend selection remains a next-start
operation; it never hot-swaps active workers.

## Verification boundary

Unit and integration tests use deterministic fakes and do not move the robot,
open a physical camera, or write to Arduino serial. Raspberry Pi performance
comparisons must be measured separately on the target device, with the
four-way camera/sign backend matrix and latency, frame age, queue, CPU and
memory metrics described in [Performance](PERFORMANCE.md). A registry snapshot
is not a performance benchmark or proof of hardware health.
