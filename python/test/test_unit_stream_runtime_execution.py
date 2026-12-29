"""Tests for Stream Runtime & Execution profile persistence and health."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from stream import WebStreamer
from utils import runtime_execution


class StreamRuntimeExecutionApiTests(unittest.TestCase):
    def setUp(self):
        import stream

        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.profile_path = Path(self.tempdir.name) / "runtime-execution.json"
        self.base_patch = patch.object(stream, "BASE_DIR", self.tempdir.name)
        self.base_patch.start()
        self.addCleanup(self.base_patch.stop)
        self.profile_patch = patch.object(
            runtime_execution, "DEFAULT_RUNTIME_EXECUTION_PATH", self.profile_path
        )
        self.profile_patch.start()
        self.addCleanup(self.profile_patch.stop)
        self.env_patch = patch.dict(os.environ, {"STREAM_USERNAME": "", "STREAM_PASSWORD": ""})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def client(self, *, mode="race", controls=True, config_overrides=None):
        config = SimpleNamespace(
            MODE=mode,
            STREAM=True,
            STREAM_ALLOW_CONTROL=controls,
            OUTPUT_DIR="output",
        )
        for name, value in (config_overrides or {}).items():
            setattr(config, name, value)
        return WebStreamer(config).app.test_client(), config

    def test_get_reports_versioned_safe_defaults_and_no_restart(self):
        client, config = self.client()
        response = client.get("/api/runtime-execution")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["saved"]["camera_backend"], "in-process")
        self.assertEqual(payload["saved"]["sign_backend"], "thread")
        self.assertEqual(payload["active"], payload["saved"])
        self.assertFalse(payload["restart_required"])
        self.assertEqual(payload["apply_policy"], "next_start_only")
        self.assertFalse(config.MULTIPROCESS_CAMERA if hasattr(config, "MULTIPROCESS_CAMERA") else False)

    def test_post_saves_desired_topology_without_mutating_active_runtime(self):
        client, config = self.client()
        response = client.post("/api/runtime-execution", json={
            "schema_version": 1,
            "camera_backend": "process",
            "sign_backend": "thread",
            "sign_intra_op_threads": 2,
        })
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["saved"]["camera_backend"], "process")
        self.assertEqual(payload["active"]["camera_backend"], "in-process")
        self.assertTrue(payload["restart_required"])
        self.assertFalse(getattr(config, "MULTIPROCESS_CAMERA", False))
        self.assertEqual(runtime_execution.load_runtime_execution_config().camera_backend, "process")

    def test_read_only_stream_cannot_change_runtime_profile(self):
        client, _ = self.client(controls=False)
        response = client.post("/api/runtime-execution", json={
            "schema_version": 1,
            "camera_backend": "process",
            "sign_backend": "thread",
            "sign_intra_op_threads": 2,
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.profile_path.exists())

    def test_invalid_profiles_and_unknown_fields_are_rejected(self):
        client, _ = self.client()
        invalid = (
            {"schema_version": 2, "camera_backend": "process", "sign_backend": "thread", "sign_intra_op_threads": 2},
            {"schema_version": 1, "camera_backend": "fork", "sign_backend": "thread", "sign_intra_op_threads": 2},
            {"schema_version": 1, "camera_backend": "process", "sign_backend": "thread", "sign_intra_op_threads": True},
            {"schema_version": 1, "camera_backend": "process", "sign_backend": "thread", "sign_intra_op_threads": 2, "secret": "no"},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                response = client.post("/api/runtime-execution", json=payload)
                self.assertEqual(response.status_code, 400)
        self.assertFalse(self.profile_path.exists())

    def test_process_backend_is_rejected_for_simulator_mode(self):
        client, _ = self.client(mode="carla")
        response = client.post("/api/runtime-execution", json={
            "schema_version": 1,
            "camera_backend": "process",
            "sign_backend": "thread",
            "sign_intra_op_threads": 2,
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("physical city/race", response.get_json()["message"])

    def test_runtime_execution_api_includes_worker_registry_snapshot(self):
        class Registry:
            def snapshot(self):
                return {
                    "schema_version": 1,
                    "worker_count": 1,
                    "workers": [{
                        "name": "lane_perception",
                        "state": "running",
                        "available": True,
                        "details": {"queue_policy": "latest-only"},
                    }],
                }

        robot = SimpleNamespace(
            _perception_middleware=SimpleNamespace(worker_registry=Registry())
        )
        client, _ = self.client(config_overrides={"runtime_robot": robot})

        response = client.get("/api/runtime-execution")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["worker_registry"]["workers"][0]["name"],
            "lane_perception",
        )

    def test_worker_health_snapshot_reports_camera_and_sign_threads(self):
        class Worker:
            def __init__(self, name):
                self.name = name
                self.ident = 23

            def is_alive(self):
                return True

        class SignWorker:
            def __init__(self):
                self._worker = Worker("sign-detector")

            def status(self):
                return {"worker_alive": True, "queue_depth": 1, "completed": 7}

        camera = SimpleNamespace(
            camera_initialized=True,
            frame_sequence=42,
            measured_frame_rate=29.5,
            _shared_capture=None,
        )
        robot = SimpleNamespace(camera=camera, _sign_worker=SignWorker())
        client, _ = self.client(config_overrides={
            "runtime_robot": robot,
            "WITH_SIGN": True,
            "RUNTIME_EXECUTION_CONFIG": runtime_execution.RuntimeExecutionConfig(),
        })
        payload = client.get("/api/runtime-execution").get_json()
        self.assertEqual(payload["workers"]["camera_capture"]["state"], "running")
        self.assertEqual(payload["workers"]["sign_inference"]["state"], "running")
        self.assertEqual(payload["workers"]["sign_inference"]["details"]["queue_depth"], 1)


if __name__ == "__main__":
    unittest.main()
