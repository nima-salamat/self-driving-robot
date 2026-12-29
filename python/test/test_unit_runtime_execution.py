import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from utils.parser import parse_args
from utils.runtime_execution import (
    RuntimeExecutionConfig,
    build_execution_capabilities,
    load_runtime_execution_config,
    save_runtime_execution_config,
    apply_runtime_execution_cli_overrides,
)


class RuntimeExecutionConfigTests(unittest.TestCase):
    def test_safe_defaults_keep_camera_and_sign_workers_in_process(self):
        options = RuntimeExecutionConfig()
        self.assertEqual(options.camera_backend, "in-process")
        self.assertEqual(options.sign_backend, "thread")
        self.assertEqual(options.sign_intra_op_threads, 1)

    def test_v1_profile_round_trips_atomically(self):
        options = RuntimeExecutionConfig(
            camera_backend="process",
            sign_backend="thread",
            sign_intra_op_threads=3,
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runtime-execution.json"
            save_runtime_execution_config(options, path)
            loaded = load_runtime_execution_config(path)
        self.assertEqual(loaded, options)

    def test_missing_profile_uses_safe_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.json"
            self.assertEqual(load_runtime_execution_config(path), RuntimeExecutionConfig())

    def test_profile_requires_version_and_rejects_unknown_or_invalid_values(self):
        with self.assertRaisesRegex(ValueError, "requires schema_version"):
            RuntimeExecutionConfig.from_mapping({"camera_backend": "process"})
        with self.assertRaisesRegex(ValueError, "unknown runtime"):
            RuntimeExecutionConfig.from_mapping({
                "schema_version": 1, "camera_backend": "process", "arbitrary": True
            })
        for payload in (
            {"schema_version": 2},
            {"schema_version": 1, "camera_backend": "fork"},
            {"schema_version": 1, "sign_backend": "pool"},
            {"schema_version": 1, "sign_intra_op_threads": True},
            {"schema_version": 1, "sign_intra_op_threads": 0},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                RuntimeExecutionConfig.from_mapping(payload)

    def test_cli_selectors_are_independent_and_override_saved_profile(self):
        saved = RuntimeExecutionConfig(
            camera_backend="process",
            sign_backend="process",
            sign_intra_op_threads=4,
        )
        camera_only = saved.with_cli_args(parse_args([
            "--camera-execution", "in-process"
        ]))
        self.assertEqual(camera_only.camera_backend, "in-process")
        self.assertEqual(camera_only.sign_backend, "process")
        self.assertEqual(camera_only.sign_intra_op_threads, 4)

        sign_only = saved.with_cli_args(parse_args([
            "--sign-execution", "thread"
        ]))
        self.assertEqual(sign_only.camera_backend, "process")
        self.assertEqual(sign_only.sign_backend, "thread")

    def test_process_pool_selects_all_supported_process_perception_backends(self):
        options = RuntimeExecutionConfig().with_cli_args(
            parse_args(["--mode", "city", "--process-pool"])
        )
        self.assertEqual(options.camera_backend, "process")
        self.assertEqual(options.sign_backend, "process")
        self.assertEqual(options.sign_intra_op_threads, 1)

    def test_legacy_multiprocess_still_selects_both_processes(self):
        options = RuntimeExecutionConfig().with_cli_args(
            parse_args(["--multiprocess"])
        )
        self.assertEqual(options.camera_backend, "process")
        self.assertEqual(options.sign_backend, "process")

    def test_multiprocess_camera_shortcut_selects_camera_only(self):
        options = RuntimeExecutionConfig().with_cli_args(
            parse_args(["--multiprocess-camera"])
        )
        self.assertEqual(options.camera_backend, "process")
        self.assertEqual(options.sign_backend, "thread")

    def test_sign_thread_budget_requires_sign_process(self):
        with self.assertRaisesRegex(ValueError, "requires sign_backend"):
            RuntimeExecutionConfig().with_cli_args(
                parse_args(["--sign-intra-op-threads", "1"])
            )
        options = RuntimeExecutionConfig().with_cli_args(parse_args([
            "--sign-execution", "process", "--sign-intra-op-threads", "3"
        ]))
        self.assertEqual(options.sign_intra_op_threads, 3)

    def test_process_backends_are_rejected_for_simulator_modes(self):
        options = RuntimeExecutionConfig(camera_backend="process")
        with self.assertRaisesRegex(ValueError, "only in physical city/race"):
            options.validate_for_mode("carla")
        self.assertIs(options.validate_for_mode("city"), options)

    def test_simulator_mode_ignores_saved_physical_process_profile_but_rejects_cli_process(self):
        config = SimpleNamespace(
            MODE="carla",
            RUNTIME_EXECUTION_CONFIG=RuntimeExecutionConfig(
                camera_backend="process",
                sign_backend="process",
            ),
        )
        resolved = apply_runtime_execution_cli_overrides(
            config, parse_args(["--mode", "carla"])
        )
        self.assertEqual(resolved, RuntimeExecutionConfig())
        self.assertEqual(config.MULTIPROCESS_CAMERA, False)
        self.assertEqual(config.MULTIPROCESS_SIGN_DETECTOR, False)

        with self.assertRaisesRegex(ValueError, "only in physical city/race"):
            apply_runtime_execution_cli_overrides(
                config, parse_args(["--mode", "carla", "--camera-execution", "process"])
            )

    def test_capability_contract_keeps_control_and_lane_ownership_fixed(self):
        options = RuntimeExecutionConfig(camera_backend="process", sign_backend="thread")
        capabilities = build_execution_capabilities(
            "race", options, platform_name="linux"
        )
        components = capabilities["components"]
        self.assertEqual(
            components["camera_capture"]["available_backends"],
            ["in-process", "process"],
        )
        self.assertTrue(components["camera_capture"]["experimental"])
        self.assertEqual(components["lane_perception"]["selected_backend"], "thread")
        self.assertFalse(components["middleware_executor"]["callbacks_concurrent"])
        self.assertFalse(components["control"]["configurable"])
        self.assertFalse(components["arduino_serial"]["configurable"])

    def test_apply_to_config_preserves_separate_adapter_switches(self):
        options = RuntimeExecutionConfig(camera_backend="process", sign_backend="thread")
        config = SimpleNamespace()
        options.apply_to(config)
        self.assertTrue(config.MULTIPROCESS_CAMERA)
        self.assertFalse(config.MULTIPROCESS_SIGN_DETECTOR)
        self.assertIsNone(config.MULTIPROCESS_SIGN_INTRA_OP_THREADS)


if __name__ == "__main__":
    unittest.main()
