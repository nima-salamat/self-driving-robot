# Async Perception Runtime: Technical Design

**Status:** Initial opt-in implementation integrated; automated and hardware verification pending  
**Reviewed branch:** **feat/robot-middleware-foundation**  
**Design baseline:** **c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2**  
**Design date:** 2026-12-26  
**Companion research:** [ASYNC_PERCEPTION_RESEARCH.md](ASYNC_PERCEPTION_RESEARCH.md)

## 1. Decision

Introduce a single, lifecycle-managed **Async Perception Coordinator** using one asyncio event loop in a dedicated Thread. Its responsibility is limited to orchestrating asynchronous detector requests and results for a particular camera frame.

It must not:

- run CPU-intensive inference itself;
- replace the existing Process Pool;
- replace the Middleware ExecutorRunner;
- own the camera, Arduino connection, PID, steering, speed, or STOP command;
- make the final decision about whether the robot may move;
- allow unbounded queues or unbounded numbers of outstanding frame tasks.

The existing City/Race main loop remains the only component allowed to turn perception into motion commands. Existing synchronous interfaces remain available during migration.

## 2. Goals

1. Start independent detector work early enough to overlap with lane inference.
2. Allow the mode loop to inspect completed optional results without waiting for every detector.
3. Provide a bounded, correlated request/result API using the project's existing FrameKey.
4. Make timeout, cancellation, stale results and detector failure explicit outcomes.
5. Reuse existing Thread workers, Process Pool, Middleware topics, typed messages and lifecycle management.
6. Preserve current behavior when the feature is not enabled.
7. Measure whether the new coordination actually improves capture-to-decision latency on the target Raspberry Pi.

## 3. Non-goals

- Rewriting the whole mode loop as async def.
- Running PID or motor control on the asyncio event loop.
- Migrating every I/O operation or dashboard route to asyncio in the same change.
- Replacing the custom Middleware with ROS 2 or Apollo Cyber RT.
- Replacing multiprocessing.Pool with ProcessPoolExecutor in the first version.
- Automatically restarting hardware-owning workers after a fault.
- Treating a detector timeout as a negative detection.

## 4. Target architecture

~~~text
                     PHYSICAL MODE MAIN THREAD
        capture -> create FrameKey -> begin FrameSession
                              |
             +----------------+------------------+
             |                                   |
             v                                   v
    Existing Lane Worker                 Async Perception Coordinator
       (Thread)                          (one asyncio loop Thread)
             |                                   |
             |                          submit async detector requests
             |                                   |
             |                   +---------------+---------------+
             |                   |               |               |
             |                   v               v               v
             |                AprilTag       Traffic Light      Object
             |                   |               |               |
             |                   +---------------+---------------+
             |                                   |
             |                         typed Middleware requests
             |                                   |
             |                         Middleware ExecutorRunner
             |                                   |
             |                         per-detector worker Threads
             |                                   |
             |                       existing Process Pool / Thread
             |                                   |
             |                         typed result publications
             |                                   |
             |                    Executor callback -> loop.call_soon_threadsafe
             |                                   |
             +----------------+------------------+
                              |
                   bounded FrameResultBundle
                              |
                              v
                 CITY / RACE SAFETY POLICY
                              |
                     validated decision only
                              |
                              v
                  PID / STOP / ARDUINO CONTROL
                    (main thread ownership only)
~~~

The current Middleware ExecutorRunner remains responsible for topic callback dispatch. The asyncio loop does not subscribe directly to all Middleware topics and does not become a second Executor.

## 5. Responsibilities and ownership

