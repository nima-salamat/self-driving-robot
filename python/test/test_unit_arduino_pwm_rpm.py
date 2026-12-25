"""Hardware-free regression tests for the canonical PWM/RPM Arduino contract."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from controller.actuation import ControllerActuationMixin
from controller.controller import RobotController


class _PwmHarness(ControllerActuationMixin):
    def __init__(self):
        self.motion_inhibited = False
        self._motion_release_required = False
        self.without_arduino = False
        self.config = SimpleNamespace(MOTOR_COMMAND_REFRESH_INTERVAL=0.0)
        self.connection = SimpleNamespace(
            connected=True,
            last_confirmed_acknowledgement=None,
        )
        self.current_pwm = 0
        self.last_angle = None
        self.current_angle = 95
        self.min_servo_angle = 55
        self.max_servo_angle = 125
        self._last_motor_command_at = None
        self.last_motor_interlock = None
        self._last_motor_interlock_attempt_at = None
        self._last_command_deferred = False
        self.commands = []

    def _sync_connection_state(self):
        return None

    def _send_command(self, command, *, expected_ack=None, **_kwargs):
        self.commands.append(command)
        self.connection.last_confirmed_acknowledgement = {
            "command": command,
            "status": "PWM_APPLIED",
        }
        return expected_ack == "PWM_APPLIED"


class _TelemetryConnection:
    connected = True

    def __init__(self, records):
        self.records = list(records)

    def telemetry_records(self):
        return list(self.records)


class ArduinoPwmRpmTests(unittest.TestCase):
    def test_set_pwm_sends_the_canonical_pwm_command(self):
        controller = _PwmHarness()

        self.assertTrue(controller.set_pwm(140))

        self.assertEqual(controller.commands, ["pwm 140"])
        self.assertEqual(controller.current_pwm, 140)

    def test_pwm_clamps_to_the_firmware_range(self):
        controller = _PwmHarness()

        self.assertTrue(controller.pwm(300))
        self.assertEqual(controller.commands, ["pwm 255"])
        self.assertEqual(controller.current_pwm, 255)

    def test_zero_pwm_is_a_neutral_pwm_command_not_the_legacy_motor_command(self):
        controller = _PwmHarness()
        controller.current_pwm = 120

        self.assertTrue(controller.pwm(0))

        self.assertEqual(controller.commands, ["pwm 0"])
        self.assertEqual(controller.current_pwm, 0)

    def test_read_rpm_uses_the_correlated_read_only_rpm_command_and_ppr(self):
        controller = RobotController.__new__(RobotController)
        controller.without_arduino = False
        controller.current_rpm = None
        controller.encoder_pulses_per_revolution = None
        controller.connection = _TelemetryConnection([
            {"line": "RPM -72.5 PPR 8", "received_at": 100.1},
            {"line": "ACK 7 RPM_REPORTED", "received_at": 100.2},
        ])
        commands = []

        def send(command, expected_ack=None):
            commands.append((command, expected_ack))
            return True

        controller._send_command = send
        with patch("controller.controller.time.monotonic", return_value=100.0):
            rpm = controller.read_rpm()

        self.assertEqual(commands, [("rpm", "RPM_REPORTED")])
        self.assertEqual(rpm, -72.5)
        self.assertEqual(controller.current_rpm, -72.5)
        self.assertEqual(controller.encoder_pulses_per_revolution, 8)

    def test_read_rpm_does_not_reuse_stale_telemetry(self):
        controller = RobotController.__new__(RobotController)
        controller.without_arduino = False
        controller.current_rpm = None
        controller.encoder_pulses_per_revolution = None
        controller.connection = _TelemetryConnection([
            {"line": "RPM 45.0 PPR 8", "received_at": 99.0},
        ])
        controller._send_command = lambda command, expected_ack=None: True

        with patch("controller.controller.time.monotonic", return_value=100.0):
            self.assertIsNone(controller.read_rpm())

        self.assertIsNone(controller.current_rpm)
        self.assertIsNone(controller.encoder_pulses_per_revolution)

    def test_rpm_parser_rejects_non_finite_or_invalid_ppr(self):
        self.assertIsNone(RobotController.parse_rpm_line("RPM nan PPR 8"))
        self.assertIsNone(RobotController.parse_rpm_line("RPM 42 PPR 0"))
        self.assertIsNone(RobotController.parse_rpm_line("RPM 42 PPR nope"))
        self.assertIsNone(RobotController.parse_rpm_line("RPM 42"))

    def test_selected_firmware_keeps_existing_eight_pulses_per_revolution(self):
        firmware = (
            PYTHON_ROOT.parent / "arduino" / "main" / "main.ino"
        ).read_text(encoding="utf-8")

        self.assertIn(
            "const uint8_t ENCODER_PULSES_PER_REVOLUTION = 8;",
            firmware,
        )
        self.assertIn('else if (work == "rpm")', firmware)
        self.assertIn('else if (work.startsWith("pwm ") || work.startsWith("motor "))', firmware)
        self.assertIn("(float)abs(delta) / (float)ENCODER_PULSES_PER_REVOLUTION", firmware)
        self.assertIn("Serial.println(ENCODER_PULSES_PER_REVOLUTION)", firmware)
        self.assertIn("PWM_APPLIED", firmware)

    def test_reverse_braking_is_opt_in_for_forward_reverse_and_rpm_telemetry(self):
        firmware = (
            PYTHON_ROOT.parent / "arduino" / "main" / "main.ino"
        ).read_text(encoding="utf-8")

        self.assertIn("bool reverseBrakingEnabled = false;", firmware)
        self.assertIn('else if (work == "set reverse braking")', firmware)
        self.assertIn('else if (work == "unset reverse braking")', firmware)
        # The command API now passes an ACK-kind discriminator rather than
        # a boolean; PWM and legacy MOTOR preserve their own correlated ACKs.
        self.assertIn(
            "const bool brakeStarted = beginReverseBrake(commandId, legacyMotorCommand ? 3 : 2);",
            firmware,
        )
        self.assertIn("reverseBrakePendingAckKind = acknowledgementKind;", firmware)
        self.assertIn("previousSpeed > 0 ? -brakePWM : brakePWM", firmware)
        self.assertIn("reverseBrakeOriginalDirection", firmware)
        self.assertIn("reverseBrakeQuietTimeoutMs", firmware)
        self.assertIn("const bool maximumDurationReached", firmware)
        self.assertIn("const int direction = reverseBrakeActive", firmware)
        self.assertIn('else if (work == "rpm")', firmware)



    def test_reverse_braking_firmware_acknowledges_legacy_and_neutral_stops(self):
        firmware = (
            PYTHON_ROOT.parent / "arduino" / "main" / "main.ino"
        ).read_text(encoding="utf-8")

        self.assertIn('beginReverseBrake(commandId, legacyMotorCommand ? 3 : 2)', firmware)
        self.assertIn('acknowledgementKind == 3 ? "MOTOR_APPLIED"', firmware)
        self.assertIn("REVERSE_BRAKE_MAX_DURATION_MS = 1800UL", firmware)
        self.assertIn("(controlProgressExpired && !reverseBrakeActive)", firmware)


if __name__ == "__main__":
    unittest.main()
