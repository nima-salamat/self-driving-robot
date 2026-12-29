# Camera-to-Middleware Adapter

## Why this boundary exists

The physical integration keeps camera ownership in the existing City/Race
runtime and does not rewrite the Picamera2/OpenCV capture pipeline. The selected
mode remains responsible for camera setup, calibration, undistortion, resizing,
and capture cadence. Each valid capture is published into the middleware at
the existing capture handoff; lane detection then consumes the matching result
from a typed perception topic.

`middleware.adapters.CameraFramePublisher` creates two typed publishers on a
lifecycle-managed Node:

- `image_raw`
- `image_resized`

Relative names are resolved through the node namespace and remapping rules.
The adapter stamps each pair with one monotonic timestamp, one sequence number,
the node's fully qualified name, and a producer epoch.

## Ownership and shared memory

The default `copy_payload=True` makes an owned contiguous NumPy copy and marks
it read-only before publication. This is important because the optional
multiprocess camera path currently exposes views into a reusable shared-memory
latest-frame slot. Publishing those views directly would allow the capture
worker to overwrite a frame while a subscriber is still processing it.

The no-copy mode is an explicit performance escape hatch. The in-process
middleware now provides reference-counted FrameLease ownership and an
on_buffer_released callback: the producer must not mutate or recycle the
original buffer until the final lease is released. This lease is process-local;
it cannot protect a reusable shared-memory slot from a separate capture
process. Therefore the physical City/Race bridge continues to use copy mode
with the current multiprocess camera backend.

## Integration example

The adapter does not open or close the camera. The existing mode remains the
camera owner:

```python
from middleware.adapters import CameraFramePublisher

camera_node = runtime.create_node("camera", namespace="/sensors")
camera_frames = CameraFramePublisher(camera_node)

camera_node.configure()
camera_node.activate()

# Inside the existing City/Race capture loop:
raw, resized = robot.camera.capture_frame(with_resize=True)
if robot.camera.last_capture_valid and raw is not None:
    camera_frames.publish_capture(raw, resized)
```

Subscribers should use `SENSOR_LATEST` for camera streams so that a delayed
consumer does not accumulate an old-frame backlog. A consumer that needs to
modify pixels must copy the read-only payload before processing.

## Choosing the capture owner

There are two supported integration patterns. They are alternatives for a
given physical camera, not two components to run against the same device at
the same time.

### A. Keep the existing City/Race capture loop

Use `CameraFramePublisher` when the legacy loop must remain the only caller
of `Camera.capture_frame()`. It publishes the frames already captured by that
loop and does not create a worker thread:

```python
from middleware import MiddlewareContext
from middleware.adapters import CameraFramePublisher

runtime = MiddlewareContext()
camera_node = runtime.create_node("camera", namespace="/sensors")
frames = CameraFramePublisher(camera_node)
camera_node.configure()
camera_node.activate()

# Existing mode loop remains the sole camera reader:
raw, resized = robot.camera.capture_frame(with_resize=True)
if robot.camera.last_capture_valid and raw is not None:
    frames.publish_capture(raw, resized)
runtime.executor.spin_once(max_callbacks=16)
```

This is the bridge currently used by physical City/Race: the mode retains
ownership of the Camera and the stateful VisionProcessor instance, while the
middleware dispatches lane processing and returns its typed result through
topics before the same control cycle continues.

### B. Let `CameraNode` own capture

Use `CameraNode` only when migrating a mode away from direct calls to
`capture_frame()`. It starts one dedicated capture I/O thread, publishes
raw/resized frames, rejects invalid or repeated shared-memory frames, and
reports a heartbeat only after a fresh frame is published.

```python
from middleware import MiddlewareContext
from middleware.adapters import CameraNode

runtime = MiddlewareContext()
camera_node = runtime.create_node(
    "camera",
    namespace="/sensors",
    node_class=CameraNode,
    node_options={"camera": existing_camera, "owns_camera": False},
)
camera_node.configure()
camera_node.activate()

# Do not call existing_camera.capture_frame() from the old mode loop here.
# The runtime executor dispatches subscriber callbacks separately.
runtime.executor.spin_once(max_callbacks=16)
```

When an existing camera object is injected, `owns_camera=False` leaves
`release()` to its original owner. A `camera_factory` can be supplied instead
when the node should construct and own the camera. Deactivation stops and joins
the capture thread; cleanup releases an owned camera and closes its publishers.
The node can be configured again after cleanup.

**Do not run CameraNode and the City/Race capture loop against the same
camera object concurrently.** They would compete for frames and alter capture
cadence. The current physical integration deliberately uses the existing
capture loop plus CameraFramePublisher; CameraNode remains an alternative for
a future runtime that explicitly transfers camera ownership to the node.

## Deliberately not changed

This adapter does not:

- initialize Picamera2 or OpenCV;
- change capture dimensions, requested FPS, calibration, undistortion, or
  resizing;
- create a camera worker thread or process;
- take ownership of `Camera.release()`;
- route any data to the Arduino or alter City/Race control decisions.

The physical City/Race runtime now uses this bridge for lane perception. This
is a deliberately narrow migration: City/Race still own the camera and their
existing decision/control loops. The added owned copies must be benchmarked on
the target Raspberry Pi (capture-to-perception age, copy time/bytes, FPS, CPU,
and memory) before attempting zero-copy or moving callbacks to worker processes.


## Current physical City/Race detector graph