| Component | Owns | Must not own |
|---|---|---|
| City/Race main loop | Frame admission, mode policy, final control decision, STOP, actuator calls | Detector scheduling internals |
| Middleware ExecutorRunner | Topic callbacks, timers, action dispatch, existing lifecycle callbacks | Long-running inference |
| AsyncPerceptionRuntime | One asyncio loop, coroutine/Future lifecycle, deadlines and coordination | CPU inference, motor output |
| FrameSession / FrameCoordinator | Per-frame detector handles and result snapshot | Global hardware state |
| Detector Node worker | One detector's request queue and inference call | Mode decisions |
| ProcessPerceptionPool | Spawned CPU workers and pool failure state | Request freshness policy or control safety |
| Sign worker adapter | Existing sign inference worker and phase gates | PID/Arduino |

Every stateful or hardware-affecting object retains one clear owner. Cross-thread communication uses messages, Futures or thread-safe callbacks rather than direct mutation of another runtime's internal state.

## 6. New modules and proposed interfaces

The names below are proposed; exact filenames can be adjusted to match the package conventions during implementation.

### 6.1 AsyncPerceptionRuntime

Proposed location: **python/middleware/runtime/async_perception.py**

Responsibilities:

- Start exactly one event loop in a named, non-daemon Thread.
- Publish a ready signal only after the loop is running.
- Provide a small thread-safe API for submitting coroutines and callbacks.
- Track submitted/completed/failed/cancelled tasks and loop health.
- Reject new work once shutdown starts.
- Cancel outstanding orchestration Tasks and stop the loop with a bounded shutdown deadline.
- Never run a detector function directly.

Public contract:

~~~python
runtime.start()
future = runtime.submit(coroutine)
runtime.call_soon(callback, *args)
runtime.snapshot()
runtime.shutdown(timeout_s=...)
~~~

The object returned by submit should be a concurrent.futures.Future produced by asyncio.run_coroutine_threadsafe. The control thread may poll done() and read result() only after completion. It must not call result() without a bounded wait.

The event loop thread is a coordinator, not a compute worker. No detector inference or image processing is allowed on it.

### 6.2 Async detector request clients

Add an async path beside the existing synchronous _SynchronousDetectorClient API. Do not remove or silently change the current detect() methods.

Proposed async API:

~~~python
result = await detector_client.detect_async(
    frame,
    timestamp_ns=captured_at_ns,
    source_frame_key=frame_key,
    deadline_ns=frame_deadline_ns,
)
~~~

The coroutine:

1. Validates the input frame and source timestamp.
2. Allocates a request sequence and registers an asyncio.Future on the owning event loop.
3. Publishes the same typed ImageDetectionRequest used by the current path.
4. Awaits its matching result or error Future.
5. Rejects a result with a different epoch, sequence or FrameKey.
6. Re-checks result age and the absolute request deadline before returning.
7. Removes pending bookkeeping in a finally block.

The existing topic result callback is executed by Middleware ExecutorRunner. It must use loop.call_soon_threadsafe() to schedule Future completion on the event-loop thread. It must never call future.set_result() or future.set_exception() directly from the Middleware thread.

The same applies to error callbacks. A completed or cancelled request is removed from the pending registry; late callbacks are counted and dropped.

### 6.3 FrameCoordinator and FrameSession

Proposed location: **python/middleware/adapters/frame_coordinator.py**

FrameCoordinator creates a short-lived session for a camera frame. It chooses the detector jobs that are relevant to the current mode and phase, then submits independent requests without waiting for them to finish.

Proposed usage at the mode boundary:

~~~python
session = pipeline.begin_async_frame(
    receipt=receipt,
    raw_frame=frame,
    debug_frame=debug_frame,
    policy=active_perception_policy,
)

lane_result = pipeline.detect(receipt, debug_frame=debug_frame)

ready = session.snapshot()
decision = evaluate_mode_inputs(lane_result, ready, active_perception_policy)
session.close()
~~~

This is an illustrative contract, not final implementation code. In particular, sign phase gating must be preserved; a sign task is only scheduled when the active phase permits it.

FrameSession exposes:

- **snapshot():** returns only completed, correlated, fresh results; never waits.
- **wait_required_until(deadline):** optional bounded wait for results that the active mode explicitly classifies as required. It cannot exceed the frame or mode deadline.
- **cancel(reason):** cancels orchestration and marks remaining requests unusable.
- **close():** seals the session and prevents late results from being consumed.

