import threading
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, "python")

from arduino.arduino_connection import ArduinoConnection


class FakeSerial:
    def __init__(self, *args, **kwargs):
        self.is_open = True
        self.writes = []
        self._read_buffer = bytearray()
        self.in_waiting = 0

    def write(self, data):
        self.writes.append(data)
        if data.endswith(b"\n"):
            command = data.decode("ascii").strip()
            if command.startswith("@"):
                command_id, body = command.split(maxsplit=1)
                status = {
                    "stop": "STOPPED",
                    "control lease enable": "CONTROL_LEASE_ENABLED",
                }.get(body)
                if status:
                    self._read_buffer.extend(
                        f"ACK {command_id[1:]} {status}\n".encode("ascii")
                    )
                    self.in_waiting = len(self._read_buffer)
        return len(data)

    def flush(self):
        return None

    def readline(self):
        if not self._read_buffer:
            return b""
        data = bytes(self._read_buffer)
        self._read_buffer.clear()
        self.in_waiting = 0
        return data

    def read(self, size):
        data = bytes(self._read_buffer[:size])
        del self._read_buffer[:size]
        self.in_waiting = len(self._read_buffer)
        return data

    def close(self):
        self.is_open = False


class SerialAdversarialTests(unittest.TestCase):
    def test_connection_is_not_published_until_safe_state_is_complete(self):
        fake = FakeSerial()
        with patch("arduino.arduino_connection.serial.Serial", return_value=fake):
            connection = ArduinoConnection(enabled=False, reboot_wait=0)
            try:
                self.assertTrue(connection._open_serial())
                self.assertEqual(connection.state, ArduinoConnection.RECONNECTING)
                self.assertFalse(connection.connected)

                connection._consume_bytes(b"FW ROBOT_MCU protocol=2 boot\n")
                self.assertTrue(connection._establish_safe_state())
                self.assertEqual(
                    fake.writes,
                    [b"@1 stop\n", b"@2 control lease enable\n"],
                )
                self.assertFalse(connection.connected)

                connection._set_state(ArduinoConnection.CONNECTED)
                self.assertTrue(connection.connected)
                self.assertTrue(connection.last_stop_acknowledged)
            finally:
                connection.close()

    def test_reconnect_open_aborts_when_shutdown_was_requested(self):
        fake = FakeSerial()
        with patch("arduino.arduino_connection.serial.Serial", return_value=fake):
            connection = ArduinoConnection(enabled=False, reboot_wait=0)
            try:
                connection._stop_event.set()
                self.assertFalse(connection._open_serial())
                self.assertFalse(connection.connected)
                self.assertIsNone(connection.serial_connection)
            finally:
                connection.close()

    def test_telemetry_is_bounded_under_flood(self):
        connection = ArduinoConnection(
            enabled=False,
            telemetry_buffer_size=4,
        )
        try:
            for index in range(1000):
                connection._consume_bytes(f"line-{index}\n".encode())
            self.assertEqual(len(connection.telemetry_snapshot()), 4)
            status = connection.telemetry_status()
            self.assertEqual(status["lines_received"], 1000)
            self.assertEqual(status["buffered_lines"], 4)
            self.assertEqual(status["dropped_lines"], 996)
        finally:
            connection.close()

    def test_partial_telemetry_buffer_has_a_hard_bound(self):
        connection = ArduinoConnection(enabled=False)
        try:
            for _ in range(8):
                connection._consume_bytes(b"x" * 4096)
                self.assertLessEqual(len(connection._rx_buffer), 16384)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()


class SerialGenerationAdversarialTests(unittest.TestCase):
    def test_stale_old_connection_failure_cannot_disconnect_new_connection(self):
        connection = ArduinoConnection(enabled=False)
        try:
            old = FakeSerial()
            new = FakeSerial()
            with connection._serial_lock:
                connection.serial_connection = new
            connection._set_state(ArduinoConnection.CONNECTED)

            connection._mark_disconnected(
                RuntimeError("old connection failed"),
                expected_connection=old,
            )

            self.assertIs(connection.serial_connection, new)
            self.assertEqual(connection.state, ArduinoConnection.CONNECTED)
            self.assertTrue(new.is_open)
        finally:
            connection.close()


