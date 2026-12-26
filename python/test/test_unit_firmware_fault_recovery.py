import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from controller.controller import RobotController


class FirmwareDirectStartRecoveryTests(unittest.TestCase):
    def make_controller(self):
        controller = RobotController.__new__(RobotController)
        connection = SimpleNamespace(
            connected=True,
            connection_generation=4,
            _faults=["direct_motor_start"],
            firmware_faults_snapshot=lambda: list(connection._faults),
            send_safety_recovery_command=lambda _command: False,
        )

        def send_command(command, **kwargs):
            if (
                command == "motion enable"
                and kwargs.get("allow_while_inhibited") is True
                and kwargs.get("expected_ack") == "MOTION_RELEASED"
            ):
                connection._faults.remove("direct_motor_start")
                return True
            return False

        controller.connection = connection
        controller.without_arduino = False
        controller.motion_inhibited = True
        controller._motion_release_required = True
        controller.current_pwm = 0
        controller._send_command = send_command
        return controller, connection

    def test_normal_motion_release_cannot_clear_a_direct_start_fault(self):
        controller, connection = self.make_controller()

        released = controller.set_motion_inhibited(False, reason="perception_recovered")

        self.assertFalse(released)
        self.assertEqual(connection._faults, ["direct_motor_start"])
        self.assertTrue(controller.motion_inhibited)
        self.assertTrue(controller._motion_release_required)

    def test_release_motion_cannot_bypass_a_direct_start_fault(self):
        controller, connection = self.make_controller()
        controller.motion_inhibited = False
        controller._sync_connection_state = lambda: None

        released = controller.release_motion()

        self.assertFalse(released)
        self.assertEqual(connection._faults, ["direct_motor_start"])

    def test_direct_start_fault_needs_explicit_operator_confirmation(self):
        controller, connection = self.make_controller()

        result = controller.recover_firmware_safety_latches(
            operator_confirmed=False
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["remaining"], ["direct_motor_start"])
        self.assertEqual(connection._faults, ["direct_motor_start"])
        self.assertTrue(controller.motion_inhibited)

    def test_direct_start_fault_is_cleared_without_releasing_python_gate(self):
        controller, connection = self.make_controller()

        result = controller.recover_firmware_safety_latches(
            operator_confirmed=True
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["reset"], ["direct_motor_start"])
        self.assertEqual(result["remaining"], [])
        self.assertEqual(connection._faults, [])
        # MOTION ENABLE is used only to clear the MCU latch. Python motion
        # remains inhibited until the mode's separate confirmed release path.
        self.assertTrue(controller.motion_inhibited)
        self.assertTrue(controller._motion_release_required)


if __name__ == "__main__":
    unittest.main()