FrameSession does not own the result values indefinitely. It retains a small bounded record and releases references when closed or expired.

### 6.4 Result contract

Use the existing FrameKey rather than inventing a second frame identity. Each result envelope should contain:

| Field | Meaning |
|---|---|
| frame_key | run_id, source_epoch and camera sequence |
| detector | aprilTag, traffic_light, object, or sign |
| request_sequence | Detector-local request sequence |
| captured_at_ns | Original camera capture timestamp |
| completed_at_ns | Monotonic result completion timestamp |
| status | ok, timed_out, failed, cancelled, stale or superseded |
| backend | thread, process-pool or sign-process |
| duration_ns | Time spent in inference, excluding queue delay where measurable |
| queue_delay_ns | Time between admission and execution start where measurable |
| error | Bounded type/message; no large traceback payload |

The result must preserve source capture time. A result completion timestamp must never be substituted for capture time when validating freshness.

## 7. End-to-end per-frame lifecycle

1. **Capture:** The existing physical camera owner captures one frame.
2. **Identity:** The pipeline assigns the camera's existing source epoch and sequence, then constructs FrameKey(run_id, source_epoch, sequence).
3. **Admission:** The mode computes which detectors are actually required for this mode/phase. Disabled or irrelevant detectors are not submitted.
4. **Concurrent dispatch:** The coordinator schedules independent active requests immediately. Lane processing continues in its existing worker.
5. **Middleware hand-off:** The async client publishes typed requests. The current Middleware ExecutorRunner dispatches those requests to detector nodes.
6. **Inference:** Each detector node's existing worker Thread runs the local detector or calls the current Process Pool. No inference runs on the asyncio loop.
7. **Result delivery:** Detector nodes publish typed observations. The ExecutorRunner invokes the matching client callback, which completes the corresponding asyncio Future through call_soon_threadsafe().
8. **Lane/control decision point:** The mode receives the matching lane output using its existing bounded path. It then takes a non-blocking snapshot of auxiliary results.
9. **Policy:** City/Race checks freshness, source identity and mode-specific requirements. A missing optional result is explicitly missing; it is not interpreted as a negative detection.
10. **Cleanup:** The session is closed. Late results are ignored by request identity and session state.

The first expected gain is that active auxiliary detectors can begin while lane inference is already running. A second possible gain is that the mode no longer has to wait for every optional detector before using the results that are already available.

## 8. Scheduling and backpressure policy

### 8.1 Admission priority

Use a small set of logical priorities, not a large general-purpose scheduler:

| Priority | Work | Policy |
|---|---|---|
| P0 | Main control, STOP command and Arduino ownership | Always remain in the physical mode/control owner |
| P1 | Current-frame lane result | Required for a normal lane-following decision; existing freshness and safe-stop rules apply |
| P1/P2 | STOP marker or traffic-light evidence when required by the active phase | Bounded deadline; missing evidence must not authorize movement |
| P2 | Object/obstacle inference when the selected behavior depends on it | Missing evidence follows the existing safe obstacle policy |
| P3 | Optional overlays, debug or non-decision detections | Drop or supersede under load |

The asyncio loop does not assign CPU priorities. It only enforces admission, deadlines and collection order.

### 8.2 Bounded work

Initial limits should be conservative:

- At most one active request per detector node.
- At most one queued latest request per detector, with explicit replacement accounting.
- A small fixed maximum number of open FrameSessions.
- Bounded result history and bounded error details.
- No per-frame creation of new Threads, event loops or process pools.

If a detector is already processing a frame and a newer frame supersedes its pending request, the old in-flight native inference is allowed to finish if it cannot be safely interrupted. Its result is rejected by frame identity/freshness checks. The newest pending request replaces older queued work when the detector's policy permits latest-frame behavior.