class FakeControllerConnection:
    def __init__(self, *args, **kwargs):
        self.enabled = bool(kwargs.get("enabled", True))
        self.connected = self.enabled
        self.closed = False
        self.result = True
        self.last_stop_acknowledged = True
        self.commands = []
        self.confirmed_commands = []
        self.automatic_commands_enabled = kwargs.get("automatic_commands_enabled", True)
        self.safety_commands = []
        self.front_sensor_guard_enabled = None

    def configure_front_sensor_guard(self, enabled):
        self.front_sensor_guard_enabled = bool(enabled)
        return bool(self.result)

    def configure_reverse_braking(self, enabled):
        self.reverse_braking_enabled = bool(enabled)
        return bool(self.result)

    def set_print_telemetry(self, enabled):
        self.print_telemetry = enabled

    def wait_until_connected(self, timeout):
        return self.connected

    def send_command(self, command):
        self.commands.append(command)
        return self.result

    def send_confirmed_command(self, command, expected_status, timeout=0.5):
        self.commands.append(command + "\n")
        self.confirmed_commands.append((command, expected_status))
        return self.result

    def send_lane_manual_safety(self, timeout=0.5):
        self.safety_commands.append(("lane manual", "LANE_MANUAL"))
        return self.result

    def close(self):
        self.closed = True


def make_controller_config(mode="race"):
    import types
    return types.SimpleNamespace(
        MODE=mode,
        KP=1.0,
        KI=0.0,
        KD=0.1,
        KT=0.0,
        OUTPUT_LIMITS=(-80, 80),
        MIN_SERVO_ANGLE=55,
        MAX_SERVO_ANGLE=125,
        SERVO_CENTER=95,
        SERVO_DIRECTION="ltr",
        WITHOUT_ARDUINO=False,
        SERIAL_PORT="/dev/null",
        BAUD_RATE=115200,
        SERIAL_TIMEOUT=0.1,
        SERIAL_MAX_RETRIES=1,
        SERIAL_STARTUP_WAIT=0,
        SERIAL_REBOOT_WAIT=0,
        SERIAL_RECONNECT_INTERVAL=0.5,
        SERIAL_RECONNECT_TIMEOUT=0.1,
        SERIAL_TELEMETRY_BUFFER_SIZE=4,
        READ_ARDUINO_OUTPUT=False,
        MOTOR_COMMAND_REFRESH_INTERVAL=0.1,
        PID_MIN_DT=0.001,
        PID_MAX_DT=0.2,
        PID_DERIVATIVE_FILTER=0.25,
    )


