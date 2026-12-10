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
