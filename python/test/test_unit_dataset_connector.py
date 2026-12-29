import io
import json
import os
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from dataset_connector.server import DatasetConnectorServer


class FakeCamera:
    def __init__(self, config):
        self.camera_initialized = True
        self.measured_frame_rate = 30.0
        self.width = getattr(config, "CAM_WIDTH", 64)
        self.height = getattr(config, "CAM_HEIGHT", 48)
        self.last_capture_valid = True
        self.frame = np.full(
            (self.height, self.width, 3),
            120,
            dtype=np.uint8,
        )

    def set_frame_rate(self, fps):
        self.measured_frame_rate = float(fps)

    def capture_frame(self, with_resize=False):
        return self.frame.copy(), None

    def release(self):
        self.camera_initialized = False


class DatasetConnectorTests(unittest.TestCase):
    def test_remote_bind_requires_explicit_unsafe_access_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = types.SimpleNamespace(CAMERA_MODE="webcam")
            with patch.dict(os.environ, {"DATASET_CONNECTOR_ALLOW_UNAUTHENTICATED_REMOTE": ""}):
                with self.assertRaisesRegex(ValueError, "no authentication or TLS"):
                    DatasetConnectorServer(
                        config,
                        dataset_dir=Path(tmp) / "dataset",
                        calibration_file=Path(tmp) / "dataset" / "calibration.npz",
                        host="0.0.0.0",
                    )

    def test_local_dataset_connector_rejects_cross_origin_mutations_and_rebinding_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                client = server.create_app().test_client()

                cross_origin = client.post(
                    "/api/clear",
                    headers={"Origin": "http://attacker.example"},
                )
                self.assertEqual(cross_origin.status_code, 403)

                rebound_host = client.get("/", base_url="http://attacker.example")
                self.assertEqual(rebound_host.status_code, 403)

                same_origin = client.post(
                    "/api/clear",
                    headers={"Origin": "http://localhost"},
                )
                self.assertEqual(same_origin.status_code, 200)

    def make_server(self, tmp):
        config = types.SimpleNamespace(
            CAMERA_MODE="webcam",
            USBCAM_ADDR=0,
            CAM_WIDTH=64,
            CAM_HEIGHT=48,
            CAMERA_FALLBACK_TO_OPENCV=True,
            APPLY_CAMERA_CALIBRATION=False,
        )
        return DatasetConnectorServer(
            config,
            dataset_dir=Path(tmp) / "dataset",
            calibration_file=(
                Path(tmp)
                / "dataset"
                / ".active_camera_calibration.npz"
            ),
            port=5051,
            target_fps=30,
        )

    @staticmethod
    def valid_calibration_bytes(path):
        np.savez(
            path,
            cameraMatrix=np.array(
                [
                    [100.0, 0.0, 32.0],
                    [0.0, 100.0, 24.0],
                    [0.0, 0.0, 1.0],
                ],
                dtype=np.float64,
            ),
            distCoeffs=np.zeros((5, 1), dtype=np.float64),
            imageSize=np.array([64, 48], dtype=np.int32),
            metadata=json.dumps(
                {
                    "format_version": 3,
                    "calibration_model": "pinhole",
                    "quality_status": "pass",
                    "acceptable_for_runtime": True,
                }
            ),
        )

    def test_capture_gallery_delete_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                server.start()
                server._publish(server.camera.frame)
                try:
                    client = server.create_app().test_client()
                    response = client.post("/api/capture")
                    self.assertEqual(response.status_code, 201)
                    self.assertEqual(
                        response.get_json()["filename"],
                        "frame_000001.jpg",
                    )

                    listed = client.get("/api/captures")
                    self.assertEqual(listed.status_code, 200)
                    self.assertEqual(
                        listed.get_json()["captures"][0]["filename"],
                        "frame_000001.jpg",
                    )

                    deleted = client.delete(
                        "/api/captures/frame_000001.jpg"
                    )
                    self.assertEqual(deleted.status_code, 200)

                    client.post("/api/capture")
                    cleared = client.post("/api/clear")
                    self.assertEqual(cleared.status_code, 200)
                    self.assertEqual(cleared.get_json()["removed"], 1)
                    self.assertEqual(server.image_store.count(), 0)
                finally:
                    server.stop()

    def test_empty_dataset_download_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                response = server.create_app().test_client().get(
                    "/api/dataset/download"
                )
                self.assertEqual(response.status_code, 409)

    def test_zip_contains_only_captured_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                server.start()
                server._publish(server.camera.frame)
                try:
                    server.capture()
                    server.capture()
                    archive = server.build_zip()
                    try:
                        with zipfile.ZipFile(archive) as zf:
                            self.assertEqual(
                                zf.namelist(),
                                [
                                    "frame_000001.jpg",
                                    "frame_000002.jpg",
                                ],
                            )
                    finally:
                        archive.close()
                finally:
                    server.stop()

    def test_calibrated_preview_requires_calibration(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                response = server.create_app().test_client().post(
                    "/api/preview",
                    json={"mode": "calibrated"},
                )
                self.assertEqual(response.status_code, 409)

    def test_valid_calibration_can_activate_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                self.valid_calibration_bytes(
                    server.calibration_file
                )
                server._load_existing_calibration()
                client = server.create_app().test_client()
                status = client.get("/api/status").get_json()
                self.assertTrue(status["calibration"]["available"])

                response = client.post(
                    "/api/preview",
                    json={"mode": "calibrated"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.get_json()["preview_mode"],
                    "calibrated",
                )

    def test_valid_calibration_upload_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                source = Path(tmp) / "camera_calibration.npz"
                self.valid_calibration_bytes(source)

                with source.open("rb") as handle:
                    response = server.create_app().test_client().post(
                        "/api/calibration/upload",
                        data={
                            "file": (
                                handle,
                                "camera_calibration.npz",
                            )
                        },
                        content_type="multipart/form-data",
                    )

                self.assertEqual(response.status_code, 200)
                self.assertTrue(
                    response.get_json()["calibration"]["available"]
                )

    def test_invalid_npz_upload_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                response = server.create_app().test_client().post(
                    "/api/calibration/upload",
                    data={
                        "file": (
                            io.BytesIO(b"not a valid npz"),
                            "camera_calibration.npz",
                        )
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 422)

    def test_upload_rejects_non_npz(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                response = server.create_app().test_client().post(
                    "/api/calibration/upload",
                    data={
                        "file": (
                            io.BytesIO(b"invalid"),
                            "calibration.txt",
                        )
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 422)

    def test_raw_capture_preview_works_without_calibration(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("dataset_connector.server.Camera", FakeCamera):
                server = self.make_server(tmp)
                server.start()
                server._publish(server.camera.frame)
                try:
                    server.capture()
                    response = server.create_app().test_client().get(
                        "/api/captures/frame_000001.jpg?view=raw"
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        response.mimetype,
                        "image/jpeg",
                    )
                finally:
                    server.stop()


if __name__ == "__main__":
    unittest.main()