class ControllerAdversarialTests(unittest.TestCase):
    def test_hardcoded_lane_configuration_requires_correlated_firmware_acknowledgements(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            config = make_controller_config("city")
            controller = controller_module.RobotController(config=config)

            self.assertTrue(
                controller.configure_lane_sequences(
                    "b 170 110 70 b 170 80 125",
                    "f 170 70 125 f 170 70 70",
                    persist=True,
                    command_delay_s=0,
                )
            )
            self.assertEqual(
                controller.connection.commands,
                [
                    "lane manual\n",
                    "set left b 170 110 70 b 170 80 125\n",
                    "set right f 170 70 125 f 170 70 70\n",
                    "save\n",
                    "lane auto\n",
                ],
            )
            self.assertEqual(
                controller.connection.confirmed_commands,
                [
                    ("lane manual", "LANE_MANUAL"),
                    ("set left b 170 110 70 b 170 80 125", "LEFT_CONFIG_UPDATED"),
                    ("set right f 170 70 125 f 170 70 70", "RIGHT_CONFIG_UPDATED"),
                    ("save", "LANE_CONFIG_SAVED"),
                    ("lane auto", "LANE_AUTO"),
                ],
            )
            self.assertFalse(
                any(command.startswith("hello\n") or command.startswith("cfg ") for command in controller.connection.commands)
            )

    def test_lane_configuration_stops_when_firmware_does_not_acknowledge(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(config=make_controller_config())
            controller.connection.result = False
            self.assertFalse(
                controller.configure_lane_sequences(
                    "f 170 10 95",
                    "f 170 10 95",
                    command_delay_s=0,
                )
            )
            self.assertEqual(controller.connection.commands, ["lane manual\n"])
            self.assertEqual(
                controller.connection.confirmed_commands,
                [("lane manual", "LANE_MANUAL")],
            )

    def test_lane_configuration_when_automatic_commands_are_disabled_only_requests_lane_manual(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            config = make_controller_config()
            config.SEND_AUTOMATIC_ARDUINO_COMMANDS = False
            controller = controller_module.RobotController(config=config)
            self.assertTrue(
                controller.configure_lane_sequences(
                    "f 170 10 95",
                    "f 170 10 95",
                    persist=True,
                    command_delay_s=0,
                )
            )
            self.assertEqual(controller.connection.safety_commands, [("lane manual", "LANE_MANUAL")])
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(controller.connection.confirmed_commands, [])

    def test_lane_configuration_rejects_sequences_larger_than_firmware_storage(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(config=make_controller_config())
            oversized = " ".join(["f 170 10 95"] * 8)
            self.assertFalse(
                controller.configure_lane_sequences(oversized, "f 170 10 95", command_delay_s=0)
            )
            self.assertEqual(controller.connection.commands, [])

    def test_without_arduino_uses_virtual_actuators_without_serial_writes(self):
        from controller import controller as controller_module

        with patch.object(
            controller_module, "ArduinoConnection", FakeControllerConnection
        ):
            config = make_controller_config("city")
            config.WITHOUT_ARDUINO = True
            controller = controller_module.RobotController(config=config)

            self.assertTrue(controller.without_arduino)
            self.assertFalse(controller.connection.enabled)
            self.assertFalse(controller.connection.connected)
            self.assertTrue(controller.release_motion())

            self.assertTrue(controller.set_angle(105))
            self.assertEqual(controller.last_angle, 105)
            self.assertTrue(controller.set_pwm(80))
            self.assertEqual(controller.current_pwm, 80)

            self.assertTrue(controller.stop(reason="virtual_test_stop"))
            self.assertEqual(controller.current_pwm, 0)
            self.assertTrue(controller.last_command["simulated"])
            self.assertEqual(controller.last_command["execution_mode"], "virtual")
            self.assertIsNone(controller.last_command["firmware_acknowledged"])

            # No Servo, PWM, STOP or other command reaches the disabled
            # ArduinoConnection in --without-arduino mode.
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(controller.connection.confirmed_commands, [])

    def test_without_arduino_does_not_bypass_motion_freshness_validation(self):
        from controller import controller as controller_module

        with patch.object(
            controller_module, "ArduinoConnection", FakeControllerConnection
        ):
            config = make_controller_config("city")
            config.WITHOUT_ARDUINO = True
            controller = controller_module.RobotController(config=config)
            self.assertTrue(controller.release_motion())
            controller.set_motion_safety_context({
                "timestamp_ns": 1,
                "sequence": 1,
                "source_node": "/perception/lane",
                "source_epoch": "stale-frame",
            })

            self.assertFalse(controller.set_angle(105))
            self.assertEqual(
                controller.last_command["blocked_reason"], "source_stale"
            )
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(controller.connection.confirmed_commands, [])

    def test_failed_commands_do_not_poison_actuator_cache(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            config = make_controller_config()
            controller = controller_module.RobotController(config=config)
            controller.connection.result = False

            self.assertFalse(controller.set_angle(110))
            self.assertIsNone(controller.last_angle)
            self.assertFalse(controller.set_pwm(150))
            self.assertEqual(controller.current_pwm, 0)

    def test_unchanged_pwm_is_sent_on_every_control_iteration(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            config = make_controller_config()
            config.MOTOR_COMMAND_REFRESH_INTERVAL = 0.0
            controller = controller_module.RobotController(config=config)
            controller._motion_release_required = False

            for expected_count in (1, 2, 3):
                self.assertTrue(controller.set_pwm(220))
                self.assertEqual(
                    controller.connection.commands.count("pwm 220\n"),
                    expected_count,
                )

    def test_missing_lane_without_prior_angle_establishes_servo_center(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(config=make_controller_config())
            controller._motion_release_required = False

            self.assertTrue(controller.set_angle_by_error(999, "none"))
            self.assertEqual(controller.last_angle, 95)
            self.assertEqual(controller.current_angle, 95)
            self.assertIn("servo 95\n", controller.connection.commands)

            self.assertTrue(controller.set_angle_by_error(999, "none"))
            self.assertEqual(
                controller.connection.commands.count("servo 95\n"),
                1,
            )
            self.assertNotIn("stop\n", controller.connection.commands)

    def test_missing_lane_holds_last_angle_without_sending_stop(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(make_controller_config())
            controller.last_angle = 112
            controller.current_angle = 112
            controller.pid.update(10, now=1.0)

            self.assertTrue(controller.set_angle_by_error(999, "none"))
            self.assertEqual(controller.last_angle, 112)
            self.assertEqual(controller.current_angle, 112)
            self.assertNotIn("stop\n", controller.connection.commands)
            self.assertIsNone(controller.pid._prev_error)

    def test_reconnect_invalidates_cached_actuator_state(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            config = make_controller_config()
            controller = controller_module.RobotController(config=config)
            controller.last_angle = 110
            controller.current_pwm = 150

            controller.connection.connected = False
            controller._sync_connection_state()
            self.assertIsNone(controller.last_angle)
            self.assertEqual(controller.current_pwm, 0)

            controller.connection.connected = True
            controller.connection.commands.clear()
            controller.connection.result = True
            self.assertFalse(controller.set_angle(110))
            self.assertFalse(controller.release_motion())
            self.assertTrue(
                controller.set_motion_inhibited(
                    False, reason="test_reconnect_confirmed"
                )
            )
            self.assertTrue(controller.set_angle(110))
            self.assertIn("motion enable\n", controller.connection.commands)
            self.assertIn("servo 110\n", controller.connection.commands)

    def test_controllers_do_not_leak_configuration_between_modes(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            race = controller_module.RobotController(make_controller_config("race"))
            city = controller_module.RobotController(make_controller_config("city"))

            self.assertIsNot(race, city)
            self.assertIs(race.config.MODE, "race")
            self.assertIs(city.config.MODE, "city")
            self.assertIsNot(race.pid, city.pid)

    def test_stop_resets_pid_state(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(make_controller_config())
            controller.pid.update(10, now=1.0)
            self.assertIsNotNone(controller.pid._prev_error)
            controller.stop()
            self.assertIsNone(controller.pid._prev_error)

    def test_motion_inhibit_blocks_motor_servo_angle_and_pulses(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(make_controller_config())
            controller.set_motion_inhibited(True, reason="traffic_stop")

            self.assertFalse(controller.set_pwm(200))
            self.assertFalse(controller.servo(110))
            self.assertFalse(controller.set_angle(110))
            self.assertFalse(controller.set_angle_by_error(20, "both"))
            self.assertFalse(controller.forward_pulse("f 180 10 90"))
            self.assertFalse(controller.backward_pulse("b 180 10 90"))
            self.assertFalse(controller._send_command("lane auto"))

            # No actuator/maneuver command escaped the controller gate.
            self.assertEqual(controller.connection.commands, [])
            self.assertTrue(controller.stop())
            self.assertEqual(controller.connection.commands, ["stop\n"])

    def test_motion_inhibit_requires_successful_explicit_mcu_unlock(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeControllerConnection):
            controller = controller_module.RobotController(make_controller_config())
            controller.set_motion_inhibited(True, reason="traffic_stop")
            controller.connection.result = False

            self.assertFalse(
                controller.set_motion_inhibited(False, reason="traffic_sign_cleared")
            )
            self.assertTrue(controller.motion_inhibited)
            self.assertFalse(controller.set_pwm(120))

            controller.connection.result = True
            self.assertTrue(
                controller.set_motion_inhibited(False, reason="traffic_sign_cleared")
            )
            self.assertFalse(controller.motion_inhibited)
            self.assertEqual(
                controller.connection.commands,
                ["motion enable\n", "motion enable\n"],
            )
            self.assertTrue(controller.set_pwm(120))
            self.assertEqual(controller.connection.commands[-1], "pwm 120\n")


class SignFreshnessAdversarialTests(unittest.TestCase):
    def test_source_capture_timestamp_survives_async_handoff(self):
        from traffic_sign_detector.async_detector import AsyncSignDetector

        done = threading.Event()

        class FakeDetector:
            def process_frame(self, frame, debug_frame=None):
                done.set()
                return {"label": frame}

        captured_at = time.monotonic() - 0.1
        worker = AsyncSignDetector(FakeDetector())
        try:
            worker.submit("frame", frame_captured_at=captured_at)
            self.assertTrue(done.wait(2.0))
            latest = worker.latest()
            self.assertIsNotNone(latest)
            self.assertEqual(latest[4], captured_at)
            self.assertIsNone(worker.latest(max_age_s=0.05))
            self.assertGreaterEqual(
                worker.status()["last_result_input_age_s"], 0.1
            )
        finally:
            worker.close()

    def test_completed_result_has_input_metadata_and_expires(self):
        from traffic_sign_detector.async_detector import AsyncSignDetector

        done = threading.Event()

        class FakeDetector:
            def process_frame(self, frame, debug_frame=None):
                done.set()
                return {"label": frame}

        worker = AsyncSignDetector(FakeDetector())
        try:
            request_id = worker.submit("frame-1")
            self.assertEqual(request_id, 1)
            self.assertTrue(done.wait(2.0))

            latest = worker.latest()
            self.assertIsNotNone(latest)
            self.assertEqual(latest[0], 1)
            self.assertEqual(latest[1]["label"], "frame-1")
            self.assertLessEqual(latest[2], latest[3])
            self.assertIsNone(worker.latest(max_age_s=0.0))
        finally:
            worker.close()


class BlockingVideoWriter:
    def __init__(self):
        self.writes = []
        self.started = threading.Event()
        self.release_event = threading.Event()
        self.is_opened = True
        self.released = False

    def isOpened(self):
        return self.is_opened

    def write(self, frame):
        self.writes.append(frame)
        self.started.set()
        self.release_event.wait(5.0)

    def release(self):
        self.released = True


class RecordingAdversarialTests(unittest.TestCase):
    def test_stop_recording_does_not_wait_for_stuck_writer(self):
        import tempfile
        import types
        from unittest.mock import patch

        from manager.output_manager import OutputManager

        with tempfile.TemporaryDirectory() as tmp:
            config = types.SimpleNamespace(
                OUTPUT_DIR=tmp,
                VIDEO_FPS=20,
                VIDEO_CODEC="mp4v",
                MIN_FREE_DISK_MB=0,
            )
            writer = BlockingVideoWriter()
            manager = OutputManager(config_module=config, output_dir=tmp)

            with patch("manager.output_manager.cv2.VideoWriter", return_value=writer):
                manager.start_recording((1, 1))
                self.assertTrue(manager.write_frame("frame-1"))
                self.assertTrue(writer.started.wait(2.0))

                started = time.monotonic()
                path = manager.stop_recording()
                elapsed = time.monotonic() - started

                self.assertIsNotNone(path)
                self.assertLess(elapsed, 0.2)
                self.assertFalse(manager.is_recording())

            writer.release_event.set()
            manager.close()
            self.assertTrue(writer.released)

    def test_full_queue_never_blocks_control_path(self):
        import tempfile
        import types
        from unittest.mock import patch

        from manager.output_manager import OutputManager

        with tempfile.TemporaryDirectory() as tmp:
            config = types.SimpleNamespace(
                OUTPUT_DIR=tmp,
                VIDEO_FPS=20,
                VIDEO_CODEC="mp4v",
                MIN_FREE_DISK_MB=0,
            )
            writer = BlockingVideoWriter()
            manager = OutputManager(config_module=config, output_dir=tmp)

            with patch("manager.output_manager.cv2.VideoWriter", return_value=writer):
                manager.start_recording((1, 1))
                self.assertTrue(manager.write_frame("frame-1"))
                self.assertTrue(writer.started.wait(2.0))

                for i in range(2, 10):
                    self.assertTrue(manager.write_frame(f"frame-{i}"))

                stats = manager.stats()
                self.assertGreater(stats["dropped_video_frames"], 0)

            writer.release_event.set()
            manager.close()


class HealthAdversarialTests(unittest.TestCase):
    def test_camera_capture_failure_is_not_reported_healthy(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=True,
            WITH_SIGN=False,
            camera=types.SimpleNamespace(
                camera_initialized=True,
                last_capture_valid=False,
                last_capture_at=time.monotonic(),
                consecutive_failures=3,
            ),
        )
        monitor.set_lifecycle(HealthState.RUNNING)
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.FAULT)
        self.assertIn("camera", snapshot["faults"])

    def test_dead_sign_worker_is_reported(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=True,
            WITH_SIGN=True,
            sign_detector=types.SimpleNamespace(
                status=lambda: {"worker_alive": False, "last_error": None}
            ),
        )
        monitor.set_lifecycle(HealthState.RUNNING)
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.FAULT)
        self.assertIn("sign_worker", snapshot["faults"])

    def test_stale_arduino_telemetry_is_distinguished_from_connection(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=False,
            arduino_connection=types.SimpleNamespace(
                connected=True,
                state="CONNECTED",
                last_error=None,
                telemetry_status=lambda limit=0: {
                    "state": "CONNECTED",
                    "last_line_age_s": 5.0,
                },
            ),
        )
        monitor.set_lifecycle(HealthState.RUNNING)
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.DEGRADED)
        self.assertTrue(snapshot["resources"]["arduino"]["connected"])
        self.assertFalse(snapshot["resources"]["arduino"]["telemetry_fresh"])

    def test_shutdown_state_cannot_be_overridden_by_dynamic_fault(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        monitor.set_lifecycle(HealthState.SHUTTING_DOWN)
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=False,
            arduino_connection=types.SimpleNamespace(
                connected=False,
                state="DISCONNECTED",
                last_error="closed",
            ),
        )
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.SHUTTING_DOWN)


class FailingVideoWriter(BlockingVideoWriter):
    def write(self, frame):
        self.writes.append(frame)
        raise RuntimeError("simulated writer failure")


class RecordingFailureAdversarialTests(unittest.TestCase):
    def test_writer_failure_is_released_and_reported_once(self):
        import tempfile
        import types
        from unittest.mock import patch

        from manager.output_manager import OutputManager

        with tempfile.TemporaryDirectory() as tmp:
            config = types.SimpleNamespace(
                OUTPUT_DIR=tmp,
                VIDEO_FPS=20,
                VIDEO_CODEC="mp4v",
                MIN_FREE_DISK_MB=0,
            )
            writer = FailingVideoWriter()
            manager = OutputManager(config_module=config, output_dir=tmp)
            try:
                with patch("manager.output_manager.cv2.VideoWriter", return_value=writer):
                    manager.start_recording((1, 1))
                    self.assertTrue(manager.write_frame("bad-frame"))
                    self.assertTrue(
                        self._wait(lambda: manager.stats()["writer_failures"] == 1)
                    )
                    self.assertTrue(writer.released)
                    self.assertFalse(manager.is_recording())
                    self.assertEqual(manager.stats()["writer_failures"], 1)
                    self.assertIn("simulated writer failure", manager.stats()["last_error"])
            finally:
                manager.close()

    @staticmethod
    def _wait(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False


class StreamLifecycleAdversarialTests(unittest.TestCase):
    def test_stream_bind_failure_does_not_request_robot_shutdown(self):
        import io
        import types
        from contextlib import redirect_stdout
        from unittest.mock import patch

        from stream import start_stream

        shutdown_event = threading.Event()
        config = types.SimpleNamespace(
            MODE="test",
            STREAM_HOST="0.0.0.0",
            STREAM_PORT=5000,
            STREAM_ALLOW_CONTROL=False,
            SHUTDOWN_EVENT=shutdown_event,
        )
        output = io.StringIO()
        with patch.dict(os.environ, {
            "STREAM_USERNAME": "test-operator",
            "STREAM_PASSWORD": "test-only-long-password",
        }), patch(
            "stream.make_server",
            side_effect=OSError("simulated address-in-use"),
        ), redirect_stdout(output):
            start_stream(config)

        self.assertFalse(shutdown_event.is_set())
        self.assertIn("could not bind to 0.0.0.0:5000", output.getvalue())
        self.assertIn("simulated address-in-use", config.stream_start_error)


    def test_stream_server_can_be_shutdown_and_restarted(self):
        import io
        import types
        from contextlib import redirect_stdout
        from unittest.mock import patch

        from stream import start_stream, stop_stream

        class FakeServer:
            def __init__(self):
                self.started = threading.Event()
                self.stopped = threading.Event()
                self.closed = False
                self.server_address = ("0.0.0.0", 5000)

            def serve_forever(self):
                self.started.set()
                self.stopped.wait(2.0)

            def shutdown(self):
                self.stopped.set()

            def server_close(self):
                self.closed = True

        config = types.SimpleNamespace(
            MODE="test",
            STREAM_HOST="0.0.0.0",
            STREAM_PORT=5000,
            STREAM_ALLOW_CONTROL=True,
        )
        server = FakeServer()
        output = io.StringIO()
        with patch.dict(os.environ, {
            "STREAM_USERNAME": "test-operator",
            "STREAM_PASSWORD": "test-only-long-password",
        }), self.assertLogs("stream", level="WARNING") as warning_logs, patch(
            "stream.make_server", return_value=server
        ), patch(
            "stream._stream_access_urls",
            return_value=[
                "http://127.0.0.1:5000",
                "http://192.168.1.42:5000",
            ],
        ), redirect_stdout(output):
            thread = threading.Thread(target=start_stream, args=(config,))
            thread.start()
            self.assertTrue(server.started.wait(2.0))
            self.assertTrue(stop_stream(config))
            thread.join(2.0)
            self.assertFalse(thread.is_alive())
            self.assertTrue(server.closed)
            self.assertIsNone(getattr(config, "stream_server", None))
            self.assertFalse(stop_stream(config))

        self.assertIn("[Stream] Listening on 0.0.0.0:5000", output.getvalue())
        self.assertIn("[Stream] Dashboard (local): http://127.0.0.1:5000", output.getvalue())
        self.assertIn("[Stream] Dashboard (LAN): http://192.168.1.42:5000", output.getvalue())
        self.assertTrue(
            any("plain HTTP" in message for message in warning_logs.output)
        )


class PIDNumericalStabilityTests(unittest.TestCase):
    def test_non_finite_error_resets_without_nan_output(self):
        from controller.pid_controller import PIDController

        pid = PIDController(
            kp=1.0,
            ki=0.5,
            kd=1.0,
            dt=0.01,
            output_limits=(-80, 80),
        )
        pid.update(10.0, now=1.0)
        output = pid.update(float("nan"), now=1.1)
        self.assertEqual(output, 0.0)
        self.assertIsNone(pid._prev_error)
        self.assertEqual(pid._integral, 0.0)

        output = pid.update(float("inf"), now=float("nan"))
        self.assertEqual(output, 0.0)
        self.assertIsNone(pid._prev_error)

    def test_abnormal_elapsed_time_remains_bounded(self):
        import math
        from controller.pid_controller import PIDController

        pid = PIDController(
            kp=0.0,
            ki=0.0,
            kd=1.0,
            dt=0.01,
            output_limits=(-80, 80),
            min_dt=0.001,
            max_dt=0.1,
        )
        pid.update(0.0, now=1.0)
        output = pid.update(1000000.0, now=1000.0)
        self.assertTrue(math.isfinite(output))
        self.assertLessEqual(abs(output), 80)


class SignInputFreshnessAdversarialTests(unittest.TestCase):
    def test_old_input_is_expired_even_when_result_just_completed(self):
        from traffic_sign_detector.async_detector import AsyncSignDetector

        worker = AsyncSignDetector(
            type(
                "ImmediateDetector",
                (),
                {"process_frame": lambda self, frame, debug_frame=None: {"label": frame}},
            )()
        )
        try:
            self.assertEqual(worker.submit("frame-1"), 1)
            self.assertTrue(
                self._wait(lambda: worker.latest() is not None)
            )
            with worker._lock:
                request_id, result, _submitted, completed, _captured = worker._latest
                old_capture_at = time.monotonic() - 2.0
                worker._latest = (
                    request_id,
                    result,
                    time.monotonic() - 2.0,
                    completed,
                    old_capture_at,
                )
            self.assertIsNone(worker.latest(max_age_s=0.75))
        finally:
            worker.close()

    @staticmethod
    def _wait(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return False


class RecordingFailureSuppressionTests(unittest.TestCase):
    def test_failed_writer_does_not_receive_queued_frames_again(self):
        from manager.output_manager import OutputManager
        import tempfile
        import types
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            config = types.SimpleNamespace(
                OUTPUT_DIR=tmp,
                VIDEO_FPS=20,
                VIDEO_CODEC="mp4v",
                MIN_FREE_DISK_MB=0,
            )
            writer = FailingVideoWriter()
            manager = OutputManager(config_module=config, output_dir=tmp)
            try:
                with patch("manager.output_manager.cv2.VideoWriter", return_value=writer):
                    manager.start_recording((1, 1))
                    manager.write_frame("frame-1")
                    manager.write_frame("frame-2")
                    self.assertTrue(
                        self._wait(lambda: manager.stats()["writer_failures"] == 1)
                    )
                    self.assertEqual(len(writer.writes), 1)
                    self.assertTrue(writer.released)
            finally:
                manager.close()

    @staticmethod
    def _wait(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)


class CameraInitializationAdversarialTests(unittest.TestCase):
    def test_failed_opencv_initialization_releases_handle(self):
        import types
        from unittest.mock import patch

        class FakeCapture:
            def __init__(self):
                self.released = False

            def isOpened(self):
                return True

            def set(self, *_args):
                return True

            def read(self):
                return False, None

            def release(self):
                self.released = True

        fake_capture = FakeCapture()
        import importlib
        camera_module = importlib.import_module("vision.camera")
        config = types.SimpleNamespace(
            CAMERA_MODE="webcam",
            USBCAM_ADDR=0,
            CAM_WIDTH=640,
            CAM_HEIGHT=480,
            resize_width=380,
            resize_height=230,
            CAMERA_FALLBACK_TO_OPENCV=False,
        )
        with patch.object(camera_module.cv2, "VideoCapture", return_value=fake_capture):
            with self.assertRaises(RuntimeError):
                camera_module.Camera(config=config)
        self.assertTrue(fake_capture.released)


class ProgressHealthAdversarialTests(unittest.TestCase):
    def test_connected_silent_arduino_is_degraded(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=False,
            arduino_connection=types.SimpleNamespace(
                connected=True,
                state="CONNECTED",
                last_error=None,
                telemetry_status=lambda limit=0: {
                    "state": "CONNECTED",
                    "last_line_age_s": None,
                    "connected_age_s": 5.0,
                },
            ),
        )
        monitor.set_lifecycle(HealthState.RUNNING)
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.DEGRADED)
        self.assertIn("arduino_telemetry_missing", snapshot["faults"])

    def test_live_but_stalled_sign_worker_is_degraded(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=True,
            WITH_SIGN=True,
            SIGN_RESULT_MAX_AGE=0.75,
            sign_detector=types.SimpleNamespace(
                status=lambda: {
                    "worker_alive": True,
                    "submitted": 10,
                    "completed": 9,
                    "last_submit_age_s": 3.0,
                    "last_result_age_s": 0.01,
                    "inference_in_flight": True,
                }
            ),
        )
        monitor.set_lifecycle(HealthState.RUNNING)
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.DEGRADED)
        self.assertIn("sign_worker_stalled", snapshot["faults"])


class StreamFailureAdversarialTests(unittest.TestCase):
    def setUp(self):
        import stream

        self._stream_test_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._stream_test_directory.cleanup)
        base_dir_patch = patch.object(stream, "BASE_DIR", self._stream_test_directory.name)
        base_dir_patch.start()
        self.addCleanup(base_dir_patch.stop)
        env_patch = patch.dict(os.environ, {"STREAM_USERNAME": "", "STREAM_PASSWORD": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
    def test_video_api_returns_degraded_response_on_encode_failure(self):
        import types
        from unittest.mock import patch

        import importlib
        stream_module = importlib.import_module("stream")
        config = types.SimpleNamespace(
            MODE="test",
            debug_frames_list=[object()],
            stream_frame_seq=1,
        )
        streamer = stream_module.WebStreamer(config)
        with patch.object(
            stream_module.cv2,
            "imencode",
            side_effect=RuntimeError("simulated encoder failure"),
        ):
            response = streamer.video_feed_frame()
        self.assertEqual(response.status_code, 503)


class TelemetryLongLineAdversarialTests(unittest.TestCase):
    def test_extremely_long_line_is_dropped_without_unbounded_line_allocation(self):
        connection = ArduinoConnection(enabled=False)
        try:
            payload = b"x" * 1_000_000 + b"\n"
            connection._consume_bytes(payload)
            self.assertEqual(connection.telemetry_snapshot(), [])
            self.assertEqual(connection.telemetry_status()["dropped_lines"], 1)
            self.assertLessEqual(len(connection._rx_buffer), connection._max_telemetry_line_bytes)
        finally:
            connection.close()


class StalePerceptionHealthTests(unittest.TestCase):
    def test_old_valid_perception_is_not_reported_as_healthy(self):
        import types
        from utils.health import HealthMonitor, HealthState

        monitor = HealthMonitor()
        metrics = types.SimpleNamespace(
            snapshot=lambda: {
                "last_perception_valid": True,
                "last_perception_age_ms": 5000.0,
            }
        )
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=True,
            runtime_metrics=metrics,
        )
        monitor.set_lifecycle(HealthState.RUNNING)
        snapshot = monitor.snapshot_runtime(config)
        self.assertEqual(snapshot["state"], HealthState.FAULT)
        self.assertIn("perception_stale", snapshot["faults"])


class ShutdownManeuverAdversarialTests(unittest.TestCase):
    def test_race_interruptible_sleep_observes_shutdown_event(self):
        import threading
        from modes.race.race import Robot
        from modes.race import race as race_module

        event = threading.Event()
        previous = getattr(race_module.config_race, "SHUTDOWN_EVENT", None)
        race_module.config_race.SHUTDOWN_EVENT = event
        try:
            robot = Robot.__new__(Robot)
            self.assertFalse(robot._sleep_interruptible(0.0))
            event.set()
            self.assertTrue(robot._sleep_interruptible(1.0))
        finally:
            race_module.config_race.SHUTDOWN_EVENT = previous

    def test_city_crosswalk_does_not_send_pulse_after_shutdown(self):
        import threading
        from modes.city import city as city_module

        event = threading.Event()
        previous = getattr(city_module.config_city, "SHUTDOWN_EVENT", None)
        city_module.config_city.SHUTDOWN_EVENT = event

        class FakeControl:
            def __init__(self):
                self.commands = []

            def set_angle(self, angle):
                self.commands.append(("angle", angle))

            def signal_right(self):
                self.commands.append(("signal", "right"))

            def forward_pulse(self, command):
                self.commands.append(("pulse", command))

        robot = city_module.Robot.__new__(city_module.Robot)
        robot.control = FakeControl()
        robot.last_tag = city_module.TURN_RIGHT
        robot.crosswalk_time_start = time.time() - city_module.config_city.CROSSWALK_SLEEP
        robot.crosswalk_last_seen = time.time()

        event.set()
        try:
            robot.check_crosswalk()
            self.assertFalse(
                any(kind == "pulse" for kind, _ in robot.control.commands)
            )
        finally:
            city_module.config_city.SHUTDOWN_EVENT = previous