### 8.3 CPU and memory budget

The current process-pool CPU planning remains authoritative. AsyncIO adds one lightweight coordinator Thread; it does not justify increasing process count.

The first implementation should not introduce another general ThreadPoolExecutor or another ProcessPoolExecutor. That would duplicate the existing detector workers and risk oversubscription on Raspberry Pi.

Image copying and shared-memory ownership remain unchanged in the first version. Zero-copy changes are a separate project because they require careful buffer-lifetime validation.

## 9. Freshness, deadlines and safety policy

### 9.1 Absolute deadlines

Every task uses one absolute monotonic deadline. It is derived from the earliest applicable limit:

- source-frame freshness deadline;
- mode-cycle decision deadline;
- detector-specific configured cap.

A result that arrives after its deadline is stale even if the detector reports success. Existing source timestamp and max-frame-age checks remain in force.

### 9.2 Typed outcomes

Timeout, cancellation, stale input and worker failure should be represented as typed outcomes. They should not be converted into a generic RuntimeError that accidentally escapes the mode's expected recovery path.

A timeout for one auxiliary request should normally mark that input unavailable for the current FrameSession. It must not automatically terminate the whole City/Race loop. A safety policy may then hold or stop the robot because a required input is unavailable.

Do not re-run the same timed-out frame in the parent Thread: the original native inference may still have run, and retrying an old image can create duplicate or out-of-order work.

### 9.3 Mode-aware requirements

- **Lane:** Required for normal motion. A missing, invalid or stale lane result continues to use the established perception SAFE_STOP behavior.
- **STOP sign / AprilTag:** A missing result is not proof that no STOP marker exists. Existing STOP latches must not be released from missing or stale data. Phase filters and the detector that originally asserted a STOP hold must be preserved.
- **Traffic light:** When the active City policy requires a fresh traffic-light observation to release or enter a crossing, absence or staleness cannot authorize movement.
- **Object/obstacle:** If active obstacle logic depends on the observation, missing data follows the existing safe planner/STOP behavior. If object detection is optional, it may be skipped without delaying the control cycle.
- **Debug/stream:** Never block movement or a safety decision on a preview-only result.

The final policy remains in City/Race. The coordinator reports facts and statuses; it does not return a motor command.

## 10. Process Pool integration

Keep ProcessPerceptionPool as the execution backend in the first iteration.

The path is:

1. AsyncDetectorClient creates a request Future and publishes a typed request.
2. The current Middleware Executor dispatches the request to its detector node.
3. The detector node's existing worker Thread invokes ProcessPerceptionPool.run().
4. The child process performs inference.
5. The detector node publishes the result.
6. The Middleware callback completes the asyncio Future.

This deliberately leaves ProcessPerceptionPool.run() blocking inside its existing detector worker Thread. It must never be called directly from the event-loop Thread.

A later refactor may expose a non-blocking process-pool submission API, but it should only be considered if measurements show the current per-detector worker Thread is a bottleneck. It is not a prerequisite for the initial AsyncIO integration.

## 11. Failure and shutdown behavior

### Runtime failure

- If the asyncio loop is unhealthy, reject new async sessions and expose a clear degraded status.
- Keep the existing synchronous detector API available as a compatibility/fallback path.
- Do not silently switch a safety-critical decision to stale data.
- Any fallback for the current frame must obey the same freshness limit. Do not replay an old frame as if it were current.
- A failure to coordinate optional work must not steal ownership from the physical control thread.

### Shutdown order

1. Stop admitting new FrameSessions.
2. Seal the current session and invalidate outstanding request identities.
3. Cancel async waiter Tasks and client Future registrations.
4. Signal existing detector nodes to cancel pending work.
5. Shut down the current process pool early enough to unblock any detector worker waiting on a pool result.
6. Let Middleware Context perform its existing bounded worker and executor shutdown.
7. Drain or discard remaining asyncio callbacks, stop the loop, and join its Thread.
8. Report incomplete shutdown explicitly; never claim a worker stopped if it did not.

