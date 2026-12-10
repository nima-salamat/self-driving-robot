"""Fail-closed supervision behavior for critical robot components."""
import unittest

from middleware import LifecycleState, ManualClock, MiddlewareContext


class CriticalSupervisionTests(unittest.TestCase):
    def test_critical_fault_stops_all_nodes_until_explicit_runtime_restart(self):
        context = MiddlewareContext(clock=ManualClock(0))
        safety = context.create_node("safety", critical=True)
        telemetry = context.create_node("telemetry")

        self.assertEqual(context.start(), ("/safety", "/telemetry"))
        self.assertEqual(safety.state, LifecycleState.ACTIVE)
        self.assertEqual(telemetry.state, LifecycleState.ACTIVE)

        context.supervisor.report_fault("safety", "watchdog_fault")
        self.assertEqual(safety.state, LifecycleState.INACTIVE)
        self.assertEqual(telemetry.state, LifecycleState.INACTIVE)
        self.assertFalse(context.supervisor.snapshot()["started"])

        # Recovery is explicit at the whole-runtime level after a critical fault.
        self.assertEqual(context.start(), ("/safety", "/telemetry"))
        self.assertEqual(safety.state, LifecycleState.ACTIVE)
        self.assertEqual(telemetry.state, LifecycleState.ACTIVE)
        context.shutdown()


if __name__ == "__main__":
    unittest.main()
