# Camera-to-Middleware Adapter

## Why this boundary exists

The first hardware integration should not move camera ownership into a new
thread or rewrite the Picamera2/OpenCV capture pipeline. City and Race currently
own camera setup, calibration, undistortion, resizing, and capture cadence.
The middleware adapter therefore accepts frames that the existing capture loop
has already produced.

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

The no-copy mode is an explicit performance escape hatch. It is safe only when
the caller guarantees the backing memory will not be mutated or recycled until
all subscribers have finished with the frame. The middleware does not yet
provide a buffer lease/acknowledgement protocol, so no-copy mode must not be
used with a reusable shared-memory slot.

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

This is the preferred bridge while the current City/Race loops still own
capture and processing.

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

**Do not run CameraNode and the old City/Race capture loop against the same
camera object concurrently.** They would compete for frames and alter the
capture cadence. The existing modes have not yet been migrated to either
pattern by default; the adapters are opt-in building blocks.

## Deliberately not changed

This adapter does not:

- initialize Picamera2 or OpenCV;
- change capture dimensions, requested FPS, calibration, undistortion, or
  resizing;
- create a camera worker thread or process;
- take ownership of `Camera.release()`;
- route any data to the Arduino or alter City/Race control decisions.

The adapter is a tested bridge, not yet a wholesale migration of City/Race.
The next integration step is to add the adapter at the single shared capture
handoff in the physical mode runtime and compare frame age, copy cost, FPS,
and existing mode outputs before enabling middleware subscribers by default.
