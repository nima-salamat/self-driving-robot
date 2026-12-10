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


## Current City/Race camera-to-lane path

At the start of each physical mode's `run()`, the runtime creates a
`PhysicalPerceptionPipeline`. It builds three lifecycle-managed nodes:

- `/sensors/camera`: owns publishers for
  `/sensors/camera/image_raw` and
  `/sensors/camera/image_resized`. It does not own or capture from the camera.
- `/perception/city/lane_detector` or
  `/perception/race/lane_detector`: subscribes to the resized image and runs
  the exact existing stateful `VisionProcessor` instance.
- `/modes/city/runtime` or `/modes/race/runtime`: subscribes to the
  corresponding `LanePerception` result topic.

The data path is:

```text
Existing Camera.capture_frame()
       |
       +-- /sensors/camera/image_raw
       |
       +-- /sensors/camera/image_resized
                    |
             LanePerceptionNode
             (existing VisionProcessor)
                    |
       /perception/{city|race}/lane
                    |
       Same City/Race control cycle
```

The mode still calls capture from its original control loop through
`_capture_camera_frame()`. At the original lane-detection call site,
`_detect_lane()` publishes/consumes through the middleware and spins the
cooperative executor synchronously. The result sequence must match the capture
receipt. The debug canvas is kept out of the topic payload and paired locally
with that exact sequence.

The lane processor gets a writable copy of the immutable camera message. This
avoids letting legacy OpenCV processing mutate an image payload that may be
shared with other subscribers, but introduces a measurable copy cost. The
executor callback runs on the control-loop thread: this boundary is a real
Node/Topic contract, not parallel inference or a separate OS process.

The topic result preserves scalar/nested metadata and bounded small NumPy
geometry (including Race's `lane_segments_px`). Large arrays and debug images
are excluded from the serialized perception details; debug images are carried
only in the local per-sequence handoff.

Traffic-sign inference, AprilTags, traffic lights, object detection, City/Race
behavior policies, Stream, PID/controller, Arduino serial transport, and
firmware are not migrated by this vertical slice. A perception exception or
missing matching result raises into the existing physical-mode failure path;
the runtime never substitutes an older perception result.