At the start of each physical mode's \`run()\`, the runtime creates a
\`PhysicalPerceptionPipeline\`. It composes independent Nodes for lane
perception, AprilTag, traffic light, object detection, and the sign-worker
topic facade. City/Race retain the original Camera and all behavior/control
ownership.

| Node | Topics | Contract and execution |
|---|---|---|
| \`/sensors/camera\` | \`/sensors/camera/image_raw\`, \`/sensors/camera/image_resized\` | Publishes the valid capture when the mode requests lane detection. It does not own or capture from the Camera. |
| \`/perception/{city\|race}/lane_detector\` | \`/sensors/camera/image_resized\` → \`/perception/{city\|race}/lane\` | Runs the same stateful \`VisionProcessor\` instance and returns a typed \`LanePerception\`. |
| \`/perception/apriltag/detector\` | \`/perception/apriltag/requests\` → \`/perception/apriltag/observations\` | Runs the existing AprilTag detector synchronously and returns tag IDs, geometry and coordinate. Debug pixels stay in a per-request local handoff. |
| \`/perception/traffic_light/detector\` | \`/perception/traffic_light/requests\` → \`/perception/traffic_light/observations\` | Returns RED/GREEN/UNKNOWN plus bounded ROI/evidence metadata. |
| \`/perception/object/detector\` | \`/perception/object/requests\` → \`/perception/object/observations\` | Keeps the binary mask inside the detector Node and publishes compact percentage/component geometry. |
| \`/perception/sign/detector\` | \`/perception/sign/requests\` → \`/perception/sign/observations\` | Wraps the existing bounded AsyncSignDetector or ProcessSignDetector worker. Latest-frame replacement, max-age checks and phase/ operator pause gates remain in that worker. |

The image-to-lane path remains synchronous at the original call site:
\`_detect_lane()\` publishes an accepted capture as a raw/resized pair, then
waits with a bounded timeout for the matching sequence before the same control
cycle proceeds. One managed Runner dispatches callbacks while the mode waits.
The same VisionProcessor object and its state are reused. Captures the mode
skips for lane processing are not sent to the lane node.

AprilTag, Traffic Light and Object clients likewise publish a request and
wait with a bounded timeout for the corresponding response. Their detector
callbacks run on the Runner's cooperative executor thread; the new Nodes
define ownership and message boundaries, not parallel CPU execution. Pending
requests are cancelled during mode deactivation and shutdown. The AprilTag debug canvas
is returned through a small local sequence-keyed handoff rather than embedded
in the result message. Object masks never leave the detector Node; Race receives
the localized component with mutable ROI-local pixel coordinates so its
existing full-frame translation and lane-relation logic remains unchanged.

Sign inference is deliberately different: its existing worker remains
asynchronous (thread or process according to the existing configuration).
The Node translates submit/poll/pause/resume commands and completed results
through typed topics. The original worker still owns its bounded queue/shared
memory and remains responsible for model execution. The robot runtime retains
worker shutdown ownership.

City's crosswalk *classification* is currently a typed part of the
`LanePerception` result (`crosswalk`, `crosswalk_color`,
`crosswalk_geometry`), not a separate Node yet. The existing algorithm shares
the lane processor's perspective-transformed frame and configured `CW_*` ROI,
and its Hough/LSD line geometry is also used by the legacy debug overlay.
Duplicating that preprocessing in a second subscriber would risk different
frame geometry and mismatched observations. A standalone Crosswalk Node is
therefore deliberately deferred until the shared transformed-frame handoff and
debug geometry can be split without changing detector behavior. Green-window
confirmation, dwell timing and crossing/maneuver permission remain City policy.

Traffic-light green-window confirmation, STOP-hold state, AprilTag/sign
interpretation, City crosswalk maneuver policy, Race start/finish gates,
adaptive-obstacle planning, stream rendering, PID/controller, Arduino serial
transport and firmware remain in their existing mode/control paths. This
migration changes detector boundaries and result transport; it does not merge
City/Race state machines or change actuator commands.

All synchronous detector calls are matched by request sequence. A detector
exception or absent matching result raises instead of silently reusing a stale
response. The graph is process-local; only the legacy sign worker may use its
existing optional child process. The middleware itself does not provide DDS,
network communication or hard real-time scheduling.

Copy mode is intentional. The camera publisher owns immutable frame snapshots,
and the lane processor receives a writable working copy. These costs, along
with capture-to-result age, FPS, CPU and memory, must be benchmarked on the
target Raspberry Pi before any zero-copy or additional worker-thread change.


## Versioned topic contracts

The physical `MiddlewareContext` registers and binds schema version `1.0` to
`ImageFrame`, `LanePerception`, `ImageDetectionRequest`, and the implemented
AprilTag, traffic-light, object, and sign messages. The camera adapter declares
`sensor.image_frame` on both image topics. Schemas document pixel units and
`camera_optical_frame` semantics; they do not perform type inference, unit
conversion, or payload serialization.


The same physical graph may include `ArduinoTelemetryNode`. It samples only the
existing `ArduinoConnection.telemetry_records()` buffer and publishes a fresh
record as best-effort typed telemetry. The connection's original reader thread
remains the only serial reader; the middleware node does not send commands or
update odometry state. A separate runtime-state node publishes best-effort
odometry and safety snapshots by reading `EncoderOdometry.snapshot()` and the
controller/connection state. The cooperative executor means these are
diagnostic topics, not an independent watchdog.
