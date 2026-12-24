# Runtime and Middleware Roadmap

> Audit snapshot: 2026-12-24  
> Reviewed branch: `feat/robot-middleware-foundation`  
> Reviewed HEAD: `1d787f6eee613d9c00e7ee47ef3758ef055df953`

This is a source-based engineering review of the current implementation, not a
claim that the Raspberry Pi runtime or physical robot has been validated.
Source code, tests and the current CI run were checked at the commit above.
The roadmap prioritizes reliability and measurable value over adding more
middleware abstractions.

## Executive assessment

The project has moved beyond a simple thread-per-detector design. It now has a
versioned middleware contract, bounded queues, latest-frame backpressure,
freshness-aware perception, an explicit control/Arduino ownership boundary,
separate camera and sign execution backends, diagnostics, and a four-way
benchmark harness.

The next bottleneck is no longer the absence of another generic executor. It
is the gap between **observing worker health** and **making a consistent,
safe decision when a worker stops making progress**. A second major gap is
experimental validity: the runtime needs repeatable measurements on the
target Raspberry Pi, and the traffic-sign trainer needs stronger dataset
separation before its held-out score can be treated as representative.

The Worker Registry added in this branch is correctly diagnostic-only. It
does not yet consolidate lifecycle ownership. That distinction should remain
explicit in future design work.

## What is already in a good place

- **Safety ownership is explicit.** City/Race mode code retains PID and motion
  decisions, STOP sequencing, steering/speed decisions, and Arduino serial
  ownership. No new worker pool or hot-swap path was added.
- **Sensor backpressure is bounded.** Lane uses a one-slot latest-frame
  mailbox; sign inference uses a bounded latest-request path; optional
  synchronous detector adapters retain their bounded FIFO semantics.
- **Backend selection is independent.** Camera capture and sign inference can
  be selected separately, with safe defaults and simulator restrictions.
- **The runtime distinguishes execution from input freshness.** A live thread
  is not treated as proof that camera frames or perception results are fresh.
- **Shutdown behavior is visible.** The lane manager and process sign detector
  report bounded shutdown failures rather than silently spawning duplicates
  or releasing IPC resources while a child may still be alive.
- **The sign dataset workspace has useful safeguards.** It defaults to
  loopback, requires explicit opt-in for remote binding, retains the exact
  frame shown to the browser, bounds pinned/served frame retention, validates
  crop coordinates, and stores sample metadata beside the crop.

## Gaps observed in the current source

### 1. Worker diagnostics are not a unified lifecycle manager

`WorkerRegistry` provides a stable read-only snapshot, but the workers still
have different lifecycle owners and APIs:

- Lane uses `WorkerManager`.
- AprilTag, traffic-light and object detector adapters own their own thread
  start/stop and bounded FIFO queues.
- Sign inference delegates to `AsyncSignDetector` or
  `ProcessSignDetector`.
- The camera Process is owned by the physical camera adapter/runtime.
- The City preview renderer is a mode-owned thread.
- `ExecutorRunner` owns the cooperative middleware dispatcher.

The registry's `critical` flag is metadata; it does not itself trigger
supervision or safety behavior. A registry snapshot is therefore not proof
that a worker is making progress, nor does the registry provide a common
start/stop/recover contract.

**Consequence:** lifecycle bugs and shutdown semantics can still differ by
component. Consolidation should standardize the contract and reporting first,
then delegate to the existing owners. It should not force all workers into a
single thread/process manager or erase their different queue semantics.

### 2. Health policy is less complete than health reporting

The current runtime exposes liveness, lane input/result age, some detector
queue/error data, and worker status. It does not yet apply one explicit
per-component health policy to all worker types.

The remaining policy questions include:

- How old may a camera frame, lane result or sign result be before it becomes
  unusable?
- Which counters indicate a worker is alive but stalled?
- When is a missing sign worker a degraded optional feature, and when does
  the active mode require a safe stop because sign-based safety behavior is
  part of that run?
- Which faults should deactivate a middleware dependency subtree, and which
  should only produce a warning?
- What operator-visible recovery is permitted after a worker fault?

Only the required lane-perception Node currently has the critical heartbeat
policy in the physical pipeline. The camera child and sign child are exposed
in diagnostics but are not given the same worker-level watchdog contract.
The middleware supervisor checks health while its executor is making
progress; it cannot supervise a blocked executor from inside that same
executor thread.

**Consequence:** the next stage should define mode-aware health policy and
fault propagation. It must keep STOP and the final actuation decision in the
main mode/control owner. Automatic restart of camera, Arduino or safety-critical
components should remain disabled until a safe recovery handshake is designed.

### 3. Cancellation and freshness need one explicit end-to-end contract

The process sign worker uses a generation value to reject a queued descriptor
that became stale before inference began. However, an inference already in
progress cannot be preempted safely. The worker currently completes that call
and can place its result on the result channel even when the generation changed
during inference.

