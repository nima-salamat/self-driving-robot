"""Integration tests for the middleware-to-Arduino actuation safety gate."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from middleware import MiddlewareContext
from middleware.adapters import PhysicalPerceptionPipeline


class FakeConnection:
    def __init__(self, *args, **kwargs):
        self.connected = True
        self.enabled = True
        self.connection_generation = 1
        self.last_stop_acknowledged = True
        self.automatic_commands_enabled = True
        self.commands = []
        self.confirmed = []
        self.faults = []

    def set_print_telemetry(self, enabled):
        self.print_telemetry = bool(enabled)

    def wait_until_connected(self, timeout):
        return self.connected

    def configure_front_sensor_guard(self, enabled):
        return True

    def configure_reverse_braking(self, enabled):
        return True

    def send_command(self, command):
        self.commands.append(command)
        return True

    def send_confirmed_command(self, command, expected_status, timeout=0.5):
        self.commands.append(command + "\n")
        self.confirmed.append((command, expected_status))
        if expected_status == "STOPPED":
            self.last_stop_acknowledged = True
        return True

    def firmware_faults_snapshot(self):
        return list(self.faults)

    def invalidate_stop_acknowledgement(self):
        self.last_stop_acknowledged = False

    def close(self):
        self.connected = False


def make_config():
    return SimpleNamespace(
        MODE="city",
        KP=1.0,
        KI=0.0,
        KD=0.0,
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
        MOTOR_COMMAND_REFRESH_INTERVAL=0.0,
        PID_MIN_DT=0.001,
        PID_MAX_DT=0.2,
        PID_DERIVATIVE_FILTER=0.25,
        REVERSE_BRAKING_ENABLED=False,
    )


class ControllerMiddlewareSafetyGateTests(unittest.TestCase):
    def make_controller(self):
        from controller import controller as controller_module

        with patch.object(controller_module, "ArduinoConnection", FakeConnection):
            controller = controller_module.RobotController(config=make_config())
        controller._motion_release_required = False
        return controller

    def test_valid_pwm_request_passes_validator_before_serial_write(self):
        controller = self.make_controller()
        try:
            self.assertTrue(controller.set_pwm(120))
            self.assertEqual(controller.connection.commands, ["pwm 120\n"])
            self.assertTrue(controller.last_motion_validation.accepted)
        finally:
            controller.connection.close()

    def test_lane_frame_key_is_carried_to_acknowledged_actuator_trace(self):
        processor = type("Processor", (), {
            "detect": lambda self, frame, debug_frame=None: {
                "steering_angle": 96,
                "error": 1.0,
                "lane_type": "both",
                "perception_valid": True,
                "crosswalk": False,
                "kp": 0.7,
            }
        })()
        config = SimpleNamespace(
            DEBUG=False, STREAM=False, MIDDLEWARE_TRACE="detailed"
        )
        pipeline = PhysicalPerceptionPipeline(
            processor, mode="city", config=config
        )
        self.addCleanup(pipeline.shutdown)
        controller = self.make_controller()
        self.addCleanup(controller.connection.close)
        controller.config.middleware_context = pipeline.context

        frame = np.zeros((8, 10, 3), dtype=np.uint8)
        receipt = pipeline.publish_capture(frame, frame.copy())
        result = pipeline.detect(receipt)
        safety_context = result.pop("_middleware_safety_context")
        expected_key = {
            "run_id": pipeline.run_id,
            "source_epoch": pipeline.camera_frames.source_epoch,
            "sequence": receipt.sequence,
        }
        self.assertEqual(safety_context["frame_key"], expected_key)
        self.assertTrue(controller.set_motion_safety_context(safety_context))
        self.assertTrue(controller.set_pwm(120))
        self.assertEqual(controller.connection.commands, ["pwm 120\n"])

        events = pipeline.trace.snapshot(limit=64)["events"]
        lane_event = next(
            event for event in events
            if event["event"] == "lane_result_delivered"
        )
        actuator_event = next(
            event for event in events
            if event["event"] == "actuator_command"
        )
        self.assertEqual(lane_event["frame"], expected_key)
        self.assertEqual(actuator_event["frame"], expected_key)
        self.assertEqual(actuator_event["outcome"], "acknowledged")
        self.assertEqual(actuator_event["stage"], "speed")
        self.assertEqual(actuator_event["details"]["kind"], "speed")
        self.assertEqual(actuator_event["details"]["target"], 120)
        self.assertTrue(actuator_event["details"]["firmware_acknowledged"])
        self.assertEqual(
            actuator_event["details"]["source_sequence"], receipt.sequence
        )
        self.assertNotIn("command", actuator_event["details"])

    def test_lane_observation_within_250ms_pipeline_window_can_authorize_motion(self):
        controller = self.make_controller()
        try:
            from middleware import FrameKey
            now_ns = __import__("time").monotonic_ns()
            controller.set_motion_safety_context({
                "timestamp_ns": now_ns - 150_000_000,
                "sequence": 11,
                "source_node": "/perception/city/lane_detector",
                "source_epoch": "lane-epoch-1",
                "frame_key": FrameKey("run-fresh", "camera-epoch-1", 11).as_dict(),
            })
            self.assertTrue(controller.set_pwm(120))
            self.assertEqual(controller.connection.commands, ["pwm 120\\n"])
            self.assertTrue(controller.last_motion_validation.accepted)
        finally:
            controller.connection.close()

    def test_stale_camera_observation_is_rejected_and_traced_without_serial_write(self):
        controller = self.make_controller()
        trace_context = MiddlewareContext(trace_mode="detailed")
        self.addCleanup(trace_context.shutdown)
        controller.config.middleware_context = trace_context
        try:
            from middleware import FrameKey
            now_ns = __import__("time").monotonic_ns()
            controller.set_motion_safety_context({
                "timestamp_ns": now_ns - 500_000_000,
                "sequence": 12,
                "source_node": "/perception/city/lane_detector",
                "source_epoch": "lane-epoch-1",
                "frame_key": FrameKey("run-stale", "camera-epoch-1", 12).as_dict(),
            })
            self.assertFalse(controller.set_pwm(120))
            self.assertEqual(controller.connection.commands, [])
            self.assertFalse(controller.last_motion_validation.accepted)
            self.assertEqual(
                controller.last_motion_validation.reason,
                "source_stale",
            )
            event = next(
                item for item in trace_context.trace.snapshot()["events"]
                if item["event"] == "actuator_command"
            )
            self.assertEqual(event["frame"], {
                "run_id": "run-stale",
                "source_epoch": "camera-epoch-1",
                "sequence": 12,
            })
            self.assertEqual(event["outcome"], "rejected")
            self.assertEqual(event["details"]["reason"], "source_stale")
            self.assertFalse(event["details"]["firmware_acknowledged"])
            self.assertNotIn("command", event["details"])
        finally:
            controller.connection.close()

    def test_frame_key_sequence_must_match_lane_result_sequence(self):
        controller = self.make_controller()
        try:
            accepted = controller.set_motion_safety_context({
                "timestamp_ns": __import__("time").monotonic_ns(),
                "sequence": 12,
                "source_node": "/perception/city/lane_detector",
                "source_epoch": "lane-epoch-1",
                "frame_key": {
                    "run_id": "run-mismatch",
                    "source_epoch": "camera-epoch-1",
                    "sequence": 13,
                },
            })
            self.assertFalse(accepted)
            self.assertFalse(controller.set_pwm(120))
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(
                controller.last_motion_validation.reason,
                "invalid_motion_safety_context",
            )
        finally:
            controller.connection.close()

    def test_out_of_range_pwm_is_rejected_without_motor_write(self):
        controller = self.make_controller()
        try:
            self.assertFalse(
                controller._send_command("pwm 300", expected_ack="PWM_APPLIED")
            )
            self.assertEqual(controller.connection.commands, [])
            self.assertFalse(controller.last_motion_validation.accepted)
            self.assertEqual(
                controller.last_motion_validation.reason,
                "target_speed_out_of_range",
            )
            self.assertTrue(controller.last_command["blocked"])
        finally:
            controller.connection.close()

    def test_out_of_range_servo_and_pulse_sequence_are_rejected(self):
        controller = self.make_controller()
        try:
            self.assertFalse(
                controller._send_command("servo 140", expected_ack="SERVO_APPLIED")
            )
            self.assertFalse(
                controller.forward_pulse("f 180 10 140")
            )
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(
                controller.last_motion_validation.reason,
                "steering_out_of_range",
            )
        finally:
            controller.connection.close()

    def test_pulse_sequence_is_validated_before_queue_admission(self):
        controller = self.make_controller()
        try:
            self.assertTrue(controller.forward_pulse("f 180 10 90"))
            self.assertEqual(
                controller.connection.commands,
                ["f 180 10 90\n"],
            )
            self.assertTrue(controller.last_motion_validation.accepted)
        finally:
            controller.connection.close()

    def test_missing_stop_ack_and_firmware_fault_fail_closed(self):
        controller = self.make_controller()
        try:
            controller.connection.last_stop_acknowledged = False
            self.assertFalse(controller.set_pwm(100))
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(
                controller.last_motion_validation.reason,
                "actuator_not_ready",
            )

            controller.connection.last_stop_acknowledged = True
            controller.connection.faults = ["host_watchdog"]
            self.assertFalse(controller.set_pwm(100))
            self.assertEqual(controller.connection.commands, [])
            self.assertEqual(
                controller.last_motion_validation.reason,
                "motion_inhibited",
            )
        finally:
            controller.connection.close()

    def test_hardware_ready_requires_current_mcu_safety_handshakes(self):
        controller = self.make_controller()
        try:
            self.assertTrue(controller.hardware_ready())

            controller.connection.last_stop_acknowledged = False
            self.assertFalse(controller.hardware_ready())
            controller.connection.last_stop_acknowledged = True

            controller.connection.connection_generation += 1
            self.assertFalse(controller.hardware_ready())
            self.assertTrue(controller.sync_front_sensor_guard(force=True))
            self.assertTrue(controller.sync_reverse_braking(force=True))
            self.assertTrue(controller.hardware_ready())

            controller.connection.faults = ["host_watchdog"]
            self.assertFalse(controller.hardware_ready())
            controller.connection.faults.clear()

            controller.config.ENCODER_MAP_ENABLED = True
            controller._encoder_telemetry_ready = False
            self.assertFalse(controller.hardware_ready())
            controller._encoder_telemetry_ready = True
            self.assertTrue(controller.hardware_ready())
        finally:
            controller.connection.close()

    def test_emergency_stop_command_is_not_blocked_by_motion_validator(self):
        controller = self.make_controller()
        try:
            controller.motion_inhibited = True
            self.assertTrue(controller.stop(reason="test_emergency_stop"))
            self.assertIn("stop\n", controller.connection.commands)
            self.assertIn(("stop", "STOPPED"), controller.connection.confirmed)
        finally:
            controller.connection.close()


if __name__ == "__main__":
    unittest.main()
