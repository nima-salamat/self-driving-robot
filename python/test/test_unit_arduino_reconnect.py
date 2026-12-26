import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import sys
sys.path.insert(0, "python")

from arduino.arduino_connection import ArduinoConnection
from controller.actuation import ControllerActuationMixin


class FakeSerial:
    def __init__(self, fail_safe_state=False):
        self.is_open = True
        self.writes = []
        self._read_buffer = bytearray()
        self.fail_safe_state = fail_safe_state

    @property
    def in_waiting(self):
        return len(self._read_buffer)

    def write(self, data):
        if self.fail_safe_state:
            self.fail_safe_state = False
            raise OSError("simulated safe-state failure")
        self.writes.append(data)
        return len(data)

    def flush(self):
        return None

    def read(self, size):
        count = min(max(0, int(size)), len(self._read_buffer))
        data = bytes(self._read_buffer[:count])
        del self._read_buffer[:count]
        return data

    def close(self):
        self.is_open = False


class StopAckSerial(FakeSerial):
    """Fake current MCU with a versioned banner and correlated command ACKs."""

    def __init__(self, fail_safe_state=False):
        super().__init__(fail_safe_state=fail_safe_state)
        self._read_buffer.extend(b"FW ROBOT_MCU protocol=2 boot\n")

    def write(self, data):
        written = super().write(data)
        if data.endswith(b"\n"):
            command = data.decode("ascii").strip()
            if command.startswith("@"):
                command_id, body = command.split(maxsplit=1)
                if body == "stop":
                    status = "STOPPED"
                elif body == "control lease enable":
                    status = "CONTROL_LEASE_ENABLED"
                elif body == "set reverse braking":
                    status = "REVERSE_BRAKING_ENABLED"
                elif body == "unset reverse braking":
                    status = "REVERSE_BRAKING_DISABLED"
                else:
                    status = None
                if status is not None:
                    self._read_buffer.extend(
                        f"ACK {command_id[1:]} {status}\n".encode("ascii")
                    )
        return written


class LegacyStopAckSerial(FakeSerial):
    """Older MCU accepts STOP but has no versioned protocol banner."""

    def write(self, data):
        written = super().write(data)
        if data.endswith(b"\n"):
            command = data.decode("ascii").strip()
            if command.startswith("@"):
                command_id, body = command.split(maxsplit=1)
                if body == "stop":
                    self._read_buffer.extend(
                        f"ACK {command_id[1:]} STOPPED\n".encode("ascii")
                    )
        return written


class RetryableAckSerial(FakeSerial):
    """Fake MCU ignores the first write and ACKs the retry with the same ID."""

    def __init__(self):
        super().__init__()
        self.command_writes = 0

    def write(self, data):
        written = super().write(data)
        if data.endswith(b"\n") and data.startswith(b"@"):
            self.command_writes += 1
            if self.command_writes >= 2:
                command_id = data.decode("ascii").strip().split(maxsplit=1)[0][1:]
                self._read_buffer.extend(
                    f"ACK {command_id} PWM_APPLIED\n".encode("ascii")
                )
        return written


class FrontSensorBlockAckSerial(FakeSerial):
    """Fake MCU that reports a correlated front-sensor interlock."""

    def write(self, data):
        written = super().write(data)
        if data.endswith(b"\n"):
            command = data.decode("ascii").strip()
            if command.startswith("@"):
                command_id, body = command.split(maxsplit=1)
                if body.startswith(("pwm ", "motor ")):
                    self._read_buffer.extend(
                        f"ACK {command_id[1:]} FRONT_SENSOR_BLOCKED\n".encode("ascii")
                    )
        return written


class AckSequenceConnection:
    def __init__(self, statuses):
        self.connected = True
        self.statuses = list(statuses)
        self.sent = []
        self.last_confirmed_acknowledgement = None

    def send_confirmed_command(self, command, expected_status):
        status = self.statuses.pop(0)
        self.sent.append(command)
        self.last_confirmed_acknowledgement = {
            "command_id": len(self.sent),
            "command": command,
            "status": status,
            "received_at": 0.0,
        }
        return status == expected_status