The consumers also have their own request/command cancellation bookkeeping.
This is workable, but the expected outcome of cancellation at each stage is
not yet expressed as one contract.

**Next work:** add deterministic tests for cancellation before dequeue, during
inference, after inference but before result consumption, pause/resume, timeout,
and shutdown. A late result must not satisfy a newer request or cross a mode
phase boundary. Running native/OpenCV inference may remain non-preemptible;
its completion can be discarded by generation/request identity.

### 4. Benchmark correctness and hardware evidence

The four-way runner now has the right experiment shape: camera and sign
backends vary independently, all trials use `--without-arduino`, and the
report captures timing, CPU, RSS/PSS, process/thread counts, temperature,
throttling indicators, startup and shutdown data.

A correctness defect was found during this audit: central logging formats
messages as `timestamp | LEVEL | Process[pid] | logger | message`, while
the original parser only accepted lines beginning at character zero with
`performance:`. That could produce zero parsed samples despite a working
runtime. The parser correction in this audit follow-up recognizes the actual central
log formatter. Trial success now requires both requested camera/sign backends
to match the selected backends and report themselves alive. Camera backend and
liveness are emitted by the runtime performance source line; a sign-only
status check is not sufficient.

The harness still does **not** provide:
- Raspberry Pi measurements; no physical benchmark has been run.
- Fault injection or automatic worker recovery measurements.
- A per-thread CPU profile.
- A guarantee that the exposed thermal zone is the CPU package temperature.
- Proof of a stable camera/sign workload unless the active mode, detector model,
  camera mode, debug features and both camera/sign worker statuses are recorded consistently.

Do not choose a default Process backend from synthetic or desktop measurements.
Run paired, repeated trials on the target device and retain the JSON reports.

### 5. The full hardware-free test suite is not green

The latest completed code CI run was on HEAD `91978b4` (run 51652517448).
It completed compile, JavaScript syntax, browser-state helper, Arduino
reconnect, middleware regression, physical lane safety, and middleware
component groups successfully. All 11 benchmark parser/validation tests
passed; the sign-dataset Store/API tests for staged bulk deletion and
training/deletion exclusion passed; the crop workspace tests also passed.
The broad unit group ran 953 tests and ended with 29 failures and 14 errors.
The documentation-only follow-up on audited HEAD `1d787f6` has its own CI run
in progress; the completed code run above is the validation evidence for the
runtime and workspace code described here.
Examples from the latest log include:
- A test-side `UnboundLocalError` in
  `test_stream_settings_search_indexes_and_opens_modal_controls`.
- Stream page/API tests returning HTTP 500 where the tests expect 200.
- UI contract tests that still expect retired controls or old element IDs.
- Existing AVIS and Stop-hold behavior tests that need separate failure triage.

The Playwright/Chromium smoke stage is skipped when the broad unit stage fails.
The next CI task should build a failure ledger, fix actual product regressions,
repair stale tests only when the intended UI contract has genuinely changed,
and restore the browser smoke stage. The sign-dataset workspace tests in the completed 951-test run passed,
including crop saving, live Test Mode, the reviewed multi-select/bulk-delete
workflow, and the training/deletion exclusion. The broad suite still fails on
unrelated Stream API/UI, AVIS, Arduino-policy, and Stop-hold tests. Do not weaken assertions merely to obtain
a green badge.

### 6. Traffic-sign dataset and training need stronger concurrency and evaluation guarantees

The workspace is served by a threaded HTTP server. Recent commits
added a File Explorer with multi-selection and a reviewed bulk-delete flow.
`SignDatasetStore.delete_many()` validates the complete selection and moves
the batch into a staging directory before final cleanup; it attempts to restore
already-moved files when a staging move fails. The workspace also serializes
single/bulk deletion against active SVM training with `_training_lock`, so
training cannot read while a reviewed deletion is in progress. The File
Explorer also disables the deletion controls while a reviewed batch is being
removed. This is a useful improvement, but it is not yet a shared store
transaction.

Recent UI commits also compacted the first-screen crop workflow,
moved training/test actions into the camera footer, and adjusted tablet/mobile
layout behavior. These changes improve workspace density, but do not alter
the runtime worker or motion-control ownership boundaries.

The current `SignDatasetStore.next_path()` scans for the next numeric filename
and `save()` writes the image and sidecar, but there is no store-level lock
around the allocate-and-publish sequence. Concurrent save requests for the
same class can still choose the same filename. New sample saves are not
serialized against training by the same workspace lock, and direct Store
callers can still race. The recent status-poll optimization avoids rebuilding
the full folder summary on every poll; that reduces repeated UI work but does
not solve the underlying write/read consistency problem.

Training also runs on a daemon thread. Workspace shutdown stops Test Mode and
the camera thread but does not join or cancel a still-running training thread.
The SVM XML, metadata sidecar and report are written sequentially rather than
published as one versioned model bundle. A process shutdown or concurrent model
load during that sequence can leave the model artifacts out of sync.

