"""Managed asyncio loop used only to coordinate detector requests.

CPU-intensive inference remains in the existing detector Threads and
multiprocessing workers. This object owns one loop and one bounded task budget.
"""
import asyncio
import inspect
import threading
import time


class AsyncRuntimeUnavailable(RuntimeError):
    """The asyncio coordinator is not accepting work."""


class AsyncRuntimeBusy(AsyncRuntimeUnavailable):
    """The bounded pending-task budget has been exhausted."""


class AsyncLoopRuntime:
    """One event loop hosted in one lifecycle-managed OS Thread."""

    def __init__(self, *, max_pending=16, startup_timeout_s=2.0):
        if isinstance(max_pending, bool) or not isinstance(max_pending, int) or max_pending < 1:
            raise ValueError("max_pending must be a positive integer")
        if (
            isinstance(startup_timeout_s, bool)
            or not isinstance(startup_timeout_s, (int, float))
            or startup_timeout_s <= 0
        ):
            raise ValueError("startup_timeout_s must be positive")
        self.max_pending = max_pending
        self.startup_timeout_s = float(startup_timeout_s)
        self._lock = threading.RLock()
        self._capacity = threading.BoundedSemaphore(max_pending)
        self._ready = threading.Event()
        self._loop = None
        self._thread = None
        self._state = "not_started"
        self._closing = False
        self._last_error = None
        self._submitted = 0
        self._completed = 0
        self._failed = 0
        self._cancelled = 0
        self._pending = 0

    def start(self):
        with self._lock:
            if self._state == "running":
                return False
            if self._state != "not_started":
                raise AsyncRuntimeUnavailable(
                    f"cannot start async runtime from state {self._state}"
                )
            self._state = "starting"
            self._thread = threading.Thread(
                target=self._thread_main,
                name="async-perception-loop",
                daemon=False,
            )
            self._thread.start()

        if not self._ready.wait(self.startup_timeout_s):
            with self._lock:
                self._state = "failed"
                self._last_error = "async event-loop startup timed out"
            raise AsyncRuntimeUnavailable(self._last_error)
        with self._lock:
            if self._state != "running":
                raise AsyncRuntimeUnavailable(
                    self._last_error or "async event loop failed to start"
                )
        return True

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            self._loop = loop
            self._state = "running"
            self._ready.set()
        try:
            loop.run_forever()
        except BaseException as exc:
            with self._lock:
                self._last_error = f"{type(exc).__name__}: {exc}"[:512]
                self._state = "failed"
        finally:
            try:
                tasks = [
                    task for task in asyncio.all_tasks(loop)
                    if not task.done()
                ]
                for task in tasks:
                    task.cancel()
                if tasks:
                    loop.run_until_complete(
                        asyncio.gather(*tasks, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except BaseException as exc:
                with self._lock:
                    if self._last_error is None:
                        self._last_error = f"{type(exc).__name__}: {exc}"[:512]
                    self._state = "failed"
            finally:
                loop.close()
                with self._lock:
                    self._loop = None
                    if self._state != "failed":
                        self._state = "stopped"
                    self._ready.set()

    async def _track(self, awaitable):
        try:
            result = await awaitable
        except asyncio.CancelledError:
            with self._lock:
                self._cancelled += 1
            raise
        except BaseException:
            with self._lock:
                self._failed += 1
            raise
        else:
            with self._lock:
                self._completed += 1
            return result

    def submit(self, awaitable):
        """Submit a coroutine from any Thread and return a concurrent Future."""
        if not inspect.isawaitable(awaitable):
            raise TypeError("awaitable must be a coroutine or awaitable object")
        if not self._capacity.acquire(blocking=False):
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise AsyncRuntimeBusy(
                f"async task capacity exhausted ({self.max_pending})"
            )

        with self._lock:
            loop = self._loop
            if self._state != "running" or self._closing or loop is None:
                self._capacity.release()
                close = getattr(awaitable, "close", None)
                if callable(close):
                    close()
                raise AsyncRuntimeUnavailable(
                    self._last_error or "async event loop is not running"
                )
            self._submitted += 1
            self._pending += 1

        tracked = self._track(awaitable)
        try:
            future = asyncio.run_coroutine_threadsafe(tracked, loop)
        except BaseException:
            with self._lock:
                self._pending = max(0, self._pending - 1)
            self._capacity.release()
            for coroutine in (tracked, awaitable):
                close = getattr(coroutine, "close", None)
                if callable(close):
                    close()
            raise

        def release_capacity(_future):
            with self._lock:
                self._pending = max(0, self._pending - 1)
            self._capacity.release()

        future.add_done_callback(release_capacity)
        return future

    async def _cancel_loop_tasks(self):
        current = asyncio.current_task()
        pending = [
            task for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def shutdown(self, timeout_s=2.0):
        if (
            isinstance(timeout_s, bool)
            or not isinstance(timeout_s, (int, float))
            or timeout_s <= 0
        ):
            raise ValueError("timeout_s must be positive")
        timeout_s = float(timeout_s)
        with self._lock:
            if self._state in {"not_started", "stopped"}:
                return True
            self._closing = True
            thread = self._thread
            loop = self._loop
            if self._state == "running":
                self._state = "stopping"

        if loop is not None and thread is not threading.current_thread():
            try:
                shutdown_future = asyncio.run_coroutine_threadsafe(
                    self._cancel_loop_tasks(), loop
                )
                shutdown_future.result(timeout=timeout_s)
            except Exception as exc:
                with self._lock:
                    self._last_error = (
                        f"async task cancellation: {type(exc).__name__}: {exc}"
                    )[:512]
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:
                pass

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout_s)
            if thread.is_alive():
                with self._lock:
                    self._last_error = (
                        f"async event loop did not stop within {timeout_s:.3f}s"
                    )
                    self._state = "stopping"
                return False
        with self._lock:
            return self._state == "stopped"

    def snapshot(self):
        with self._lock:
            thread = self._thread
            return {
                "state": self._state,
                "available": self._state == "running" and not self._closing,
                "thread_alive": bool(thread is not None and thread.is_alive()),
                "thread_name": getattr(thread, "name", None),
                "thread_ident": getattr(thread, "ident", None),
                "max_pending": self.max_pending,
                "pending": self._pending,
                "submitted": self._submitted,
                "completed": self._completed,
                "failed": self._failed,
                "cancelled": self._cancelled,
                "last_error": self._last_error,
            }