This order must be reconciled with the actual Middleware lifecycle hooks during implementation so that callbacks are not destroyed before their pending requests are cancelled.

## 12. Configuration and compatibility

Add a separate strict CLI opt-in, proposed name:

~~~bash
python main.py --mode city --async-perception
~~~

The option must not imply --process-pool, --sign-execution process, or --camera-execution process. Those execution backends remain independently selectable.

Initial behavior:

- No flag: existing runtime behavior remains unchanged.
- Async flag without process pool: coordinator uses current per-detector Thread workers.
- Async flag with process pool: coordinator uses the existing Process Pool for configured detectors.
- Unsupported mode or disabled Middleware: fail early with a clear message rather than silently accepting a flag that has no effect.
- Existing synchronous pipeline methods remain available until City and Race have migrated and the old path can be retired deliberately.

The first implementation should expose only the main opt-in flag. Per-detector queue limits and budgets should use validated configuration defaults until measurements justify adding more CLI switches.

## 13. Prerequisites and known issues to resolve

The previous static audit found issues in the current optional process-pool path. These should be corrected before enabling asynchronous mode in a physical run:

1. A real ProcessPoolTaskTimeout currently propagates as a request error; the detector's fallback path handles ProcessPoolUnavailable but explicitly re-raises ProcessPoolTaskTimeout. The control path needs a typed, recoverable current-frame outcome plus safe handling for subsequent frames.
2. The process-pool planner computes active detector names, but process specs are currently built from the full detector mapping. Only enabled detector specs should be initialized.
3. Combining --process-pool with --no-middleware currently causes the middleware startup to return early; the CLI should reject or clearly report that combination.
4. Async client cancellation and late-result rejection must be tested against both request-level cancellation and node/pipeline shutdown.
5. Frame deadline policy must be reconciled with the current detector request timeout and max-frame-age values so a result cannot wait longer than it can remain useful.

These are prerequisites, not reasons to change the default-off behavior.

## 14. Incremental implementation plan

### Phase 0 — Stabilize prerequisites

- Correct ProcessPoolTaskTimeout handling without replaying the same frame.
- Filter detector specs to the active detectors.
- Validate incompatible CLI options.
- Preserve the existing synchronous and thread-fallback paths.

### Phase 1 — Async runtime foundation

- Add AsyncPerceptionRuntime with one loop Thread, ready/stop barriers, health snapshot and bounded shutdown.
- Add unit-level lifecycle and cross-thread scheduling coverage.
- Do not change City/Race behavior.

### Phase 2 — Async detector client

- Add async request methods alongside synchronous ones.
- Bridge topic callbacks into Futures with call_soon_threadsafe().
- Add sequence/epoch correlation, typed errors, deadlines and cancellation.
- Keep the old API as the only mode-facing API for this phase.

### Phase 3 — FrameSession and observable overlap

- Add FrameCoordinator and bounded FrameSession.
- Start one low-risk optional detector early enough to overlap with lane inference.
- Initially use a non-actuating / without-Arduino scenario or saved-frame replay.
- Add metrics for queue wait, inference duration, result age, completion-after-deadline and superseded requests.

### Phase 4 — City integration

- Migrate one City detector path at a time.
- Preserve STOP and crossing phase rules.
- Require explicit fresh evidence anywhere it currently gates motion.
- Keep dashboard and preview work lower priority than the perception/control path.

### Phase 5 — AprilTag and Race integration

- Migrate STOP marker handling without changing its latch semantics.
- Migrate Race only after City behavior and error handling are stable.
- Verify that a missing or stale marker observation can never be interpreted as a clear road.

### Phase 6 — Performance tuning

Compare the existing path and async path on the same recorded inputs and, later, the same Raspberry Pi workload. Tune worker counts and deadlines only from measurements.

## 15. Validation and acceptance criteria

Tests should cover:

- success and error delivery across the Middleware Thread/Event Loop boundary;
- result ordering different from request ordering;
- old source epoch, stale frame, duplicate sequence and wrong FrameKey;
- timeout followed by a late result;
- cancellation before detector dequeue, during inference and after inference;
- queue-full and latest-request replacement behavior;
- loop startup failure, loop task failure and bounded shutdown;
- process-pool startup failure and runtime timeout;
- STOP marker missing/stale/late while a STOP hold is active;
- traffic-light missing/stale during a City crossing decision;
- object detector missing/stale while adaptive obstacle handling is active;
- control-owner invariants: only the physical mode/control path may write motion commands.

Performance acceptance should be evidence-based:

- p50/p95/p99 capture-to-lane and capture-to-decision latency;
- p50/p95/p99 detector queue delay and inference duration;
- frame drop, superseded request, timeout and stale-result counts;
- CPU utilization, RSS/PSS, process/thread count and temperature/throttling on the target device;
- no unbounded growth in sessions, request registries, queues or image buffers;
- no regression in STOP behavior or in the main control-cycle latency.

The feature should remain opt-in until it demonstrates measurable benefit on the target hardware without weakening safety behavior.

## 16. Final architectural decision

The first version will use **asyncio for coordination, not computation**.

The existing Middleware remains the message and lifecycle layer. Existing detector Threads and Processes remain the compute layer. The new AsyncPerceptionRuntime supplies the missing orchestration layer: concurrent request admission, frame-scoped Futures, bounded deadlines, cancellation, and result aggregation.

This gives the project a path toward more advanced scheduling later, while preserving the existing control architecture and allowing every migration step to be disabled independently.


## 17. Implementation status and current rollout boundary

The first opt-in implementation is now present on
`feat/robot-middleware-foundation`:

- `AsyncLoopRuntime` owns one event loop Thread and a bounded task budget.
- Async AprilTag, traffic-light and object clients await their matching typed
  observations through Futures completed with `loop.call_soon_threadsafe()`.
- `AsyncFrameSession` correlates results to the camera `FrameKey`, enforces
  a single-use result contract and cancels outstanding requests when a newer
  frame or shutdown supersedes them.
- Physical City/Race submit configured AprilTag and normal-road object
  requests, plus crosswalk-only traffic-light requests when that path has
  admitted a lane-backed FrameSession, after publishing the camera frame and
  before waiting for lane perception. Crosswalk paths that intentionally skip
  lane admission preserve their synchronous traffic-light behavior.
- The physical control loop remains synchronous and owns every motion and STOP
  decision. The asyncio loop does not execute inference or control.
- AprilTag timeout/failure rejects the current decision frame and keeps
  motion stopped; traffic-light failure remains UNKNOWN and therefore holds
  the crosswalk. Object inference is currently diagnostic-only in these
  handlers, so an unavailable result is skipped.
- The process-pool timeout audit fixes remain independent of the async flag.
  Async coordination can use either detector Threads or the existing process
  pool without creating another inference pool.

The feature is still default-off. Each asynchronous detector queue uses a
latest-only pending slot: a newer frame supersedes work that has not started,
while an already-running native inference is not forcibly interrupted. Its
late result is discarded through request identity and freshness checks. The
current stop-hold capture path, which does not create a lane FrameSession,
deliberately keeps its existing synchronous AprilTag check. A required
auxiliary-frame fault also blocks _release_perception_safety_stop; a fresh
lane result alone cannot release a STOP while a required AprilTag observation
is still missing or stale.

Automated tests have been added for loop lifecycle, bounded admission,
FrameSession timeout/correlation and overlap between AprilTag execution and
lane processing. They have **not** been run in this work session, and no
Raspberry Pi, camera or Arduino hardware validation has been performed.
Performance benefit is therefore an architectural expectation, not yet a
measured result. The next step is controlled test execution and recorded-frame
profiling before enabling the option on a moving robot.
