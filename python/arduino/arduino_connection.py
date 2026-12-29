import logging
import math
import re
import serial
import threading
import time
from collections import deque

from utils.decorators import if_is_not_windows

logger = logging.getLogger(__name__)


class ArduinoConnection:
    """Thread-safe serial transport with asynchronous recovery and telemetry draining."""

    CONNECTED = "CONNECTED"
    DISCONNECTED = "DISCONNECTED"
    RECONNECTING = "RECONNECTING"
    REQUIRED_FIRMWARE_PROTOCOL_VERSION = 2

    def __init__(
        self,
        port="/dev/ttyUSB0",
        baudrate=115200,
        timeout=0.1,
        max_retries=3,
        reboot_wait=2.0,
        reconnect_interval=0.5,
        reconnect_timeout=0.5,
        telemetry_enabled=True,
        telemetry_buffer_size=100,
        command_write_timeout=0.1,
        heartbeat_interval=0.1,
        servo_center=95,
        enabled=True,
        automatic_commands_enabled=True,
    ):
        self.port = port
        self.baudrate = baudrate
        self.timeout = max(0.01, float(timeout))
        self.max_retries = max(1, int(max_retries))
        self.reboot_wait = max(0.0, float(reboot_wait))
        self.reconnect_interval = max(0.05, float(reconnect_interval))
        self.reconnect_timeout = max(0.05, float(reconnect_timeout))
        self.command_write_timeout = float(command_write_timeout)
        if not math.isfinite(self.command_write_timeout) or not 0.01 <= self.command_write_timeout <= 0.2:
            raise ValueError("command_write_timeout must be between 0.01 and 0.2 seconds")
        self.heartbeat_interval = max(0.05, float(heartbeat_interval))
        self.enabled = bool(enabled)
        self.automatic_commands_enabled = bool(automatic_commands_enabled)
        self.servo_center = int(servo_center)

        self.serial_connection = None
        self._state = self.DISCONNECTED
        self._state_lock = threading.RLock()
        self._serial_lock = threading.RLock()
        self._last_stop_acknowledged = False
        self._priority_lock = threading.Lock()
        self._priority_writers = 0
        self._control_progress_lock = threading.Lock()
        self._last_control_progress_at = None
        self._ack_lock = threading.Lock()
        self._pending_acks = {}
        self._next_ack_id = 1
        # Each calling thread can inspect the exact correlated status returned
        # by its most recent confirmed command without racing another caller.
        self._confirmed_ack_local = threading.local()
        self._safety_recovery_lock = threading.Lock()
        self._front_sensor_config_lock = threading.Lock()
        self._reverse_braking_config_lock = threading.Lock()
        self._firmware_fault_lock = threading.Lock()
        self._firmware_faults = set()
        self._reconnect_lock = threading.Lock()
        self._reconnect_requested = threading.Event()
        self._stop_event = threading.Event()
        self._connected_event = threading.Event()
        self._reader_thread = None
        self._reconnect_thread = None
        self._heartbeat_thread = None
        self._telemetry_thread_started = False
        self._rx_buffer = bytearray()
        self._rx_discarding_line = False
        self._telemetry = deque(maxlen=max(1, int(telemetry_buffer_size)))
        self._telemetry_records = deque(maxlen=max(1, int(telemetry_buffer_size)))
        self._telemetry_lock = threading.Lock()
        self._telemetry_enabled = bool(telemetry_enabled)
        self._max_telemetry_line_bytes = 4096
        self._print_telemetry = False
        self._last_error = None
        self._last_connection_failure = None
        self._firmware_banner = None
        self._firmware_protocol_version = None
        self._consecutive_reconnect_failures = 0
        self._telemetry_started_at = time.monotonic()
        self._telemetry_lines_received = 0
        self._telemetry_bytes_received = 0
        self._telemetry_dropped_lines = 0
        self._last_telemetry_at = None
        self._connected_at = None
        self._connection_generation = 0

        if self.enabled:
            self._reconnect_thread = threading.Thread(
                target=self._reconnect_worker,
                name="arduino-reconnect",
                daemon=True,
            )
            self._reconnect_thread.start()
            self._ensure_reader_started()
            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop,
                name="arduino-heartbeat",
                daemon=True,
            )
            self._heartbeat_thread.start()
            self._request_reconnect()

    @property
    def state(self):
        with self._state_lock:
            return self._state

    @property
    def connected(self):
        return self.state == self.CONNECTED

    @property
    def last_error(self):
        with self._state_lock:
            return self._last_error

    @property
    def connection_generation(self):
        with self._state_lock:
            return self._connection_generation

    @property
    def last_stop_acknowledged(self):
        """Whether the current serial generation has a correlated STOPPED ACK."""
        with self._state_lock:
            return bool(self._last_stop_acknowledged and self._state == self.CONNECTED)

    def invalidate_stop_acknowledgement(self):
        """Invalidate a prior STOP reply before attempting another STOP."""
        with self._state_lock:
            self._last_stop_acknowledged = False

    def connection_diagnostics(self, telemetry_limit=8):
        """Return actionable transport and firmware-handshake diagnostics."""
        with self._state_lock:
            state = self._state
            last_error = self._last_error
            last_failure = self._last_connection_failure
            generation = self._connection_generation
            reconnect_failures = self._consecutive_reconnect_failures
            firmware_banner = self._firmware_banner
            firmware_protocol_version = self._firmware_protocol_version
        return {
            "enabled": self.enabled,
            "port": self.port,
            "baudrate": self.baudrate,
            "state": state,
            "last_error": last_error,
            "last_connection_failure": last_failure,
            "firmware_banner": firmware_banner,
            "firmware_protocol_version": firmware_protocol_version,
            "required_firmware_protocol_version": self.REQUIRED_FIRMWARE_PROTOCOL_VERSION,
            "reconnect_failures": reconnect_failures,
            "connection_generation": generation,
            "recent_firmware_lines": self.telemetry_snapshot(telemetry_limit),
        }

    def _record_connection_failure(self, detail):
        with self._state_lock:
            self._last_connection_failure = str(detail)[:1000]

    def set_print_telemetry(self, enabled):
        self._print_telemetry = bool(enabled)

    def telemetry_snapshot(self, limit=None):
        with self._telemetry_lock:
            lines = list(self._telemetry)
        if limit is not None:
            limit = max(0, int(limit))
            lines = lines[-limit:] if limit else []
        return lines

    def telemetry_records(self, limit=None):
        with self._telemetry_lock:
            records = list(self._telemetry_records)
        if limit is not None:
            limit = max(0, int(limit))
            records = records[-limit:] if limit else []
        return records

    def telemetry_status(self, limit=50):
        now = time.monotonic()
        with self._telemetry_lock:
            lines_received = self._telemetry_lines_received
            bytes_received = self._telemetry_bytes_received
            dropped_lines = self._telemetry_dropped_lines
            last_telemetry_at = self._last_telemetry_at
            buffered = len(self._telemetry)
        elapsed = max(0.0, now - self._telemetry_started_at)
        return {
            "enabled": self._telemetry_enabled,
            "connected": self.connected,
            "state": self.state,
            "lines": self.telemetry_snapshot(limit),
            "lines_received": lines_received,
            "bytes_received": bytes_received,
            "dropped_lines": dropped_lines,
            "buffered_lines": buffered,
            "line_rate_hz": lines_received / elapsed if elapsed > 0 else 0.0,
            "last_line_age_s": (max(0.0, now - last_telemetry_at) if last_telemetry_at is not None else None),
            "reconnect_failures": self._consecutive_reconnect_failures,
            "connected_age_s": (
                max(0.0, now - self._connected_at)
                if self._connected_at is not None
                else None
            ),
        }

    def _set_state(self, state, error=None):
        with self._state_lock:
            self._state = state
            self._last_error = str(error) if error else None
            if state == self.CONNECTED:
                self._connection_generation += 1
                self._last_connection_failure = None
            else:
                self._last_stop_acknowledged = False
        if state == self.CONNECTED:
            self._connected_at = time.monotonic()
            self._connected_event.set()
        else:
            self._connected_at = None
            self._connected_event.clear()

    def _request_reconnect(self):
        if not self.enabled or self._stop_event.is_set():
            return
        self._reconnect_requested.set()

    def wait_until_connected(self, timeout):
        if not self.enabled:
            return False
        return self._connected_event.wait(max(0.0, float(timeout)))

    def _open_serial(self):
        if self._stop_event.is_set():
            return False

        self._set_state(self.RECONNECTING)
        with self._state_lock:
            self._firmware_banner = None
            self._firmware_protocol_version = None
        try:
            with self._serial_lock:
                old = self.serial_connection
                if old is not None:
                    try:
                        old.close()
                    except Exception:
                        pass
                    self.serial_connection = None

                connection = serial.Serial(
                    self.port,
                    self.baudrate,
                    timeout=min(self.timeout, self.reconnect_timeout),
                    write_timeout=self.command_write_timeout,
                )
                self.serial_connection = connection
                # Never join a partial line from the previous serial generation
                # to bytes emitted by a rebooted board.
                self._rx_buffer.clear()
                self._rx_discarding_line = False

            # Opening a USB Arduino can reset the board. Preserve the existing
            # reboot delay, but keep it entirely inside the recovery worker.
            if self.reboot_wait:
                deadline = time.monotonic() + self.reboot_wait
                while not self._stop_event.is_set() and time.monotonic() < deadline:
                    time.sleep(min(0.05, deadline - time.monotonic()))

            if self._stop_event.is_set():
                with self._serial_lock:
                    connection = self.serial_connection
                    self.serial_connection = None
                    if connection is not None:
                        try:
                            connection.close()
                        except Exception:
                            pass
                self._set_state(self.DISCONNECTED)
                return False

            return True
        except (serial.SerialException, OSError) as exc:
            self.serial_connection = None
            self._consecutive_reconnect_failures += 1
            self._record_connection_failure(
                f"could not open {self.port} at {self.baudrate} baud: "
                f"{type(exc).__name__}: {exc}"
            )
            self._set_state(self.DISCONNECTED, exc)
            return False

    def _reconnect_worker(self):
        while not self._stop_event.is_set():
            if self.connected:
                self._reconnect_requested.wait(timeout=self.reconnect_interval)
                self._reconnect_requested.clear()
                continue

            self._reconnect_requested.clear()
            with self._reconnect_lock:
                if self._stop_event.is_set() or self.connected:
                    continue

                if self._open_serial():
                    if self._establish_safe_state():
                        self._consecutive_reconnect_failures = 0
                        self._set_state(self.CONNECTED)
                        logger.info(
                            "Arduino serial connected: %s @ %s",
                            self.port,
                            self.baudrate,
                        )
                        continue

                    # _open_serial counts open failures; count safe-state failures
                    # here so both failure paths use the same retry policy.
                    self._consecutive_reconnect_failures += 1

            # Retry autonomously after every failed attempt. The stop event makes
            # both the normal interval and bounded backoff promptly interruptible.
            delay = self.reconnect_interval
            if self._consecutive_reconnect_failures >= self.max_retries:
                delay = min(self.reconnect_interval * 4.0, 5.0)
            self._reconnect_requested.clear()
            if self._stop_event.wait(delay):
                break

    def _establish_safe_state(self):
        """Require STOP confirmation and enable the MCU motion-progress lease.

        The reader thread deliberately ignores a RECONNECTING transport, so this
        handshake drains serial lines itself. A board that does not implement the
        progress-lease protocol remains disconnected (fail closed).
        """
        connection = self.serial_connection
        if connection is None or not getattr(connection, "is_open", False):
            self._record_connection_failure(
                "startup handshake cannot run: serial port is not open"
            )
            return False

        def fail(command, expected_status, received_status=None, detail=None):
            received = (
                received_status if received_status is not None else "no ACK"
            )
            reason = (
                f"startup handshake failed for {command!r}: expected "
                f"{expected_status}, received {received}"
            )
            if detail:
                reason += f" ({detail})"
            recent = self.telemetry_snapshot(limit=8)
            self._record_connection_failure(reason)
            logger.warning(
                "Arduino %s @ %s baud did not complete startup handshake: %s; "
                "recent firmware lines=%r",
                self.port, self.baudrate, reason, recent,
            )
            return False

        def send_and_wait(command, expected_status):
            with self._ack_lock:
                command_id = self._next_ack_id
                self._next_ack_id = 1 if command_id >= 999999999 else command_id + 1
                pending = {"event": threading.Event(), "status": None}
                self._pending_acks[command_id] = pending

            try:
                with self._serial_lock:
                    if (
                        self._stop_event.is_set()
                        or self.serial_connection is not connection
                        or not connection.is_open
                    ):
                        return fail(
                            command, expected_status,
                            detail="serial connection changed before the command was written",
                        )
                    self._write_all(
                        connection,
                        f"@{command_id} {command}\n".encode("ascii"),
                    )

                timeout_s = max(
                    0.5, min(1.5, self.reconnect_timeout + self.timeout)
                )
                deadline = time.monotonic() + timeout_s
                read_line = getattr(connection, "readline", None)
                while not self._stop_event.is_set() and time.monotonic() < deadline:
                    if pending["event"].is_set():
                        break

                    if callable(read_line):
                        raw = read_line()
                    else:
                        waiting = int(getattr(connection, "in_waiting", 0) or 0)
                        raw = connection.read(waiting) if waiting > 0 else b""

                    if raw:
                        self._consume_bytes(raw)
                    else:
                        time.sleep(0.005)

                received_status = pending["status"]
                if received_status != expected_status:
                    detail = (
                        f"timed out after {timeout_s:.3f}s"
                        if received_status is None and not self._stop_event.is_set()
                        else None
                    )
                    if self._stop_event.is_set():
                        detail = "connection shutdown interrupted the handshake"
                    return fail(
                        command, expected_status,
                        received_status=received_status, detail=detail,
                    )
                return True
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._mark_disconnected(exc, expected_connection=connection)
                return fail(
                    command, expected_status,
                    detail=f"{type(exc).__name__}: {exc}",
                )
            finally:
                with self._ack_lock:
                    self._pending_acks.pop(command_id, None)

        # STOP centers steering and establishes the MCU-side motion latch.
        if not send_and_wait("stop", "STOPPED"):
            return False

        # Do not send control-protocol commands to a stale or unrelated board.
        # Older firmware can route an unknown command into the pulse parser,
        # where it is rejected for a missing host heartbeat. Require an
        # explicit versioned startup banner before continuing the handshake.
        protocol_version = self._firmware_protocol_version
        required_version = self.REQUIRED_FIRMWARE_PROTOCOL_VERSION
        if protocol_version is None:
            self._record_connection_failure(
                "firmware protocol mismatch: the connected board did not "
                f"advertise protocol={required_version} in its FW ROBOT_MCU "
                "startup banner; upload the current arduino/main/main.ino "
                "firmware before starting the Python runtime"
            )
            logger.error(
                "Arduino firmware compatibility check failed: expected "
                "protocol >= %s, received no protocol version; banner=%r",
                required_version, self._firmware_banner,
            )
            return False
        if protocol_version < required_version:
            self._record_connection_failure(
                f"firmware protocol mismatch: board protocol={protocol_version}, "
                f"required protocol>={required_version}; upload the current "
                "arduino/main/main.ino firmware"
            )
            logger.error(
                "Arduino firmware is too old: protocol=%s, required>=%s",
                protocol_version, required_version,
            )
            return False

        if not send_and_wait("control lease enable", "CONTROL_LEASE_ENABLED"):
            return False

        # Enabling the lease invalidates any progress timestamp from the previous
        # serial generation. The first fresh runtime control cycle must renew it.
        with self._control_progress_lock:
            self._last_control_progress_at = None
        return True

    def _mark_disconnected(self, error=None, expected_connection=None):
        with self._serial_lock:
            connection = self.serial_connection
            if expected_connection is not None and connection is not expected_connection:
                return

            self.serial_connection = None
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass

            self._set_state(self.DISCONNECTED, error)
        with self._ack_lock:
            for pending in self._pending_acks.values():
                pending["event"].set()
        self._request_reconnect()

    def _reader_loop(self):
        while not self._stop_event.is_set():
            if not self.enabled:
                return

            if not self.connected:
                time.sleep(0.05)
                continue

            try:
                with self._serial_lock:
                    connection = self.serial_connection
                    waiting = connection.in_waiting if connection and connection.is_open else 0
                    if waiting <= 0:
                        data = b""
                    else:
                        # Bound each reader pass so a telemetry burst cannot monopolize
                        # this thread indefinitely.
                        data = connection.read(min(waiting, 4096))

                if data:
                    self._consume_bytes(data)
                else:
                    time.sleep(0.002)
            except (serial.SerialException, OSError) as exc:
                self._mark_disconnected(exc, expected_connection=connection)
            except Exception as exc:
                logger.exception("Arduino telemetry reader failed")
                self._mark_disconnected(exc, expected_connection=connection)

    def _ensure_reader_started(self):
        if self._reader_thread is None:
            self._reader_thread = threading.Thread(
                target=self._reader_loop,
                name="arduino-telemetry",
                daemon=True,
            )
            self._reader_thread.start()

    def _consume_bytes(self, data):
        if self._rx_discarding_line:
            newline = data.find(b"\n")
            if newline < 0:
                return
            self._rx_discarding_line = False
            data = data[newline + 1:]
        self._rx_buffer.extend(data)
        while True:
            newline = self._rx_buffer.find(b"\n")
            if newline < 0:
                if len(self._rx_buffer) > self._max_telemetry_line_bytes:
                    self._rx_buffer.clear()
                    self._rx_discarding_line = True
                    with self._telemetry_lock:
                        self._telemetry_dropped_lines += 1
                break

            if newline > self._max_telemetry_line_bytes:
                del self._rx_buffer[:newline + 1]
                with self._telemetry_lock:
                    self._telemetry_dropped_lines += 1
                continue

            raw = bytes(self._rx_buffer[:newline])
            del self._rx_buffer[:newline + 1]
            line = raw.rstrip(b"\r").decode("utf-8", errors="replace").strip()
            if not line:
                continue

            if line.startswith("FW ROBOT_MCU "):
                protocol_match = re.search(r"(?:^|\s)protocol=(\d+)(?:\s|$)", line)
                with self._state_lock:
                    self._firmware_banner = line
                    self._firmware_protocol_version = (
                        int(protocol_match.group(1)) if protocol_match else None
                    )

            self._update_firmware_faults(line)
            parts = line.split()
            pending_ack_event = None
            if len(parts) == 3 and parts[0] == "ACK" and parts[1].isdigit():
                with self._ack_lock:
                    pending = self._pending_acks.get(int(parts[1]))
                    if pending is not None:
                        pending["status"] = parts[2]
                        if parts[2] == "STOPPED":
                            with self._state_lock:
                                self._last_stop_acknowledged = True
                        pending_ack_event = pending["event"]

            # Store the descriptive firmware line before waking a command
            # waiter on the correlated ACK. This prevents a race where the
            # caller sees REJECTED before "PWM REJECTED CONTROL PROGRESS" or
            # "FRONT SENSOR DIAG" has entered the telemetry buffer.
            with self._telemetry_lock:
                received_at = time.monotonic()
                self._telemetry_lines_received += 1
                self._telemetry_bytes_received += len(raw) + 1
                self._last_telemetry_at = received_at
                if len(self._telemetry) == self._telemetry.maxlen:
                    self._telemetry_dropped_lines += 1
                self._telemetry.append(line)
                self._telemetry_records.append({"line": line, "received_at": received_at})

            if pending_ack_event is not None:
                pending_ack_event.set()

            if self._print_telemetry:
                print(f"[Arduino] {line}", flush=True)

    def _update_firmware_faults(self, line):
        fault_events = {
            "HOST_WATCHDOG_STOP": ("host_watchdog",),
            "CONTROL_PROGRESS_WATCHDOG_STOP": (
                "host_watchdog", "control_progress",
            ),
            "PULSE_STARTUP_FAULT": ("pulse",),
            "PULSE_PROGRESS_FAULT": ("pulse",),
            "DIRECT_MOTOR_START_FAULT": ("direct_motor_start",),
            "HARDWARE_FORCE_STOP": ("hardware_estop",),
            "HARDWARE_FORCE_STOP_RESUME_REQUIRES_HOST_RELEASE": (
                "hardware_resume_required",
            ),
            "FRONT_SENSOR_INVALID_STOP": ("front_sensor",),
            "ADAPTIVE FRONT SENSOR INVALID STOP": (
                "front_sensor", "adaptive_emergency", "host_watchdog"
            ),
            "ADAPTIVE EMERGENCY STOP": ("adaptive_emergency",),
        }
        reset_events = {
            "HOST_WATCHDOG_RESET": ("host_watchdog", "control_progress"),
            "PULSE_FAULT_RESET": ("pulse",),
            "FRONT_SENSOR_RESET": ("front_sensor",),
            "LANE ADAPTIVE RELEASE ACK": ("adaptive_emergency",),
            "MOTION ENABLED": ("direct_motor_start", "hardware_resume_required"),
            "HARDWARE_FORCE_STOP_RESUMED": (
                "hardware_estop", "hardware_resume_required",
            ),
            "HARDWARE_FORCE_STOP_RESUME_REQUIRES_HOST_RELEASE": (
                "hardware_estop",
            ),
        }
        with self._firmware_fault_lock:
            for fault in fault_events.get(line, ()):
                self._firmware_faults.add(fault)
            for reset in reset_events.get(line, ()):
                self._firmware_faults.discard(reset)

    def firmware_faults_snapshot(self):
        with self._firmware_fault_lock:
            return sorted(self._firmware_faults)

    def send_safety_recovery_command(self, command, timeout=1.0):
        """Send an allow-listed, command-ID-correlated firmware latch reset."""
        protocol = {
            "watchdog reset": "WATCHDOG_RESET",
            "pulse fault reset": "PULSE_FAULT_RESET",
            "front sensor reset": "FRONT_SENSOR_RESET",
            "lane adaptive release": "ADAPTIVE_EMERGENCY_RELEASED",
        }
        command = str(command).strip().lower()
        expected_status = protocol.get(command)
        if expected_status is None or not self.automatic_commands_enabled:
            return False
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(timeout):
            return False
        timeout = max(0.05, min(timeout, 3.0))
        if not self._safety_recovery_lock.acquire(timeout=min(timeout, 0.25)):
            return False
        try:
            # The MCU ACK must contain this command's ID. Delayed or buffered
            # textual telemetry from an earlier reset cannot satisfy this call.
            return self.send_confirmed_command(
                command, expected_status, timeout=timeout
            )
        finally:
            self._safety_recovery_lock.release()

    def _send_heartbeat(self):
        return self._send_serial_command(b"heartbeat\n")

    def report_control_progress(self):
        """Renew the MCU motion lease after a completed, fresh control cycle.

        This signal is independent from the background serial heartbeat and is
        called by the physical mode loop, never by the communication thread.
        It remains available when automatic actuator commands are disabled.
        """
        if not self.connected:
            return False
        now = time.monotonic()
        with self._control_progress_lock:
            interval = max(0.05, self.heartbeat_interval)
            if (
                self._last_control_progress_at is not None
                and now - self._last_control_progress_at < interval
            ):
                return True
            if not self._send_serial_command(b"control progress\n"):
                return False
            self._last_control_progress_at = now
            return True

    def _heartbeat_loop(self):
        while not self._stop_event.is_set():
            self._send_heartbeat()
            self._stop_event.wait(self.heartbeat_interval)

    def set_automatic_commands_enabled(self, enabled):
        """Enable or suppress ordinary Python-generated serial commands."""
        self.automatic_commands_enabled = bool(enabled)
        return self.automatic_commands_enabled

    @if_is_not_windows
    def send_command(self, command):
        """Send an ordinary runtime command, subject to the automatic-command gate."""
        if not self.automatic_commands_enabled:
            return False
        return self._send_serial_command(command)

    @if_is_not_windows
    def send_custom_command(self, command):
        """Send an explicit Stream-terminal command even when automatic sends are disabled."""
        return self._send_serial_command(command)

    def send_confirmed_command(self, command, expected_status, timeout=0.5):
        """Send a correlated command only when automatic serial commands are enabled."""
        self._confirmed_ack_local.value = None
        if not self.automatic_commands_enabled:
            return False
        # Reverse braking is bounded by the firmware's 1.8 s maximum. Allow a
        # normal STOP/neutral request to receive its ACK after the brake cycle
        # without an early host timeout and an unnecessary duplicate command.
        if str(command).strip().lower() in {"stop", "pwm 0", "motor 0"}:
            timeout = max(float(timeout), 2.1)
        return self._send_confirmed_command(command, expected_status, timeout)

    def send_lane_manual_safety(self, timeout=0.5):
        """Disable firmware ultrasonic lane automation without enabling motion.

        This allow-listed safety command is permitted even when ordinary
        automatic Arduino commands are disabled. No route is configured and
        lane-auto is never enabled by this method.
        """
        return self._send_confirmed_command("lane manual", "LANE_MANUAL", timeout)

    def configure_front_sensor_guard(self, enabled, timeout=0.75):
        """Apply the front ultrasonic interlock setting with a correlated ACK.

        It is an allow-listed configuration command, not a motion command, and
        remains available when ordinary automatic Arduino sends are disabled.
        """
        if not isinstance(enabled, bool):
            return False
        if not self._front_sensor_config_lock.acquire(timeout=0.25):
            return False
        try:
            command = "front sensor gate on" if enabled else "front sensor gate off"
            expected = "FRONT_SENSOR_GATE_ON" if enabled else "FRONT_SENSOR_GATE_OFF"
            return self._send_confirmed_command(command, expected, timeout)
        finally:
            self._front_sensor_config_lock.release()

    def configure_reverse_braking(self, enabled, timeout=0.75):
        """Synchronize opt-in reverse braking with the MCU using a correlated ACK.

        This is a configuration command, not a motion command. It remains
        available while ordinary automatic Arduino commands are disabled.
        """
        if not isinstance(enabled, bool):
            return False
        if not self._reverse_braking_config_lock.acquire(timeout=0.25):
            return False
        try:
            command = "set reverse braking" if enabled else "unset reverse braking"
            expected = (
                "REVERSE_BRAKING_ENABLED"
                if enabled else "REVERSE_BRAKING_DISABLED"
            )
            return self._send_confirmed_command(command, expected, timeout)
        finally:
            self._reverse_braking_config_lock.release()

    @property
    def last_confirmed_acknowledgement(self):
        """Return this thread's most recent correlated command acknowledgement."""
        acknowledgement = getattr(self._confirmed_ack_local, "value", None)
        return dict(acknowledgement) if acknowledgement is not None else None

    def _send_confirmed_command(self, command, expected_status, timeout):
        self._confirmed_ack_local.value = None
        try:
            timeout = float(timeout)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(timeout):
            return False
        timeout = max(0.01, min(timeout, 5.0))
        if not isinstance(expected_status, str) or not expected_status.strip():
            return False
        with self._ack_lock:
            command_id = self._next_ack_id
            self._next_ack_id = 1 if command_id >= 999999999 else command_id + 1
            pending = {"event": threading.Event(), "status": None}
            self._pending_acks[command_id] = pending
        try:
            transmitted_at = time.monotonic()
            transmitted = self._send_serial_command(
                f"@{command_id} {command}\n"
            )
            if not transmitted:
                logger.warning(
                    "Arduino command %r (ACK id=%s) was not transmitted; "
                    "connection_state=%s",
                    command, command_id, self.state,
                )
                return False

            acknowledged = pending["event"].wait(timeout)
            received_status = pending["status"]
            if not acknowledged and received_status is None and self._is_safe_to_retry_confirmed_command(command):
                # Retrying an absolute setpoint or STOP cannot enqueue a second
                # movement sequence. Reuse the same ID so a delayed first ACK
                # and the retransmission ACK are equivalent to this caller.
                logger.warning(
                    "Arduino command %r (ACK id=%s) timed out waiting for %s "
                    "after %.3fs; retrying the idempotent command once",
                    command, command_id, expected_status, timeout,
                )
                if self._send_serial_command(f"@{command_id} {command}\n"):
                    acknowledged = pending["event"].wait(timeout)
                    received_status = pending["status"]
            diagnostic_keywords = (
                "REJECTED", "BLOCKED", "STALE", "FAULT", "FRONT SENSOR",
                "WATCHDOG", "MOTION ENABLE",
            )
            diagnostic_lines = []
            if received_status != expected_status:
                for record in self.telemetry_records():
                    if not isinstance(record, dict):
                        continue
                    try:
                        received_at = float(record.get("received_at", 0.0))
                    except (TypeError, ValueError, OverflowError):
                        continue
                    if received_at < transmitted_at:
                        continue
                    line = str(record.get("line", "")).strip()
                    upper_line = line.upper()
                    if line and any(key in upper_line for key in diagnostic_keywords):
                        diagnostic_lines.append(line[:240])
                diagnostic_lines = diagnostic_lines[-8:]

            self._confirmed_ack_local.value = {
                "command_id": command_id,
                "command": str(command).strip(),
                "status": received_status,
                "received_at": time.monotonic(),
                "diagnostics": list(diagnostic_lines),
            }
            if received_status != expected_status:
                if received_status is None and not acknowledged:
                    logger.warning(
                        "Arduino command %r (ACK id=%s) timed out waiting for "
                        "%s after %.3fs",
                        command, command_id, expected_status, timeout,
                    )
                elif received_status is None:
                    logger.warning(
                        "Arduino command %r (ACK id=%s) lost its acknowledgement "
                        "wait before receiving %s",
                        command, command_id, expected_status,
                    )
                else:
                    logger.warning(
                        "Arduino command %r (ACK id=%s) was rejected: "
                        "expected %s, received %s; firmware diagnostics: %s",
                        command,
                        command_id,
                        expected_status,
                        received_status,
                        " | ".join(diagnostic_lines)
                        if diagnostic_lines else
                        "no correlated rejection detail was received before the ACK",
                    )
                    if (
                        str(command).strip().lower() == "motion enable"
                        and received_status == "REJECTED"
                    ):
                        logger.warning(
                            "Firmware motion-enable interlock diagnostics: %r",
                            self.telemetry_snapshot(limit=8),
                        )
            return received_status == expected_status
        finally:
            with self._ack_lock:
                self._pending_acks.pop(command_id, None)

    @staticmethod
    def _is_safe_to_retry_confirmed_command(command):
        """Return whether a retry is an idempotent absolute command."""
        command = str(command).strip().lower()
        if command == "stop" or command in {
            "set reverse braking",
            "unset reverse braking",
        }:
            return True
        return bool(re.fullmatch(r"(?:motor|pwm|servo)\s+-?\d+", command))

    def _send_serial_command(self, command):
        if not self.enabled:
            return False

        if isinstance(command, str):
            command = command.encode()

        self._ensure_reader_started()

        with self._state_lock:
            if self._state != self.CONNECTED:
                self._request_reconnect()
                return False
            generation = self._connection_generation
        verb = command.strip().lower()
        if verb.startswith(b"@"):
            verb = verb.partition(b" ")[2].strip()
        if verb == b"stop":
            # Any new STOP attempt invalidates the previous acknowledgement
            # until this exact command receives its own correlated STOPPED ACK.
            with self._state_lock:
                self._last_stop_acknowledged = False
        priority = verb in {b"stop", b"heartbeat", b"control progress"}
        if priority:
            with self._priority_lock:
                self._priority_writers += 1
        connection = None
        write_deadline = time.monotonic() + self.command_write_timeout * 2
        try:
            while not self._stop_event.is_set():
                remaining = write_deadline - time.monotonic()
                if remaining <= 0:
                    return False
                if not self._serial_lock.acquire(timeout=remaining):
                    return False

                wait_for_priority = False
                try:
                    with self._priority_lock:
                        wait_for_priority = bool(
                            not priority and self._priority_writers
                        )
                    if wait_for_priority:
                        # A heartbeat/STOP already owns the write priority.
                        # Yield the serial lock so it can go first, then retry
                        # instead of dropping a valid steering/motor command.
                        pass
                    elif (
                        self._stop_event.is_set()
                        or not self.connected
                        or generation != self.connection_generation
                    ):
                        return False
                    else:
                        connection = self.serial_connection
                        if connection is None or not connection.is_open:
                            raise serial.SerialException(
                                "Arduino connection is not open"
                            )
                        self._write_all(connection, command)
                        return True
                except (serial.SerialException, OSError, TimeoutError) as exc:
                    self._mark_disconnected(
                        exc, expected_connection=connection
                    )
                    return False
                finally:
                    self._serial_lock.release()

                # Let queued priority writers send. The wait is bounded by the
                # same write deadline as acquiring the serial lock.
                remaining = write_deadline - time.monotonic()
                if remaining > 0:
                    self._stop_event.wait(min(0.001, remaining))
            return False
        finally:
            if priority:
                with self._priority_lock:
                    self._priority_writers -= 1

    @staticmethod
    def _write_all(connection, command):
        if connection.write(command) != len(command):
            raise serial.SerialTimeoutException("Incomplete Arduino command write")

    @if_is_not_windows
    def read_command(self):
        """Compatibility API: return the newest buffered telemetry line only."""
        if not self.enabled:
            return ""
        lines = self.telemetry_snapshot(1)
        return lines[-1] if lines else ""

    @if_is_not_windows
    def close(self):
        self._stop_event.set()
        self._reconnect_requested.set()

        # Do not leave a controller blocked until its ACK timeout after shutdown.
        with self._ack_lock:
            for pending in self._pending_acks.values():
                pending["status"] = None
                pending["event"].set()

        with self._serial_lock:
            connection = self.serial_connection
            self.serial_connection = None
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    logger.exception("Failed to close Arduino serial connection")

        for thread in (
            self._reader_thread,
            self._reconnect_thread,
            self._heartbeat_thread,
        ):
            if thread and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.0)

        self._set_state(self.DISCONNECTED)
