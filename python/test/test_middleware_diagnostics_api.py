"""Read-only Middleware diagnostics API coverage."""
from types import SimpleNamespace
import unittest

from flask import Flask

from middleware import MiddlewareContext
from stream.runtime_api import StreamRuntimeMixin


class _DiagnosticsView(StreamRuntimeMixin):
    def __init__(self, context):
        self.config = SimpleNamespace(
            middleware_context=context,
            runtime_robot=None,
        )


class MiddlewareDiagnosticsApiTests(unittest.TestCase):
    def test_graph_endpoint_exposes_metrics_and_recent_journal_metadata(self):
        context = MiddlewareContext()
        context.create_node("diagnostics")
        context.metrics.increment("safety.validator_rejected", 2)
        context.state.update({
            "safety/status": {
                "motion_inhibited": True,
                "actuator_ready": False,
            },
            "state/odometry": {
                "valid": True,
                "x_cm": 42.0,
                "y_cm": 7.0,
            },
            "application/private_state": {"not_exposed": True},
        })
        context.journal.record(
            "runtime_fault",
            node="/perception/city/lane_detector",
            details={"reason": "heartbeat_timeout"},
        )
        view = _DiagnosticsView(context)
        app = Flask(__name__)

        with app.app_context():
            response = view.middleware_graph()

        payload = response.get_json()
        self.assertTrue(payload["available"])
        self.assertEqual(payload["world_state"]["version"], 1)
        self.assertEqual(payload["world_state"]["key_count"], 3)
        self.assertTrue(
            payload["world_state"]["values"]["safety/status"]["motion_inhibited"]
        )
        self.assertEqual(
            payload["world_state"]["values"]["state/odometry"]["x_cm"],
            42.0,
        )
        self.assertNotIn(
            "application/private_state",
            payload["world_state"]["values"],
        )
        self.assertEqual(
            payload["metrics"]["counters"]["safety.validator_rejected"],
            2,
        )
        self.assertGreaterEqual(payload["journal"]["latest_sequence"], 1)
        self.assertGreaterEqual(payload["journal"]["entries_in_snapshot"], 1)
        latest = payload["journal"]["events"][-1]
        self.assertEqual(latest["event_type"], "runtime_fault")
        self.assertEqual(latest["node"], "/perception/city/lane_detector")
        self.assertEqual(latest["details"]["reason"], "heartbeat_timeout")
        self.assertNotIn("payload", latest)
        context.shutdown()


if __name__ == "__main__":
    unittest.main()