The held-out evaluation uses a random stratified split by image. The sidecar
records frame sequence and capture properties, but the split does not group
samples by capture session or source scene. Near-identical crops from the same
video/camera session can therefore land in both training and evaluation
partitions, making the displayed accuracy more optimistic than true
cross-session performance.

**Next work:**
- Make sample allocation/save/delete concurrency-safe.
- Train from an immutable dataset snapshot and make shutdown wait for a bounded,
  explicit training outcome.
- Publish model, metadata and report through a versioned/atomic artifact
  strategy, preserving the last known-good model on failure.
- Record a capture-session identifier and use group-aware train/validation
  splitting. Keep a separate untouched real-world holdout set.
- Add camera/session diversity, class-balance checks, and metrics beyond one
  aggregate accuracy number.

### 7. A few middleware capabilities remain intentionally unintegrated

The code and documentation already identify several boundaries:

- The physical City/Race mode uses `CameraFramePublisher` from its existing
  camera loop; it does not start the separate lifecycle-managed `CameraNode`
  alongside that loop.
- `MotionCommandValidator` is infrastructure-only and is not connected to
  the physical controller/Arduino command path.
- The bus and supervisor are process-local. Camera Process and Sign Process
  use their own shared-memory/queue protocols rather than a general
  cross-process TopicBus.

These are not automatic defects. Do not integrate them simply to make the
architecture look more like ROS 2. First prove a concrete capability or safety
benefit, preserve the current hardware owner, and add a migration test that
shows the legacy behavior remains equivalent.

## Recommended sequence

| Priority | Stage | Why now | Exit criteria |
|---|---|---|---|
| P0 — completed in this audit follow-up | Benchmark parser and trial validation | A benchmark that misses the real log format cannot answer the architecture question. | Formatted log fixtures parse; zero samples, missing status, camera/sign backend mismatch, or a dead camera/sign worker cannot count as a successful trial. |
| P1 | CI failure ledger and baseline stabilization | Every later change is harder to trust while the broad suite and browser smoke gate are red. | Each broad-suite failure/error is classified as product bug, stale test, fixture defect or environment issue; product issues are fixed; Playwright runs. |
| P2 | Worker health contract v1 | Liveness needs to become freshness/progress and mode-aware health, not just cards in the dashboard. | Standard snapshot fields, explicit per-mode required/degraded/optional policy, deterministic stalled/dead-worker tests, safe fault propagation to the main owner. |
| P3 | Lifecycle ownership consolidation | Different owners currently expose different stop/timeout/retry contracts. | A small common lifecycle protocol delegates to existing owners; no duplicate thread/process can start after timeout; close is idempotent and observable. |
| P4 | End-to-end cancellation and stale-result rejection | A worker can finish native inference after its request/phase has been cancelled. | Late results cannot satisfy a later request; generation and request IDs are checked through result consumption; cancellation outcomes are counted. |
| P5 | Dataset store and model-artifact reliability | Concurrent browser requests and daemon training can race the data/model files. | Concurrent saves are unique; training uses a snapshot; shutdown is bounded; previous model stays loadable if publish fails. |
| P6 | Group-aware traffic-sign evaluation | Random image splits can leak near-duplicate frames across training and evaluation. | Capture-session groups do not cross partitions; a separate real-world holdout is reported with per-class precision/recall/F1 and confusion matrix. |
| P7 | Raspberry Pi experiment and controlled fault tests | Only target hardware can decide whether Process backends help. | Repeated four-way trials on the target Pi, thermal/throttle context, frame/result age, queue/drop metrics, and controlled shutdown/fault-recovery results are archived. |
| P8 | Selective middleware integration | Some designed abstractions remain optional or disconnected. | Each proposed integration has a measured or safety reason, a migration test, and no duplicate camera or serial ownership. |

## Guardrails for the next stages

1. Keep PID, control decisions, STOP sequencing, steering/speed decisions and
   Arduino serial writes in the existing main mode/controller owner.
2. Do not introduce a global process pool, general cross-process bus or
   automatic hot restart as a substitute for component-specific recovery.
3. Preserve latest-only semantics for replaceable sensor frames and bounded
   FIFO semantics for requests whose order matters.
4. Keep simulator adapters separate from physical camera/Arduino lifecycle.
5. Use deterministic fakes, replay and read-only snapshots before any physical
   testing. Do not move the robot during routine validation.
6. Treat FPS as one metric among frame age, end-to-end latency, drops, control
   loop overruns, CPU/memory pressure and detector quality.
7. Do not promote Process backends to defaults until repeated Raspberry Pi
   results show a consistent benefit without freshness or shutdown regressions.

## Audit limitations

This review used the GitHub source tree, checked-in tests, documentation and
the latest GitHub Actions run. It did not execute a local full-suite run in
the model's environment, use a physical camera, open the Arduino serial port,
flash firmware, or run the robot on its Raspberry Pi. Findings about
real-world detector quality, process recovery under hardware load, camera
mode limits and thermal behavior remain hypotheses until measured on target
hardware.
