"""Physical-mode middleware teardown diagnostics."""
from types import SimpleNamespace
import unittest

from modes.physical_runtime import PhysicalModeRuntimeMixin


class _Runtime(PhysicalModeRuntimeMixin):
    @property
    def runtime_config(self):
        return self.config


class _Pipeline:
    def __init__(self, errors=()):
        self.context = object()
        self.errors = tuple(errors)
        self.closed = False

    def shutdown(self):
        self.closed = True
        return self.errors


class PhysicalRuntimeShutdownTests(unittest.TestCase):
    def make_runtime(self, pipeline):
        runtime = _Runtime()
        runtime.config = SimpleNamespace(middleware_context=pipeline.context)
        runtime._perception_middleware = pipeline
        runtime._last_camera_publish_receipt = object()
        return runtime

    def test_shutdown_cleanup_errors_are_logged_and_returned(self):
        pipeline = _Pipeline(("node /perception/sign/detector: worker did not stop",))
        runtime = self.make_runtime(pipeline)

        with self.assertLogs(
            "test_middleware_physical_runtime_shutdown", level="ERROR"
        ) as captured:
            errors = runtime._shutdown_perception_middleware()

        self.assertEqual(errors, pipeline.errors)
        self.assertIn("worker did not stop", captured.output[0])
        self.assertTrue(pipeline.closed)
        self.assertIsNone(runtime._perception_middleware)
        self.assertIsNone(runtime._last_camera_publish_receipt)
        self.assertFalse(hasattr(runtime.config, "middleware_context"))

    def test_clean_shutdown_returns_empty_tuple_without_error_log(self):
        pipeline = _Pipeline()
        runtime = self.make_runtime(pipeline)

        errors = runtime._shutdown_perception_middleware()

        self.assertEqual(errors, ())
        self.assertTrue(pipeline.closed)
        self.assertFalse(hasattr(runtime.config, "middleware_context"))

    def test_shutdown_without_pipeline_is_a_noop(self):
        runtime = _Runtime()
        runtime.config = SimpleNamespace()

        self.assertEqual(runtime._shutdown_perception_middleware(), ())


if __name__ == "__main__":
    unittest.main()