class PwmControllerHarness(ControllerActuationMixin):
    def __init__(self, statuses):
        self.motion_inhibited = False
        self._motion_release_required = False
        self.without_arduino = False
        self.config = SimpleNamespace(
            MOTOR_COMMAND_REFRESH_INTERVAL=0.0,
            MOTOR_FRONT_SENSOR_RETRY_INTERVAL=0.25,
        )
        self.connection = AckSequenceConnection(statuses)
        self.current_pwm = 0
        self.min_servo_angle = 55
        self.max_servo_angle = 125
        self.current_angle = 95
        self.last_angle = None
        self._last_motor_command_at = None
        self.last_motor_interlock = None
        self._last_motor_interlock_attempt_at = None
        self._last_command_deferred = False

    def _sync_connection_state(self):
        return None

    def _send_command(self, command, *, expected_ack=None, **_kwargs):
        return self.connection.send_confirmed_command(command, expected_ack)


class ArduinoReconnectTests(unittest.TestCase):
    def test_reverse_braking_configuration_uses_correlated_startup_commands(self):
        serial = StopAckSerial()
        connection = ArduinoConnection(enabled=False, heartbeat_interval=1.0)
        connection.serial_connection = serial
        connection.enabled = True
        connection._set_state(ArduinoConnection.CONNECTED)
        try:
            self.assertTrue(connection.configure_reverse_braking(True))
            self.assertEqual(
                connection.last_confirmed_acknowledgement["status"],
                "REVERSE_BRAKING_ENABLED",
            )
            self.assertTrue(connection.configure_reverse_braking(False))
            self.assertEqual(
                connection.last_confirmed_acknowledgement["status"],
                "REVERSE_BRAKING_DISABLED",
            )
            commands = [item.decode("ascii").strip().split(" ", 1)[1] for item in serial.writes]
            self.assertEqual(commands, [
                "set reverse braking",
                "unset reverse braking",
            ])
        finally:
            connection._stop_event.set()
            if connection._reader_thread is not None:
                connection._reader_thread.join(timeout=1.0)
            serial.close()

    def test_front_sensor_block_ack_is_preserved_as_correlated_status(self):
        serial = FrontSensorBlockAckSerial()
        connection = ArduinoConnection(enabled=False, heartbeat_interval=1.0)
        connection.serial_connection = serial
        connection.enabled = True
        connection._set_state(ArduinoConnection.CONNECTED)
        try:
            self.assertFalse(
                connection.send_confirmed_command("pwm 10", "PWM_APPLIED")
            )
            acknowledgement = connection.last_confirmed_acknowledgement
            self.assertIsNotNone(acknowledgement)
            self.assertEqual(acknowledgement["command"], "pwm 10")
            self.assertEqual(acknowledgement["status"], "FRONT_SENSOR_BLOCKED")
        finally:
            connection._stop_event.set()
            if connection._reader_thread is not None:
                connection._reader_thread.join(timeout=1.0)
            serial.close()

    def test_idempotent_motor_command_retries_once_with_the_same_ack_id(self):
        serial = RetryableAckSerial()
        connection = ArduinoConnection(enabled=False, heartbeat_interval=1.0)
        connection.serial_connection = serial
        connection.enabled = True
        connection._set_state(ArduinoConnection.CONNECTED)
        try:
            self.assertTrue(
                connection.send_confirmed_command(
                    "pwm 10", "PWM_APPLIED", timeout=0.02
                )
            )
            self.assertEqual(len(serial.writes), 2)
            first_id = serial.writes[0].decode("ascii").split(maxsplit=1)[0]
            second_id = serial.writes[1].decode("ascii").split(maxsplit=1)[0]
            self.assertEqual(first_id, second_id)
        finally:
            connection._stop_event.set()
            if connection._reader_thread is not None:
                connection._reader_thread.join(timeout=1.0)
            serial.close()

    def test_servo_command_is_deferred_without_updating_cached_angle(self):
        controller = PwmControllerHarness(["BUSY_SEQUENCE"])

        self.assertTrue(controller.set_angle(110))

        self.assertEqual(controller.connection.sent, ["servo 110"])
        self.assertTrue(controller._last_command_deferred)
        self.assertIsNone(controller.last_angle)
        self.assertEqual(controller.current_angle, 95)

    def test_pwm_sequence_busy_is_deferred_without_becoming_a_fault(self):
        controller = PwmControllerHarness(["BUSY_SEQUENCE"])

        self.assertTrue(controller.set_pwm(100))
        self.assertEqual(controller.connection.sent, ["pwm 100"])
        self.assertTrue(controller._last_command_deferred)
        self.assertEqual(controller.current_pwm, 0)
        self.assertIsNone(controller.last_motor_interlock)

    def test_zero_pwm_is_neutral_not_an_emergency_stop(self):
        controller = PwmControllerHarness(["PWM_APPLIED"])
        controller.current_pwm = 120

        self.assertTrue(controller.set_pwm(0))

        self.assertEqual(controller.connection.sent, ["pwm 0"])
        self.assertFalse(controller._motion_release_required)
        self.assertEqual(controller.current_pwm, 0)

    def test_motor_front_sensor_retry_is_rate_limited_then_recovers(self):
        controller = PwmControllerHarness(
            ["FRONT_SENSOR_BLOCKED", "PWM_APPLIED"]
        )
        with patch(
            "controller.actuation.time.monotonic",
            side_effect=[10.0, 10.1, 10.3, 10.31],
        ):
            self.assertFalse(controller.set_pwm(100))
            self.assertEqual(controller.last_motor_interlock, "front_sensor")
            # A rapid retry is suppressed locally; it does not flood serial.
            self.assertFalse(controller.set_pwm(100))
            self.assertEqual(controller.connection.sent, ["pwm 100"])
            # After the retry window, the same motor command is sent again.
            self.assertTrue(controller.set_pwm(100))

        self.assertEqual(
            controller.connection.sent,
            ["pwm 100", "pwm 100"],
        )
        self.assertEqual(controller.current_pwm, 100)
        self.assertIsNone(controller.last_motor_interlock)

    def test_ordinary_command_waits_for_priority_heartbeat_writer(self):
        """A periodic heartbeat must not cause a motor command to be dropped."""
        serial = FakeSerial()
        connection = ArduinoConnection(
            enabled=False,
            command_write_timeout=0.1,
            heartbeat_interval=1.0,
        )
        connection.serial_connection = serial
        connection.enabled = True
        connection._set_state(ArduinoConnection.CONNECTED)
        with connection._priority_lock:
            connection._priority_writers = 1

        priority_finished = threading.Event()

        def finish_heartbeat_write():
            time.sleep(0.025)
            with connection._serial_lock:
                serial.write(b"heartbeat\n")
            with connection._priority_lock:
                connection._priority_writers -= 1
            priority_finished.set()

        worker = threading.Thread(target=finish_heartbeat_write)
        worker.start()
        started = time.monotonic()
        try:
            self.assertTrue(
                connection._send_serial_command(b"@42 pwm 10\n")
            )
            self.assertTrue(priority_finished.is_set())
            self.assertGreaterEqual(time.monotonic() - started, 0.015)
            self.assertEqual(
                serial.writes,
                [b"heartbeat\n", b"@42 pwm 10\n"],
            )
        finally:
            worker.join(timeout=1.0)
            connection._stop_event.set()
            if connection._reader_thread is not None:
                connection._reader_thread.join(timeout=1.0)
            serial.close()

    def test_firmware_fault_events_track_direct_motor_and_hardware_estop(self):
        connection = ArduinoConnection(enabled=False)
        try:
            connection._update_firmware_faults("DIRECT_MOTOR_START_FAULT")
            connection._update_firmware_faults("HARDWARE_FORCE_STOP")
            self.assertEqual(
                connection.firmware_faults_snapshot(),
                ["direct_motor_start", "hardware_estop"],
            )
            connection._update_firmware_faults(
                "HARDWARE_FORCE_STOP_RESUME_REQUIRES_HOST_RELEASE"
            )
            self.assertEqual(
                connection.firmware_faults_snapshot(),
                ["direct_motor_start", "hardware_resume_required"],
            )
            connection._update_firmware_faults("MOTION ENABLED")
            self.assertEqual(connection.firmware_faults_snapshot(), [])
        finally:
            connection.close()

    def test_control_progress_is_separate_from_heartbeat_and_throttled(self):
        serial = FakeSerial()
        connection = ArduinoConnection(enabled=False, heartbeat_interval=0.1)
        connection.serial_connection = serial
        connection.enabled = True
        connection._set_state(ArduinoConnection.CONNECTED)
        try:
            with patch.object(connection, "_ensure_reader_started", return_value=None):
                self.assertTrue(connection.report_control_progress())
                self.assertEqual(serial.writes, [b"control progress\n"])

                # Communication heartbeat does not renew or replace the motion lease.
                self.assertTrue(connection._send_heartbeat())
                self.assertEqual(
                    serial.writes,
                    [b"control progress\n", b"heartbeat\n"],
                )

                # A second progress call inside the lease interval is coalesced.
                self.assertTrue(connection.report_control_progress())
                self.assertEqual(
                    serial.writes,
                    [b"control progress\n", b"heartbeat\n"],
                )

                connection._last_control_progress_at -= 0.2
                self.assertTrue(connection.report_control_progress())
                self.assertEqual(
                    serial.writes,
                    [
                        b"control progress\n",
                        b"heartbeat\n",
                        b"control progress\n",
                    ],
                )
        finally:
            connection.enabled = False
            connection.close.__wrapped__(connection)

    def test_control_progress_watchdog_fault_requires_watchdog_reset(self):
        connection = ArduinoConnection(enabled=False)
        connection._update_firmware_faults("CONTROL_PROGRESS_WATCHDOG_STOP")
        self.assertEqual(
            connection.firmware_faults_snapshot(),
            ["control_progress", "host_watchdog"],
        )

        # A motion-enabled telemetry event is not enough to clear the watchdog.
        connection._update_firmware_faults("MOTION ENABLED")
        self.assertEqual(
            connection.firmware_faults_snapshot(),
            ["control_progress", "host_watchdog"],
        )
        connection._update_firmware_faults("HOST_WATCHDOG_RESET")
        self.assertEqual(connection.firmware_faults_snapshot(), [])

    def test_safe_state_handshake_sends_a_real_newline_terminated_stop(self):
        serial = StopAckSerial()
        connection = ArduinoConnection(enabled=False)
        connection.serial_connection = serial
        try:
            self.assertTrue(connection._establish_safe_state())
            self.assertEqual(
                serial.writes,
                [b"@1 stop\n", b"@2 control lease enable\n"],
            )
            self.assertTrue(connection._last_stop_acknowledged)
            self.assertIsNone(connection._last_control_progress_at)
        finally:
            connection._stop_event.set()
            serial.close()

    def test_safe_state_handshake_rejects_unversioned_old_firmware_before_lease_command(self):
        serial = LegacyStopAckSerial()
        connection = ArduinoConnection(enabled=False, timeout=0.01, reconnect_timeout=0.01)
        connection.serial_connection = serial
        try:
            self.assertFalse(connection._establish_safe_state())
            diagnostics = connection.connection_diagnostics()
            self.assertIsNone(diagnostics["firmware_protocol_version"])
            self.assertIn("did not advertise protocol=2",
                          diagnostics["last_connection_failure"])
            self.assertEqual(serial.writes, [b"@1 stop\\n"])
        finally:
            connection._stop_event.set()
            serial.close()

    def test_safe_state_handshake_reports_missing_firmware_ack(self):
        serial = FakeSerial()
        connection = ArduinoConnection(
            enabled=False, timeout=0.01, reconnect_timeout=0.01
        )
        connection.serial_connection = serial
        connection._consume_bytes(b"FW ROBOT_MCU protocol=2 boot\\n")
        try:
            self.assertFalse(connection._establish_safe_state())
            diagnostics = connection.connection_diagnostics()
            self.assertEqual(diagnostics["port"], "/dev/ttyUSB0")
            self.assertEqual(diagnostics["state"], ArduinoConnection.DISCONNECTED)
            self.assertEqual(diagnostics["firmware_protocol_version"], 2)
            self.assertIn("expected STOPPED, received no ACK",
                          diagnostics["last_connection_failure"])
            self.assertEqual(
                diagnostics["recent_firmware_lines"],
                ["FW ROBOT_MCU protocol=2 boot"],
            )
            self.assertEqual(serial.writes, [b"@1 stop\n"])
        finally:
            connection._stop_event.set()
            serial.close()

    def test_retries_repeated_open_failures_without_new_commands(self):
        attempts = []
        fake = StopAckSerial()

        def serial_factory(*_args, **_kwargs):
            attempts.append(time.monotonic())
            if len(attempts) <= 3:
                raise OSError("simulated open failure")
            return fake

        with patch(
            "arduino.arduino_connection.serial.SerialException", OSError, create=True
        ), patch(
            "arduino.arduino_connection.serial.Serial",
            side_effect=serial_factory,
            create=True,
        ):
            connection = ArduinoConnection(
                reboot_wait=0,
                reconnect_interval=0.05,
                max_retries=2,
                heartbeat_interval=1,
            )
            try:
                self.assertTrue(connection.wait_until_connected(2.0))
                self.assertEqual(len(attempts), 4)
                self.assertEqual(connection.state, ArduinoConnection.CONNECTED)
                # No send_command() call is made after construction/initial request.
                self.assertEqual(
                    fake.writes,
                    [b"@1 stop\n", b"@2 control lease enable\n"],
                )
            finally:
                connection.close.__wrapped__(connection)

        intervals = [later - earlier for earlier, later in zip(attempts, attempts[1:])]
        self.assertGreaterEqual(intervals[0], 0.035)
        self.assertGreaterEqual(intervals[1], 0.15)
        self.assertLess(max(intervals), 0.7)

    def test_safe_state_failure_is_retried_before_connection_is_exposed(self):
        attempts = []
        serials = [FakeSerial(fail_safe_state=True), StopAckSerial()]

        def serial_factory(*_args, **_kwargs):
            attempts.append(time.monotonic())
            return serials[min(len(attempts) - 1, len(serials) - 1)]

        with patch(
            "arduino.arduino_connection.serial.SerialException", OSError, create=True
        ), patch(
            "arduino.arduino_connection.serial.Serial",
            side_effect=serial_factory,
            create=True,
        ):
            connection = ArduinoConnection(
                reboot_wait=0,
                reconnect_interval=0.05,
                max_retries=3,
                heartbeat_interval=1,
            )
            try:
                self.assertTrue(connection.wait_until_connected(1.0))
                self.assertEqual(len(attempts), 2)
                self.assertFalse(serials[0].is_open)
                self.assertEqual(
                    serials[1].writes,
                    [b"@2 stop\n", b"@3 control lease enable\n"],
                )
            finally:
                connection.close.__wrapped__(connection)

    def test_close_interrupts_retry_backoff_and_joins_worker(self):
        attempted = threading.Event()

        def serial_factory(*_args, **_kwargs):
            attempted.set()
            raise OSError("simulated unavailable device")

        with patch(
            "arduino.arduino_connection.serial.SerialException", OSError, create=True
        ), patch(
            "arduino.arduino_connection.serial.Serial",
            side_effect=serial_factory,
            create=True,
        ):
            connection = ArduinoConnection(
                reboot_wait=0,
                reconnect_interval=0.5,
                max_retries=1,
                heartbeat_interval=1,
            )
            self.assertTrue(attempted.wait(1.0))
            deadline = time.monotonic() + 1.0
            while connection.last_error is None and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertIsNotNone(connection.last_error)
            worker = connection._reconnect_thread
            started = time.monotonic()
            # Exercise the close implementation on Windows too; the public
            # decorator intentionally disables serial operations on that OS.
            connection.close.__wrapped__(connection)

        self.assertLess(time.monotonic() - started, 0.5)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(connection.serial_connection)
        self.assertEqual(connection.state, ArduinoConnection.DISCONNECTED)


if __name__ == "__main__":
    unittest.main()
