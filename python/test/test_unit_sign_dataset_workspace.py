"""Hardware-free tests for the traffic-sign dataset workspace and trainer."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

from train_sign_detector.classification import (
    FEATURE_COUNT,
    LEGACY_FEATURE_VERSION,
    _compute_hog,
    _lighting_variants,
    extract_features,
    load_dataset,
)
from train_sign_detector.dataset_store import SignDatasetStore
from train_sign_detector.workspace import (
    SignDatasetWorkspaceServer,
    normalize_bbox,
)


class FakeCamera:
    def __init__(self, config=None):
        self.camera_initialized = True
        self.requested_frame_rate = 20.0
        self.measured_frame_rate = 20.0
        self.released = False

    def set_frame_rate(self, fps):
        self.requested_frame_rate = float(fps)

    def capture_frame(self, with_resize=False):
        frame = np.zeros((60, 80, 3), dtype=np.uint8)
        return frame, None

    @property
    def last_capture_valid(self):
        return True

    def release(self):
        self.released = True


class SignDatasetStoreTests(unittest.TestCase):
    def test_save_creates_labelled_png_and_metadata_sidecar(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            sample = store.save(
                image,
                1,
                {"technique": "far_range", "lighting": "shadow"},
            )

            self.assertEqual(sample["class_id"], 1)
            self.assertEqual(sample["label"], "STOP")
            self.assertTrue(sample["filename"].endswith("_STOP.png"))
            path = store.resolve(1, sample["filename"])
            self.assertTrue(path.is_file())
            self.assertEqual(store.load_metadata(path)["sample_type"], "traffic_sign_crop")
            self.assertEqual(store.count(), 1)
            self.assertEqual(store.folders()[1]["count"], 1)
            self.assertEqual(store.folders()[1]["label"], "STOP")

    def test_resolve_rejects_traversal_and_unknown_class(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            with self.assertRaises(ValueError):
                store.resolve(1, "../1/000001_STOP.png")
            with self.assertRaises(ValueError):
                store.resolve(99, "000001_UNKNOWN.png")


class SignDatasetWorkspaceTests(unittest.TestCase):
    def create_workspace(self, dataset_dir):
        return SignDatasetWorkspaceServer(
            SimpleNamespace(),
            dataset_dir=dataset_dir,
            host="127.0.0.1",
            port=5052,
            target_fps=20,
            camera_factory=FakeCamera,
        )

    def test_rectangle_is_checked_in_source_frame_coordinates(self):
        shape = (60, 80, 3)
        self.assertEqual(
            normalize_bbox({"x1": 10, "y1": 12, "x2": 40, "y2": 42}, shape),
            (10, 12, 40, 42),
        )
        with self.assertRaisesRegex(ValueError, "outside"):
            normalize_bbox({"x1": 10, "y1": 12, "x2": 90, "y2": 42}, shape)
        with self.assertRaisesRegex(ValueError, "too small"):
            normalize_bbox({"x1": 10, "y1": 12, "x2": 14, "y2": 16}, shape)

    def test_api_saves_exact_selected_frame_crop_and_context(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            frame = np.zeros((60, 80, 3), dtype=np.uint8)
            frame[10:31, 10:31] = (20, 120, 230)
            workspace._publish(frame)
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples",
                json={
                    "class_id": 1,
                    "frame_sequence": 1,
                    "bbox": {"x1": 10, "y1": 10, "x2": 30, "y2": 30},
                    "technique": "far_range",
                    "lighting": "shadow",
                    "view_angle": "oblique",
                    "padding_percent": 5,
                    "note": "sample note",
                },
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            payload = response.get_json()
            sample = payload["sample"]
            self.assertEqual(sample["class_id"], 1)
            self.assertEqual(sample["metadata"]["lighting"], "shadow")
            self.assertEqual(sample["metadata"]["view_angle"], "oblique")
            self.assertEqual(sample["metadata"]["sample_type"], "traffic_sign_crop")

            image_response = client.get(sample["url"], base_url="http://localhost")
            self.assertEqual(image_response.status_code, 200)
            self.assertEqual(image_response.mimetype, "image/png")
            saved = cv2.imdecode(
                np.frombuffer(image_response.data, dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            self.assertEqual(saved.shape[:2], (22, 22))
            image_response.close()
            self.assertEqual(workspace.store.count(1), 1)
            workspace.stop()
            self.assertTrue(workspace.camera.released)

    def test_workspace_page_renders_and_inline_javascript_parses(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            try:
                response = workspace.create_app().test_client().get(
                    "/", base_url="http://localhost"
                )
                self.assertEqual(response.status_code, 200)
                page = response.get_data(as_text=True)
                for marker in (
                    'id="selection_canvas"',
                    'id="label_grid"',
                    'id="cancel_crop"',
                    'id="gallery_content"',
                    'data-view="folders"',
                    'data-view="large"',
                    'data-view="details"',
                    'data-view="list"',
                ):
                    self.assertIn(marker, page)

                scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
                self.assertEqual(len(scripts), 1)
                self.assertNotIn("framePinReady", scripts[0])
                self.assertNotIn("/pin", scripts[0])
                self.assertIn('$("cancel_crop").onclick=', scripts[0])
                self.assertIn("resumeLiveStream();", scripts[0])
                self.assertIn('const valid=w>=8&&h>=8&&Number.isInteger(selectionSequence)', scripts[0])
                node = shutil.which("node")
                if node is None:
                    self.skipTest("Node.js is unavailable; browser script syntax not checked.")
                script_path = Path(temporary) / "workspace.js"
                script_path.write_text(scripts[0], encoding="utf-8")
                checked = subprocess.run(
                    [node, "--check", str(script_path)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(
                    checked.returncode,
                    0,
                    checked.stderr or checked.stdout,
                )
            finally:
                workspace.stop()

    def test_pinned_frame_survives_camera_ring_buffer_rotation(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            original = np.full((60, 80, 3), 31, dtype=np.uint8)
            workspace._publish(original)
            self.assertTrue(workspace.pin_frame(1))

            for value in range(10, 20):
                workspace._publish(
                    np.full((60, 80, 3), value, dtype=np.uint8)
                )

            sequence, saved_frame = workspace._frame_by_sequence(1)
            self.assertEqual(sequence, 1)
            np.testing.assert_array_equal(saved_frame, original)

            workspace.release_pinned_frame(1)
            self.assertIsNone(workspace._frame_by_sequence(1)[0])
            workspace.stop()

    def test_same_browser_frame_can_be_saved_twice_without_repinning(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            original = np.zeros((60, 80, 3), dtype=np.uint8)
            original[8:34, 8:34] = (20, 100, 220)
            original[8:34, 42:68] = (220, 100, 20)
            workspace._publish(original)
            client = workspace.create_app().test_client()

            frame_response = client.get(
                "/api/frame.jpg", base_url="http://localhost"
            )
            self.assertEqual(frame_response.status_code, 200)
            sequence = int(frame_response.headers["X-Frame-Sequence"])
            displayed = cv2.imdecode(
                np.frombuffer(frame_response.data, dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            frame_response.close()

            # The live frame does not need to change between crops. Advance
            # the producer enough to evict the source from its short ring.
            for value in range(10, 20):
                workspace._publish(
                    np.full((60, 80, 3), value, dtype=np.uint8)
                )
            self.assertFalse(any(seq == sequence for seq, _ in workspace._frames))

            selections = (
                (1, {"x1": 8, "y1": 8, "x2": 34, "y2": 34}, displayed[8:34, 8:34]),
                (2, {"x1": 42, "y1": 8, "x2": 68, "y2": 34}, displayed[8:34, 42:68]),
            )
            for class_id, bbox, expected_crop in selections:
                response = client.post(
                    "/api/samples",
                    json={
                        "class_id": class_id,
                        "frame_sequence": sequence,
                        "bbox": bbox,
                        "technique": "natural",
                        "lighting": "unknown",
                        "view_angle": "front",
                        "padding_percent": 0,
                        "note": "repeat crop from same displayed frame",
                    },
                    base_url="http://localhost",
                )
                self.assertEqual(response.status_code, 200, response.get_json())
                filename = response.get_json()["sample"]["filename"]
                saved_path = workspace.store.resolve(class_id, filename)
                saved_crop = cv2.imread(str(saved_path), cv2.IMREAD_COLOR)
                np.testing.assert_array_equal(saved_crop, expected_crop)

            self.assertEqual(workspace.store.count(), 2)
            workspace.stop()

    def test_expired_frame_and_invalid_bbox_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            workspace._publish(np.zeros((60, 80, 3), dtype=np.uint8))
            client = workspace.create_app().test_client()
            common = {
                "class_id": 1,
                "bbox": {"x1": 1, "y1": 1, "x2": 30, "y2": 30},
                "technique": "natural",
                "lighting": "unknown",
                "view_angle": "unknown",
            }
            stale = dict(common, frame_sequence=99)
            response = client.post(
                "/api/samples", json=stale, base_url="http://localhost"
            )
            self.assertEqual(response.status_code, 409)

            invalid = dict(common, frame_sequence=1)
            invalid["bbox"] = {"x1": 1, "y1": 1, "x2": 100, "y2": 30}
            response = client.post(
                "/api/samples", json=invalid, base_url="http://localhost"
            )
            self.assertEqual(response.status_code, 400)
            workspace.stop()


class SignDatasetTrainingInputTests(unittest.TestCase):
    def test_lighting_augmentation_is_deterministic_and_keeps_shape(self):
        image = np.full((24, 28, 3), 127, dtype=np.uint8)
        first = _lighting_variants(image)
        second = _lighting_variants(image)
        self.assertEqual(len(first), 2)
        for left, right in zip(first, second):
            self.assertEqual(left.shape, image.shape)
            self.assertEqual(left.dtype, np.uint8)
            np.testing.assert_array_equal(left, right)
        self.assertFalse(np.array_equal(first[0], first[1]))

    def test_shared_feature_extractor_returns_fixed_vector(self):
        image = np.zeros((37, 30, 3), dtype=np.uint8)
        self.assertEqual(extract_features(image).shape, (FEATURE_COUNT,))

    def test_legacy_feature_contract_keeps_l2_hsv_histogram(self):
        image = np.full((29, 34, 3), (30, 120, 210), dtype=np.uint8)
        resized = cv2.resize(image, (32, 32), interpolation=cv2.INTER_LINEAR)
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        histogram = cv2.calcHist(
            [hsv], [0, 1], None, [16, 16], [0, 180, 0, 256]
        )
        cv2.normalize(histogram, histogram)
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        expected = np.concatenate((
            histogram.reshape(-1),
            _compute_hog(gray),
        )).astype(np.float32)
        actual = extract_features(image, LEGACY_FEATURE_VERSION)
        np.testing.assert_allclose(actual, expected, rtol=1e-6, atol=1e-7)

    def test_collected_dataset_requires_crop_metadata_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "collected_dataset"
            class_dir = root / "1"
            class_dir.mkdir(parents=True)
            image = np.zeros((32, 32, 3), dtype=np.uint8)
            image[4:28, 8:24] = (25, 100, 220)

            first = class_dir / "000001_STOP.png"
            self.assertTrue(cv2.imwrite(str(first), image))
            first.with_suffix(".json").write_text(
                json.dumps({"sample_type": "traffic_sign_crop"}),
                encoding="utf-8",
            )

            # Legacy full-frame captures without crop metadata are ignored.
            legacy = class_dir / "000002_STOP.png"
            self.assertTrue(cv2.imwrite(str(legacy), image))

            # An exact duplicate crop does not inflate the training set.
            duplicate = class_dir / "000003_STOP.png"
            self.assertTrue(cv2.imwrite(str(duplicate), image))
            duplicate.with_suffix(".json").write_text(
                json.dumps({"sample_type": "traffic_sign_crop"}),
                encoding="utf-8",
            )

            with mock.patch(
                "train_sign_detector.classification.COLLECTED_DATASET_PATH",
                root,
            ):
                features, labels = load_dataset(root)

            self.assertEqual(features.shape, (1, FEATURE_COUNT))
            np.testing.assert_array_equal(labels, np.asarray([1], dtype=np.int32))


if __name__ == "__main__":
    unittest.main()
