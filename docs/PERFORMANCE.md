# Performance and Frame Freshness

## The rates are not the same

The runtime has several different rates and latencies:

- **Camera FPS:** measured frame-acquisition cadence (timestamped immediately after the blocking camera read returns), independent of calibration/resize time. The `in-process` backend still couples that read to the mode loop; the `process` backend captures independently.
- **Target processing FPS:** desired rate of complete perception/control cycles; default is 30 FPS when no value is saved, and an explicit `--target-fps` overrides the active mode JSON.
- **Measured loop FPS:** what the full runtime actually achieves after perception, control, I/O and waiting.
- **Stream display/update rate:** browser/network presentation, separate from the camera sensor and control loop.
- **Frame/result age:** how old a camera frame or detector result is when consumed.

A target is a requested scheduling rate, not a guarantee. A camera may deliver fewer frames than requested, and the loop may be slower than the camera or target when a synchronous stage is expensive. On Windows, the default USB FourCC request is MJPG to reduce USB bandwidth. OpenCV receives the requested FOURCC, dimensions and FPS as open-time parameters when the selected binding/backend supports them; otherwise the camera falls back to the legacy post-open setters. A successful setter or open call is not proof of negotiation: actual FOURCC, dimensions and driver-reported FPS are read back and logged, and the driver-native format is retained when the request is not negotiated.

## Performance diagnostics

Start with hardware actuation disabled:

```bash
python python/main.py --mode race --without-arduino --performance --target-fps 40
```

The performance collector in `python/utils/runtime_metrics.py` records bounded-window timings and summary statistics. Depending on the selected mode and enabled features, output includes loop/camera/perception/control/serial timing, lane and confidence evaluation, sign submission/inference/input age, camera handoff and frame age, rate-limit wait, AprilTag work, and optional Stream/object/traffic-light stages.

Compare p50/p95 stage latency, measured camera FPS, loop FPS, dropped/skipped frames and input age. The slowest average is not always the most important stage: a large p95 or an old input frame can indicate occasional stalls or a stale-result problem.

For physical City and Race vision, pass `--performance` to enable opt-in sub-stage timings inside the lane detector. The following bounded-window metrics are collected only while performance mode is enabled; normal runs do not call the stage clocks:

- `camera_read`: blocking Picamera2 `capture_array()` or OpenCV `VideoCapture.read()`.
- `camera_undistort`: camera calibration remap.
- `camera_resize`: camera output resizing.
- `camera_shared_publish_copy`: camera-worker copy into the reusable shared-memory slot (Process backend).
- `camera_wait`: parent waiting for a newer camera sequence (Process backend).
- `camera_handoff_copy`: copy from the shared-memory slot into parent-owned arrays (Process backend).
- `middleware_publish`: time to copy/admit the current camera frame into middleware topics.
- `middleware_aux_submit`: time to submit optional asynchronous detector requests for that frame.
- `middleware_wait`: time the mode waits for the matching LanePerception result, including worker execution and executor dispatch.
- `lane_bev`: cached perspective-warp application (matrix-cache lookup/build is included).
- `lane_debug_copy`: creation of the lane detector's debug image; recorded only on frames where that copy is requested.
- `lane_roi_setup`: ROI coordinate preparation, image views and trapezoid masks.
- `lane_preprocess`: both lane-side grayscale/edge/Hough pipelines.
- `lane_crosswalk`: City crosswalk detection and its optional color classification; recorded only when the crosswalk ROI contains a valid frame; absent in Race.
- `lane_select`: classical candidate scoring and midpoint selection.
- `lane_tracking`: recovery-ROI handling and the stateful lane-boundary tracker update.

These stages are nested within the existing `lane` timing and must not be added together as though they were disjoint. Compare their p50/p95 values across repeated runs with the same camera, image size, mode, detector and debug settings. A `lane_tracking` spike can include recovery detection, not just the tracker's state update.

The lane sub-stage timings describe the classical Hough path. They are not emitted when Race returns early through its ML lane detector or when City selects the separate `blsf-beta` detector; use the aggregate `lane` timer for those detector paths. A missing sub-stage or a metric with `count: 0` means that no samples were collected for that path (for example, no debug copy was requested or no valid crosswalk ROI was available), not that the stage took zero milliseconds.

