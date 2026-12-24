"""Lifecycle tests for the passive Arduino telemetry bridge."""
import threading
import time
import unittest

from middleware import MiddlewareContext
from middleware.adapters.arduino_telemetry import ArduinoTelemetryNode


class _FakeTelemetryConnection:
    def __init__(self):
        now = time.monotonic()
        self.records = [{"line": "BOOT", "received_at": now}]

    def telemetry_records(self, limit=1):
        return list(self.records[-limit:])


class ArduinoTelemetryLifecycleTests(unittest.TestCase):
    def test_deactivation_waits_for_inflight_timer_callback_and_closes_admission(self):
        connection = _FakeTelemetryConnection()
        parser_entered = threading.Event()
        release_parser = threading.Event()
        parsed = []

        def parser(line):
            parsed.append(line)
            parser_entered.set()
            if not release_parser.wait(1.0):
                raise RuntimeError("test timed out waiting to release parser")
            return {"line": line}

        context = MiddlewareContext()
        node = context.create_node(
            "telemetry",
            namespace="/hardware/arduino",
            node_class=ArduinoTelemetryNode,
            node_options={"connection": connection, "parser": parser},
        )
        self.assertEqual(context.start(), ("/hardware/arduino/telemetry",))

        connection.records.append({
            "line": "SPEED:12",
            "received_at": time.monotonic(),
        })
        callback_errors = []

        def run_callback():
            try:
                node._publish_new_records()
            except Exception as exc:
                callback_errors.append(exc)

        callback_thread = threading.Thread(target=run_callback)
        callback_thread.start()
        self.assertTrue(parser_entered.wait(0.5))

        deactivated = threading.Event()

        def deactivate():
            node.deactivate()
            deactivated.set()

        deactivation_thread = threading.Thread(target=deactivate)
        deactivation_thread.start()
        self.assertFalse(
            deactivated.wait(0.05),
            "deactivation returned while telemetry parser/publication was still active",
        )

        release_parser.set()
        callback_thread.join(0.5)
        deactivation_thread.join(0.5)
        self.assertFalse(callback_thread.is_alive())
        self.assertFalse(deactivation_thread.is_alive())
        self.assertTrue(deactivated.is_set())
        self.assertEqual(callback_errors, [])
        self.assertEqual(parsed, ["SPEED:12"])

        # A late timer dispatch after the inactive boundary must not touch the
        # serial buffer, parser or disabled publisher.
        connection.records.append({
            "line": "SPEED:99",
            "received_at": time.monotonic(),
        })
        node._publish_new_records()
        self.assertEqual(parsed, ["SPEED:12"])

        self.assertEqual(context.shutdown(), ())


if __name__ == "__main__":
    unittest.main()
