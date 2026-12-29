# Async Perception Runtime: Research and Architecture Comparison

**Status:** Research complete; implementation not started  
**Reviewed branch:** **feat/robot-middleware-foundation**  
**Reviewed HEAD:** **c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2**  
**Review date:** 2026-12-26

This document compares established autonomous-driving and robotics runtimes to identify patterns that can improve this project's existing Thread + Middleware + Process Pool architecture. It is not a proposal to copy another project's runtime wholesale.

## Executive findings

The strongest design is a **hybrid, frame-aware asynchronous coordinator**:

- Keep the existing City/Race control loop as the sole owner of motion decisions, STOP policy, PID, and Arduino commands.
- Keep the current Middleware Executor as the owner of topic callbacks and lifecycle dispatch.
- Keep Threads and the existing Process Pool responsible for actually running detector code.
- Add one small, lifecycle-managed asyncio event loop whose job is to coordinate request/response Futures, deadlines, cancellation, and per-frame result collection.
- Introduce a FrameSession that starts independent detector requests early, while lane inference is running, and exposes only results that are correlated to the correct frame and still fresh.

The research does **not** support using asyncio as a replacement for multiprocessing, nor converting the control loop into an asyncio application. Asyncio does not make CPU-bound image inference faster by itself.

## 1. Current project baseline

The current branch already has most of the building blocks:

| Existing subsystem | Current responsibility |
|---|---|
| City/Race physical loop | Owns cycle ordering, motion policy, STOP and actuator decisions |
| LanePerceptionNode | Runs stateful lane processing in a dedicated worker thread with a latest-frame mailbox |
| AprilTag / traffic-light / object nodes | Receive typed requests, queue them, and infer on per-detector worker threads |
| Auxiliary Process Pool | Optional spawn-based workers for stateless AprilTag, traffic-light and object inference |
| Sign worker | Existing bounded asynchronous latest-request worker or its Process backend |
| Middleware ExecutorRunner | Single-owner cooperative dispatch of topic callbacks, timers and actions |
| Camera and stream | Existing capture path and separate preview/dashboard execution |

Important current behavior:

1. The physical mode captures a frame and publishes it into the perception pipeline.
2. Lane inference is handed to its worker, but the mode still waits synchronously for the matching lane result.
3. Auxiliary detector clients use a synchronous request/result method that waits on a condition variable for the matching response.
4. Detector work itself is already outside the Middleware Executor, so a long detector callback does not need to occupy the executor thread.
5. The process pool is an opt-in execution backend; it is not the owner of control or safety.
6. The current sign worker is asynchronous in the broad sense, but it uses a Thread and Queue rather than asyncio.

Relevant source locations:

- [Physical runtime](https://github.com/nima-salamat/self-driving-robot/blob/c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2/python/modes/physical_runtime.py)
- [Physical perception pipeline](https://github.com/nima-salamat/self-driving-robot/blob/c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2/python/middleware/adapters/perception.py)
- [Detector adapters and synchronous clients](https://github.com/nima-salamat/self-driving-robot/blob/c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2/python/middleware/adapters/detectors.py)
- [Auxiliary process pool](https://github.com/nima-salamat/self-driving-robot/blob/c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2/python/middleware/runtime/process_pool.py)
- [Existing sign worker](https://github.com/nima-salamat/self-driving-robot/blob/c59479e7ba6e74d8dfce9cf743dbdccd018c4dc2/python/traffic_sign_detector/async_detector.py)

The main opportunity is not to make another worker for every detector. It is to remove unnecessary synchronous waiting between already-independent operations.

## 2. comma.ai openpilot

### Observed architecture

openpilot is the closest useful reference because it is a real vehicle-driving stack with separate perception, planning, control, sensing and vehicle-interface responsibilities.

Its runtime is not built around one asyncio event loop. It uses separately managed processes and a message bus:

- The manager starts and stops services according to vehicle/on-road state.
- The process configuration lists independent services such as camera, model, planning and control processes.
- cereal defines message contracts over msgq and Cap'n Proto. Messages carry monotonic timestamps and validity information.
- The model process obtains camera buffers through VisionIPC, tracks frame IDs and timestamps, detects dropped frames, and publishes model outputs.
- The control process has its own rate-controlled loop; the current source uses a 100 Hz Ratekeeper for its primary control cycle.

Primary source files:

- [Process manager](https://github.com/commaai/openpilot/blob/master/openpilot/system/manager/manager.py)
- [Managed process configuration](https://github.com/commaai/openpilot/blob/master/openpilot/system/manager/process_config.py)
- [cereal messaging contract](https://github.com/commaai/openpilot/blob/master/openpilot/cereal/README.md)
- [Service frequencies and queue capacities](https://github.com/commaai/openpilot/blob/master/openpilot/cereal/services.py)
- [Model process](https://github.com/commaai/openpilot/blob/master/openpilot/selfdrive/modeld/modeld.py)
- [Control loop](https://github.com/commaai/openpilot/blob/master/openpilot/selfdrive/controls/controlsd.py)

### What is applicable here

1. **Keep the control loop independent.** Expensive perception work must not own or stall actuator logic.
2. **Make time and validity part of every result.** A detector result without a source timestamp, sequence, and explicit validity is not sufficient for a motion decision.
3. **Use frame identity to reject late results.** Model/camera synchronization and dropped-frame accounting are first-class concerns, not debug-only details.
4. **Give each data stream an explicit queue/frequency policy.** A camera stream, high-rate telemetry, and low-rate diagnostics should not share arbitrary queue behavior.
5. **Observe end-to-end latency and dropped inputs.** A live process is not proof that its output is current.

### What should not be copied

openpilot's full process topology, native messaging layer, hardware real-time setup and camera IPC are much larger than this project's needs. Rebuilding those pieces would be a separate runtime rewrite, not a focused asyncio enhancement.

**Conclusion:** copy the separation of responsibilities, frame/timestamp discipline, and isolated control cadence—not openpilot's entire infrastructure.

## 3. ROS 2 executors and callback groups

### Observed architecture

ROS 2 uses Executors to decide when subscriptions, timers, service handlers and action callbacks run. A Multi-Threaded Executor can process eligible callbacks concurrently. Callback groups constrain concurrency:

- Mutually-exclusive groups prevent callbacks in a group from running in parallel.
- Reentrant groups permit parallel invocations, including multiple invocations of the same callback.
- Different callback groups may run concurrently.
- Callback groups can be assigned to different Executors, which can help isolate or prioritize a control-related path.

The ROS documentation also explains that executor scheduling can become difficult to reason about when callbacks take longer than incoming message intervals. Some executor designs use round-robin scheduling rather than strict FIFO. The newer event-queue executor documentation also explicitly warns that its ready-event queue is currently unbounded.

Sources:

- [ROS 2 executor concepts](https://github.com/ros2/ros2_documentation/blob/rolling/source/ROS-Framework/client-libraries/About-Executors/About-Executors.rst)
- [ROS 2 callback groups](https://github.com/ros2/ros2_documentation/blob/rolling/source/ROS-Framework/nodes/Working-with-nodes/Using-callback-groups.rst)

### What is applicable here

1. Concurrency policy should be explicit, not an accidental property of how many Threads happen to exist.
2. Control and safety-related callbacks should never be queued behind optional UI or diagnostic work.
3. A callback that waits synchronously for another callback in the same constrained executor can deadlock or starve progress.
4. Queue bounds and overload behavior must be part of the design.

### What should not be copied

This project already has a single-owner Middleware ExecutorRunner and bounded topic queues. Adding a second general-purpose callback executor would duplicate scheduling responsibilities. The proposed asyncio loop should therefore **not** become another topic executor.

**Conclusion:** adopt explicit concurrency boundaries and avoid blocking executor callbacks. Preserve this project's bounded queues rather than adopting an unbounded event queue.

## 4. Apollo Cyber RT

### Observed architecture

Apollo Cyber RT is especially relevant to a resource-constrained autonomous robot because it models work as components connected by channels and a dependency graph.

Its documented concepts include:

- Components with declared inputs and outputs.
- DAG files describing component topology and upstream/downstream channels.
- CRoutine tasks, which use coroutine-style scheduling to reduce the need for one operating-system Thread per logical task.
- A configurable scheduler with priorities and resource-aware placement.
- Two documented scheduling styles:
  - **classic:** a general scheduler suitable when the runtime's task graph is not fully characterized;
  - **choreography:** explicitly organizes a known main execution path, while non-main-path work remains in a general pool.

The scheduler documentation describes prioritizing later stages of a critical path to reduce priority inversion, keeping separate paths from interfering where possible, and grouping short/high-frequency tasks carefully. Its task/component implementation also records processing and scheduling latency.

Sources:

- [Cyber RT concepts](https://github.com/ApolloAuto/apollo/blob/master/cyber/doxy-docs/source/CyberRT_Terms.md)
- [Cyber RT component quick start](https://github.com/ApolloAuto/apollo/blob/master/docs/04_CyberRT/CyberRT_Quick_Start.md)
- [Scheduler policies and choreography configuration](https://github.com/ApolloAuto/apollo/blob/master/cyber/docs/cyber_scheduler_cn.md)
- [Component implementation](https://github.com/ApolloAuto/apollo/blob/master/cyber/component/component.h)
- [Scheduler configuration schema](https://github.com/ApolloAuto/apollo/blob/master/cyber/proto/scheduler_conf.proto)

### What is applicable here

1. Model the per-frame pipeline as a dependency graph, not as a sequence of unrelated function calls.
2. Identify the critical path and prevent optional work from delaying it.
3. Keep a general execution backend for work that is not part of the critical path.
4. Measure queue delay separately from execution time.
5. Start with a general scheduling policy; only add more deliberate scheduling after real device measurements show a stable workload.

### What should not be copied

CPU pinning, real-time OS scheduling policies, and Apollo's native CRoutine scheduler are not appropriate initial requirements for a Python Raspberry Pi project. They add operational and safety complexity before there is evidence they are needed.

**Conclusion:** borrow the critical-path versus background-work distinction and dependency-aware scheduling. Do not reproduce Apollo's native scheduler.

## 5. Autoware

Autoware's component model separates sensing, localization, perception, planning, control and vehicle interfaces. Its microautonomy philosophy favors small replaceable capabilities with explicit inputs and outputs. The current Architecture 2.0 documentation also describes a generator-selector pattern in which different planning generators can be evaluated by a selector while the established rule-based stack remains available.

Sources:

- [Autoware concepts and microautonomy](https://docs.autoware.org/main/design/autoware-concepts/)
- [Autoware architecture 2.0](https://docs.autoware.org/main/design/autoware-architecture-v2/)
- [Perception component design](https://docs.autoware.org/main/design/autoware-architecture-v1/components/perception/)

**Conclusion:** preserve replaceable detector interfaces and keep perception outputs separate from the final motion policy. For this project, an async coordinator should collect evidence; it should not become a hidden planner or a second source of actuator decisions.

## 6. Python asyncio: what it actually contributes

Python's asyncio event loop runs Tasks cooperatively in one thread. A Task yields control when it awaits an operation; a long synchronous function blocks the event loop and prevents other Tasks from progressing.

The official documentation provides thread-safe cross-thread entry points:

- Use loop.call_soon_threadsafe() to schedule a callback from another OS Thread.
- Use asyncio.run_coroutine_threadsafe() to submit a coroutine to an event loop running in another Thread.
- Use run_in_executor() or to_thread() to keep blocking work outside the event loop.
- The documentation cautions that Thread offloading is mainly intended for blocking I/O; Python CPU work remains constrained by the GIL unless native code releases it.

Sources:

- [Developing with asyncio: concurrency and multithreading](https://docs.python.org/3/library/asyncio-dev.html#concurrency-and-multithreading)
- [Asyncio tasks and thread-safe submission](https://docs.python.org/3/library/asyncio-task.html#scheduling-from-other-threads)
- [How asyncio works](https://docs.python.org/3/howto/asyncio.html)

### Consequences for this project

- Do not run OpenCV, model inference, image transformations, or blocking detector calls inside the event loop.
- Do not use asyncio.to_thread() as a second way to run code that already has a dedicated detector worker Thread.
- Do not replace the existing multiprocessing pool with asyncio.
- Use asyncio for coordinating many pending request/result Futures, deadlines, cancellation and result collection.
- Bridge Middleware callbacks into the event loop with call_soon_threadsafe(); never mutate an asyncio Future directly from the Middleware Executor Thread.

## 7. Comparative decision matrix

| Pattern | openpilot | ROS 2 | Apollo Cyber RT | Proposed adaptation |
|---|---|---|---|---|
| Independent perception workers | Process services | Nodes/callbacks | Components/tasks | Keep current detector Threads/Processes |
| Message contracts | cereal + timestamps | Typed topics + QoS | Channels + components | Keep typed Middleware messages and FrameKey |
| Concurrency management | Separate process loops | Executors + callback groups | CRoutine scheduler | A narrow asyncio coordinator, not another executor |
| Critical-path isolation | Dedicated control process | Executor/group isolation | Choreography scheduler | Keep City/Race as sole control owner |
| Overload handling | Explicit rates and queues | Executor/QoS policies | Scheduler priorities/queues | Bounded in-flight work + latest-frame replacement |
| Frame validity | IDs, monotonic timestamps, drop tracking | Message/QoS timing | Channel/task timing | FrameKey + source-age + decision deadline |
| Runtime observability | Message logs and process state | Executor tracing/metrics | Task latency statistics | Per-stage queue, execution and end-to-end metrics |

## Final research decision

The project should **not** be rewritten around asyncio, and it should not grow a second generic executor. It should add one asyncio-based coordination layer at the detector request/result boundary.

The first useful win is expected to come from **earlier concurrent admission**: submit independent active detector requests immediately after capturing and identifying a frame, then let them run while the existing lane worker processes that same frame. The control loop consumes a bounded decision snapshot and never treats a missing or stale optional result as evidence that the scene is safe.

The detailed component contract and migration sequence are specified in [ASYNC_PERCEPTION_RUNTIME_DESIGN.md](ASYNC_PERCEPTION_RUNTIME_DESIGN.md).