Open Stream → Runtime & Performance and inspect `metrics.timing` in the runtime details. OpenCV startup logs also report the requested camera mode, the `VideoCapture` backend, whether each property setter was accepted, and the width/height/FPS/FourCC/buffer values reported back by the driver. These reported properties describe the driver's negotiated configuration; compare them with worker-measured capture cadence rather than treating the reported FPS as proof of delivered FPS. In camera-multiprocessing mode, read, undistortion and resize execute in the capture worker and remain included in the aggregate `camera` timing; fine-grained camera stage timers are currently emitted by the non-multiprocess path only.

City Stream is demand-driven and separate from the control cadence. When `--stream` is used without `--debug`, the CLI disables the inherited local DEBUG renderer so preview work stays on its low-priority background thread; `--debug` explicitly opts back into local debug visualization. The renderer publishes at 2 FPS by default, keeps a one-frame queue, and stops preparing overlays when the browser has not requested a frame for 2.5 seconds. The Stream settings control the browser refresh rate; the producer cap is `STREAM_PREVIEW_FPS` in `modes/city/config_city.py` (valid runtime range 1..8.3). Compare `debug_stream` (overlay/render work) with `stream_encode` (server-side JPEG encoding) before increasing the preview rate. A closed dashboard should contribute no recurring City preview-render work.

## Optional multiprocessing pipeline

Camera capture and sign inference use independent opt-in backends. Both Process implementations are experimental; the defaults remain camera `in-process` and sign `thread`. The City/Race umbrella flag `--process-pool` automatically selects both Process backends and additionally enables the auxiliary detector pool for enabled AprilTag, traffic-light and object detectors.

```bash
# Camera process only:
python python/main.py --mode race --without-arduino --performance --camera-execution process

# Sign process only:
python python/main.py --mode race --without-arduino --performance --sign-execution process

# Full process-perception topology (camera + sign + auxiliary detector pool):
python python/main.py --mode race --without-arduino --performance --process-pool

# Camera + sign processes without the auxiliary detector pool (legacy alias):
python python/main.py --mode race --without-arduino --performance --multiprocess
```

`--multiprocess-camera` selects camera isolation only. `--multiprocess` preserves the old combined camera+sign behavior. `--process-pool` is the recommended umbrella selector for camera, sign and configured auxiliary detector processes. The optional `python/runtime-execution.json` file is versioned independently from mode JSON; CLI selections override its values for the current run. See `python/runtime-execution.example.json` for the default v1 schema.

When selected, the camera child owns capture/calibration/resize and publishes raw/resized frames through a fixed shared-memory latest-frame slot. Bytes do not travel through a normal multiprocessing queue, and the parent skips obsolete sequence numbers rather than creating an unbounded backlog.

The mode runtime limits OpenCV's internal thread pool to `OPENCV_NUM_THREADS` (default 1) so the small lane-processing images do not oversubscribe the CPU alongside camera and ONNX workers. The value is configurable in the active mode configuration.

The sign process accepts ROI requests, performs inference and publishes results. There is at most one inference in flight and at most one waiting request; stale waiting work is replaced or skipped. The same `READ_SIGN_THRESHOLD` control-loop frame cadence applies to both thread and process backends in City and Race (an explicit safety `force_check` may submit immediately). The process worker still keeps one inference in flight and at most one waiting request; newer cadence-triggered submissions replace stale waiting work instead of creating a backlog. Detector confidence thresholds, area filters and mode safety checks remain separate and in force. The process backend defaults to one ONNX intra-op thread; raise it with `--sign-intra-op-threads N` only after benchmarking CPU contention on the target board.

Lane perception stays a serial worker; the middleware executor stays a single-dispatch-owner. Physical City and Race default to the `low-latency` middleware profile, which uses TopicBus event notifications to wake that same cooperative dispatcher instead of polling at a 10 ms interval. This removes avoidable result-delivery delay without running callbacks concurrently. Use `--middleware-profile balanced` (or `--middleware-executor cooperative`) to restore polling for comparison. The main mode thread retains mode decisions, STOP/phase handling, steering, speed decisions and Arduino I/O. These boundaries are deliberately not exposed as execution-backend settings.

## Four-way execution-backend benchmark

The benchmark runner compares camera and sign inference independently instead
of comparing only the historical combined `--multiprocess` alias. Run it on
the target Linux/Raspberry Pi device with the robot stationary and all other
programs that may own the camera stopped:

