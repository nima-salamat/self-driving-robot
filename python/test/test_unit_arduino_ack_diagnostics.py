import time
import unittest
from unittest.mock import patch

from arduino.arduino_connection import ArduinoConnection


class ArduinoAcknowledgementDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.connection = ArduinoConnection(
            port="test-port",
            enabled=False,
            telemetry_buffer_size=32,
        )

    def test_rejected_ack_keeps_the_firmware_reason_that_preceded_it(self):
        def fake_send(payload):
            tokens = str(payload).strip().split()
            command_id = int(tokens[0][1:])
            lines = (
                "PWM REJECTED CONTROL PROGRESS",
                f"ACK {command_id} REJECTED",
            )
            with self.connection._telemetry_lock:
                for line in lines:
                    received_at = time.monotonic()
                    self.connection._telemetry.append(line)
                    self.connection._telemetry_records.append(
                        {"line": line, "received_at": received_at}
                    )
            with self.connection._ack_lock:
                pending = self.connection._pending_acks[command_id]
                pending["status"] = "REJECTED"
                pending["event"].set()
            return True

        with patch.object(
            self.connection, "_send_serial_command", side_effect=fake_send
        ):
            acknowledged = self.connection.send_confirmed_command(
                "pwm 175", "PWM_APPLIED", timeout=0.1
            )

        self.assertFalse(acknowledged)
        result = self.connection.last_confirmed_acknowledgement()
        self.assertIsInstance(result, dict)
        self.assertEqual(result["status"], "REJECTED")
        self.assertIn(
            "PWM REJECTED CONTROL PROGRESS",
            result["diagnostics"],
        )
        self.assertTrue(
            any(line.startswith("ACK ") for line in result["diagnostics"])
        )

    def test_rejection_without_a_reason_line_has_an_empty_diagnostic_list(self):
        def fake_send(payload):
            command_id = int(str(payload).strip().split()[0][1:])
            line = f"ACK {command_id} REJECTED"
            with self.connection._telemetry_lock:
                received_at = time.monotonic()
                self.connection._telemetry.append(line)
                self.connection._telemetry_records.append(
                    {"line": line, "received_at": received_at}
                )
            with self.connection._ack_lock:
                pending = self.connection._pending_acks[command_id]
                pending["status"] = "REJECTED"
                pending["event"].set()
            return True

        with patch.object(
            self.connection, "_send_serial_command", side_effect=fake_send
        ):
            acknowledged = self.connection.send_confirmed_command(
                "pwm 175", "PWM_APPLIED", timeout=0.1
            )

        self.assertFalse(acknowledged)
        self.assertEqual(
            self.connection.last_confirmed_acknowledgement()["diagnostics"],
            [],
        )


if __name__ == "__main__":
    unittest.main()