```bash
python python/tools/benchmark_multiprocessing.py \
  --mode race \
  --target-fps 30 \
  --warmup-seconds 10 \
  --duration-seconds 30 \
  --cooldown-seconds 5 \
  --rounds 2 \
  --sign-intra-op-threads 1
```

Every trial explicitly passes `--without-arduino`; the runner never opens the
Arduino serial connection or issues motor/steering commands. It still opens
the selected camera and runs the perception pipeline, so do not run it while
another application is using that camera. Select a mode configuration with
the traffic-sign detector enabled and a valid model. The runner parses the
central log format used by `utils.logging_setup`, and only marks a trial
complete when it has performance samples and both reported workers match the
requested backends: `camera_backend` with `camera_alive=True`, and
`sign_worker` with `sign_alive=True`. A missing status line, backend
mismatch or dead worker is reported as an unsuccessful trial rather than
silently counted as a valid comparison.

The default four variants are:

| Variant | Camera capture | Sign inference |
|---|---|---|
| Baseline | `in-process` | `thread` |
| Camera isolation | `process` | `thread` |
| Sign isolation | `in-process` | `process` |
| Both isolated | `process` | `process` |

With the default two rounds, each variant is measured twice (eight trials in
total). Variant order rotates and reverses between rounds. Each trial has a
warm-up interval, a measured interval and an optional cool-down before the next
trial. Use the same camera, resolution, target FPS, mode features, detector
model, debug options and sign ONNX thread budget across paired runs.

The JSON report includes the runtime's emitted performance timing fields
(including p50/p95/p99 where available), measured FPS and frame-age values,
plus process-tree CPU, aggregate RSS, aggregate PSS, process/thread counts,
startup-to-first-performance-log time, graceful shutdown duration and CPU
temperature. PSS is the more useful memory comparison when processes share
libraries or mapped pages; aggregate RSS can count shared pages more than
once. PSS is reported as unavailable if the operating system does not expose
it for every process in the trial. Raspberry Pi throttle flags are recorded
before and after the full run when `vcgencmd` is installed, and thermal-zone
temperature is recorded only when the host exposes it.

The tool writes a versioned JSON report under `output/` by default. A trial
with zero `performance_samples`, an inactive sign worker, or a non-zero exit
status should be investigated rather than treated as a successful comparison.
This harness measures process-level recovery only through graceful shutdown
timing; it does not inject camera/inference faults or measure automatic worker
recovery. Run separate, controlled fault/restart checks before drawing
lifecycle-reliability conclusions. It does not collect a direct per-thread CPU
profile or guarantee that temperature readings map to the CPU package on every
board.

## Profiling workflow

1. Use the same mode, camera backend/resolution, lane detector, target FPS, model, debug settings and run duration for baseline and candidate.
2. Use `--without-arduino` during initial comparisons so a benchmark does not actuate the robot.
3. Record measured camera FPS, loop FPS, stage p95 and frame/result age. Repeat runs; one short sample is not a stable benchmark.
4. Compare the multiprocessing path both with and without optional expensive stages (for example, AprilTag or dashboard visualization), changing only one variable at a time.
5. Test thread budgets on the actual target hardware. More worker threads can lower rather than increase throughput when camera, OpenCV and ONNX compete for the same CPU cores.
6. Re-test shutdown and restart paths after changing worker lifecycle code.

## Common bottlenecks

- **Camera delivery lower than requested:** check the backend's supported sensor mode and the camera's measured delivery rate.
- **High lane-processing latency:** inspect frame size, ROI geometry, detector choice and debug visualization.
- **Old sign results:** inspect inference duration and `sign_input_age`; fewer stale jobs are more useful than a large backlog of queued images.
- **High CPU contention:** compare worker thread counts, OpenCV threads and enabled visualizations.
- **Dashboard overhead:** compare with `--stream` disabled; request access logs are off by default and should be enabled only while troubleshooting HTTP polling.
- **AprilTag latency:** the current AprilTag stage may run synchronously in the mode loop; measure it separately before assuming sign multiprocessing isolates all perception work.

Do not infer safety from FPS alone. Frame freshness, false detections, camera geometry, steering correctness and actual stopping behavior require separate validation.
