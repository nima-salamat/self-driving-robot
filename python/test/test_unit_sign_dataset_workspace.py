"""Hardware-free tests for the traffic-sign dataset workspace and trainer."""

import io
import json
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

from train_sign_detector.classification import (
    FEATURE_COUNT,
    FEATURE_VERSION,
    IMAGE_SIZE,
    LEGACY_FEATURE_VERSION,
    V3_COLOR_FEATURE_COUNT,
    V3_FEATURE_COUNT,
    V3_FEATURE_VERSION,
    V4_COLOR_FEATURE_COUNT,
    V4_HOG_FEATURE_COUNT,
    _compute_hog,
    _lighting_variants,
    _augment_training_data,
    _directional_rotation_features,
    _directional_rotation_variants,
    _stratified_split,
    extract_features,
    load_dataset,
    train_and_evaluate,
)
from calibration.asset_store import DEFAULT_CALIBRATION_REFERENCE

from train_sign_detector.open_set import (
    calibrate_class_envelopes,
    classify_with_envelope,
    load_calibration,
    save_calibration,
)
from train_sign_detector.dataset_store import SignDatasetStore
from traffic_sign_detector.svm_detector import TrafficSignDetector
from vision.apriltag import (
    ApriltagDetector,
    crop_debug_frame_roi,
    merge_debug_frame_roi,
    translate_apriltag_detections,
)
from utils.roi_manager import crop_image
from train_sign_detector.workspace import (
    SignDatasetWorkspaceServer,
    _workspace_access_urls,
    normalize_bbox,
    main as workspace_main,
)
from modes.physical_runtime import PhysicalModeRuntimeMixin


class FakeDetector:
    def __init__(self):
        self.model = object()
        self.model_type = "svm"
        self.feature_version = "hs-hist-hog-clahe-v2"
        self.hide_rejected_debug = False

    def set_debug_overlay_options(self, *, hide_rejected=False):
        self.hide_rejected_debug = bool(hide_rejected)

    def process_frame(self, frame, debug_frame=None):
        target = debug_frame if debug_frame is not None else frame.copy()
        cv2.rectangle(target, (8, 8), (28, 28), (0, 255, 0), 2)
        return {
            "detections": [{
                "text": "STOP",
                "sign_type": 1,
                "coordinate": [(8, 8), (28, 28)],
            }]
        }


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

    def test_start_index_is_persistent_and_global_across_classes(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            store.set_start_index(1000)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)

            first = store.save(image, 1, {})
            second = store.save(image, 2, {})
            self.assertEqual(first["filename"], "001000_STOP.png")
            self.assertEqual(second["filename"], "001001_TURN_RIGHT.png")

            reopened = SignDatasetStore(temporary)
            self.assertEqual(reopened.start_index, 1000)
            third = reopened.save(image, 3, {})
            self.assertEqual(third["filename"], "001002_TURN_LEFT.png")

    def test_apply_start_index_renumbers_existing_samples_and_updates_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            first = store.save(image, 1, {"note": "first sample"})
            second = store.save(image + 20, 2, {"note": "second sample"})
            third = store.save(image + 40, 1, {"note": "third sample"})
            original_paths = [
                store.resolve(item["class_id"], item["filename"])
                for item in (first, second, third)
            ]

            start_index, renamed_count = store.apply_start_index(2000)

            self.assertEqual(start_index, 2000)
            self.assertEqual(renamed_count, 3)
            expected = (
                (1, "002000_STOP.png", "first sample"),
                (2, "002001_TURN_RIGHT.png", "second sample"),
                (1, "002002_STOP.png", "third sample"),
            )
            for (class_id, filename, note), old_path in zip(expected, original_paths):
                new_path = store.resolve(class_id, filename)
                self.assertTrue(new_path.is_file())
                self.assertFalse(old_path.exists())
                metadata = store.load_metadata(new_path)
                self.assertEqual(metadata["note"], note)
                self.assertEqual(metadata["filename"], filename)

            self.assertEqual(store.count(), 3)
            next_sample = store.save(image, 5, {"note": "new capture"})
            self.assertEqual(next_sample["filename"], "002003_PARK.png")
            self.assertEqual(store.start_index, 2000)

    def test_apply_start_index_refuses_orphan_metadata_collision_without_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            sample = store.save(
                np.full((24, 28, 3), 127, dtype=np.uint8),
                1,
                {"note": "keep me"},
            )
            original_path = store.resolve(1, sample["filename"])
            original_metadata = original_path.with_suffix(".json").read_bytes()
            orphan_metadata = store.dataset_dir / "1" / "000050_STOP.json"
            orphan_metadata.write_text('{"note":"unrelated"}', encoding="utf-8")

            with self.assertRaises(FileExistsError):
                store.apply_start_index(50)

            self.assertTrue(original_path.is_file())
            self.assertEqual(original_path.with_suffix(".json").read_bytes(), original_metadata)
            self.assertEqual(orphan_metadata.read_text(encoding="utf-8"), '{"note":"unrelated"}')
            self.assertEqual(store.start_index, 1)
            self.assertFalse(any(store.dataset_dir.glob(".renumber-*")))

    def test_delete_all_removes_images_and_sidecars_but_preserves_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(Path(temporary) / "dataset")
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            first = store.save(image, 1, {"note": "first"})
            second = store.save(image, 5, {"note": "second"})
            keep_file = store.dataset_dir / "1" / "keep.txt"
            keep_file.write_text("not a dataset image", encoding="utf-8")
            store.set_start_index(1500)

            deleted_count = store.delete_all()

            self.assertEqual(deleted_count, 2)
            self.assertEqual(store.count(), 0)
            self.assertFalse(store.resolve(1, first["filename"]).exists())
            self.assertFalse(store.resolve(5, second["filename"]).with_suffix(".json").exists())
            self.assertTrue(keep_file.is_file())
            self.assertEqual(SignDatasetStore(store.dataset_dir).start_index, 1500)
            self.assertTrue((store.dataset_dir / "0").is_dir())
            self.assertTrue((store.dataset_dir / "5").is_dir())

    def test_write_archive_contains_numeric_class_folders_images_and_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            dataset_dir = Path(temporary) / "dataset"
            store = SignDatasetStore(dataset_dir)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            sample = store.save(image, 1, {"note": "archive metadata"})
            store.set_start_index(1000)
            archive_path = Path(temporary) / "dataset-export.zip"

            count = store.write_archive(archive_path)

            self.assertEqual(count, 1)
            with zipfile.ZipFile(archive_path) as archive:
                names = set(archive.namelist())
                self.assertTrue({f"{class_id}/" for class_id in range(6)}.issubset(names))
                self.assertIn(f"1/{sample['filename']}", names)
                self.assertIn(f"1/{Path(sample['filename']).with_suffix('.json').name}", names)
                self.assertNotIn(".collector_settings.json", names)

    def test_server_pagination_search_and_lightweight_refs(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            store.save(image, 1, {"note": "brown wooden eye frame"})
            second = image.copy()
            second[0, 0] = (1, 2, 3)
            store.save(second, 1, {"note": "red stop sign close-up"})
            store.save(np.full_like(image, 80), 0, {"note": "unknown background"})

            page, total = store.sample_page(1, offset=0, limit=1)
            self.assertEqual(total, 2)
            self.assertEqual(len(page), 1)
            self.assertIn("metadata", page[0])

            second_page, second_total = store.sample_page(1, offset=1, limit=1)
            self.assertEqual(second_total, 2)
            self.assertEqual(len(second_page), 1)
            self.assertNotEqual(page[0]["filename"], second_page[0]["filename"])

            matching, matching_total = store.sample_page(
                1, offset=0, limit=48, query="wooden eye"
            )
            self.assertEqual(matching_total, 1)
            self.assertIn("brown wooden eye", matching[0]["metadata"]["note"])

            refs = store.sample_refs(1, query="stop sign")
            self.assertEqual(len(refs), 1)
            self.assertNotIn("metadata", refs[0])
            self.assertTrue(refs[0]["url"].startswith("/api/samples/1/"))

    def test_folders_counts_files_without_loading_each_metadata_sidecar(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            store.save(image, 1, {"note": "stop sign"})
            with mock.patch.object(
                store, "load_metadata", side_effect=AssertionError("metadata should not be loaded")
            ):
                folders = store.folders()
            stop = next(item for item in folders if item["class_id"] == 1)
            self.assertEqual(stop["count"], 1)
            self.assertIsNotNone(stop["preview_url"])

    def test_resolve_rejects_traversal_and_unknown_class(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            with self.assertRaises(ValueError):
                store.resolve(1, "../1/000001_STOP.png")
            with self.assertRaises(ValueError):
                store.resolve(99, "000001_UNKNOWN.png")

    def test_delete_many_removes_images_and_metadata_as_one_validated_batch(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            image = np.full((24, 28, 3), 127, dtype=np.uint8)
            first = store.save(image, 1, {"note": "first"})
            second = store.save(image, 2, {"note": "second"})
            first_path = store.resolve(first["class_id"], first["filename"])
            second_path = store.resolve(second["class_id"], second["filename"])

            deleted = store.delete_many([
                {"class_id": first["class_id"], "filename": first["filename"]},
                {"class_id": second["class_id"], "filename": second["filename"]},
            ])

            self.assertEqual(len(deleted), 2)
            self.assertFalse(first_path.exists())
            self.assertFalse(first_path.with_suffix(".json").exists())
            self.assertFalse(second_path.exists())
            self.assertFalse(second_path.with_suffix(".json").exists())
            self.assertEqual(store.count(), 0)

    def test_delete_many_validates_all_samples_before_moving_any_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            sample = store.save(
                np.full((24, 28, 3), 127, dtype=np.uint8), 1, {}
            )
            path = store.resolve(sample["class_id"], sample["filename"])

            with self.assertRaises(FileNotFoundError):
                store.delete_many([
                    {"class_id": sample["class_id"], "filename": sample["filename"]},
                    {"class_id": 1, "filename": "999999_STOP.png"},
                ])

            self.assertTrue(path.is_file())
            self.assertEqual(store.count(), 1)


    def test_move_many_preserves_image_bytes_and_updates_destination_label_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            image = np.zeros((24, 28, 3), dtype=np.uint8)
            image[3:20, 6:23] = (15, 110, 230)
            first = store.save(image, 1, {"note": "move me", "technique": "far_range"})
            second = store.save(np.full((20, 22, 3), 77, dtype=np.uint8), 2, {"note": "also move"})
            original_first = store.resolve(1, first["filename"])
            original_second = store.resolve(2, second["filename"])
            first_bytes = original_first.read_bytes()

            result = store.move_many([
                {"class_id": 1, "filename": first["filename"]},
                {"class_id": 2, "filename": second["filename"]},
            ], 3)

            self.assertEqual(len(result["moved"]), 2)
            self.assertEqual(result["unchanged"], [])
            moved_first = next(item for item in result["moved"] if item["source_filename"] == first["filename"])
            self.assertEqual(moved_first["source_class_id"], 1)
            self.assertEqual(moved_first["class_id"], 3)
            self.assertEqual(moved_first["label"], "TURN LEFT")
            self.assertTrue(moved_first["filename"].endswith("_TURN_LEFT.png"))
            destination = store.resolve(3, moved_first["filename"])
            self.assertEqual(destination.read_bytes(), first_bytes)
            metadata = store.load_metadata(destination)
            self.assertEqual(metadata["label_id"], 3)
            self.assertEqual(metadata["label"], "TURN LEFT")
            self.assertEqual(metadata["filename"], destination.name)
            self.assertEqual(metadata["note"], "move me")
            self.assertEqual(metadata["technique"], "far_range")
            self.assertFalse(original_first.exists())
            self.assertFalse(original_first.with_suffix(".json").exists())
            self.assertFalse(original_second.exists())
            self.assertEqual(store.count(1), 0)
            self.assertEqual(store.count(2), 0)
            self.assertEqual(store.count(3), 2)

    def test_move_many_keeps_legacy_full_frame_excluded_from_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            source_dir = Path(temporary) / "1"
            source_dir.mkdir(exist_ok=True)
            source = source_dir / "legacy.png"
            self.assertTrue(cv2.imwrite(str(source), np.full((16, 16, 3), 90, dtype=np.uint8)))

            result = store.move_many([
                {"class_id": 1, "filename": "legacy.png"}
            ], 2)

            self.assertEqual(len(result["moved"]), 1)
            destination = store.resolve(2, result["moved"][0]["filename"])
            metadata = store.load_metadata(destination)
            self.assertNotIn("sample_type", metadata)
            self.assertEqual(metadata["label_id"], 2)
            self.assertEqual(metadata["label"], "TURN RIGHT")

    def test_move_many_same_destination_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            sample = store.save(np.full((16, 16, 3), 30, dtype=np.uint8), 2, {})
            original = store.resolve(2, sample["filename"])

            result = store.move_many([
                {"class_id": 2, "filename": sample["filename"]}
            ], 2)

            self.assertEqual(result["moved"], [])
            self.assertEqual(len(result["unchanged"]), 1)
            self.assertEqual(result["unchanged"][0]["filename"], sample["filename"])
            self.assertTrue(original.is_file())
            self.assertEqual(store.count(), 1)

    def test_move_many_rolls_back_already_installed_files_after_mid_batch_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            first = store.save(
                np.full((16, 16, 3), 30, dtype=np.uint8), 1, {"note": "first"}
            )
            second = store.save(
                np.full((16, 16, 3), 60, dtype=np.uint8), 2, {"note": "second"}
            )
            original_paths = [
                store.resolve(1, first["filename"]),
                store.resolve(2, second["filename"]),
            ]
            original_bytes = [path.read_bytes() for path in original_paths]
            path_type = type(original_paths[0])
            original_replace = path_type.replace
            install_attempts = {"count": 0}

            def fail_second_install(source, destination):
                destination = Path(destination)
                if destination.parent.name == "3" and source.suffix == ".image":
                    install_attempts["count"] += 1
                    if install_attempts["count"] == 2:
                        raise OSError("simulated destination install failure")
                return original_replace(source, destination)

            with mock.patch.object(path_type, "replace", new=fail_second_install):
                with self.assertRaisesRegex(OSError, "simulated destination install failure"):
                    store.move_many([
                        {"class_id": 1, "filename": first["filename"]},
                        {"class_id": 2, "filename": second["filename"]},
                    ], 3)

            self.assertEqual(install_attempts["count"], 2)
            for original, content in zip(original_paths, original_bytes):
                self.assertTrue(original.is_file())
                self.assertEqual(original.read_bytes(), content)
                self.assertTrue(original.with_suffix(".json").is_file())
            self.assertEqual(store.count(1), 1)
            self.assertEqual(store.count(2), 1)
            self.assertEqual(store.count(3), 0)
            self.assertFalse(any(Path(temporary).glob(".bulk-move-*")))

    def test_move_many_validates_full_selection_before_moving_any_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = SignDatasetStore(temporary)
            sample = store.save(np.full((16, 16, 3), 30, dtype=np.uint8), 1, {})
            original = store.resolve(1, sample["filename"])

            with self.assertRaises(FileNotFoundError):
                store.move_many([
                    {"class_id": 1, "filename": sample["filename"]},
                    {"class_id": 1, "filename": "999999_STOP.png"},
                ], 4)

            self.assertTrue(original.is_file())
            self.assertEqual(store.count(), 1)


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

    def test_picamera_mode_enables_and_validates_npz_undistortion(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = SignDatasetWorkspaceServer.from_options(
                camera_mode="picam",
                dataset_dir=temporary,
                host="127.0.0.1",
                port=5052,
                fps=20,
                camera_factory=FakeCamera,
            )
            try:
                self.assertTrue(workspace.config.APPLY_CAMERA_CALIBRATION)
                self.assertEqual(
                    workspace.config.CAMERA_CALIBRATION_FILE,
                    DEFAULT_CALIBRATION_REFERENCE,
                )
                self.assertTrue(workspace.camera_calibration_info["valid"])
                self.assertEqual(
                    workspace.camera_calibration_info["image_size"],
                    [640, 480],
                )
            finally:
                workspace.stop()

    def test_runtime_detector_loads_bundled_legacy_rtrees_model_without_training(self):
        model_path = Path(__file__).resolve().parents[1] / "assets" / "svm_model.xml"
        self.assertTrue(model_path.is_file(), f"Bundled runtime model is missing: {model_path}")

        detector = TrafficSignDetector(model_path=model_path)

        self.assertIsNotNone(detector.model, detector.model_load_error)
        self.assertEqual(detector.model_type, "rtrees")
        self.assertEqual(detector.feature_version, LEGACY_FEATURE_VERSION)
        self.assertIsNone(detector.model_load_error)

    def test_fresh_workspace_reports_existing_runtime_model_as_available(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            try:
                test_status = workspace.test_status()
                training_status = workspace.training_status()

                self.assertTrue(test_status["available"], test_status)
                self.assertTrue(test_status["model_exists"])
                self.assertEqual(test_status["model_type"], "rtrees")
                self.assertTrue(training_status["model_available"])
                self.assertEqual(training_status["model_type"], "rtrees")
                self.assertEqual(training_status["status"], "idle")
            finally:
                workspace.stop()

    def test_test_detector_retries_after_an_initial_model_load_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)

            class UnavailableDetector:
                model = None
                model_load_error = "model file was temporarily unavailable"

            with mock.patch(
                "traffic_sign_detector.svm_detector.TrafficSignDetector",
                side_effect=[UnavailableDetector(), FakeDetector()],
            ) as factory:
                self.assertIsNone(workspace._get_test_detector())
                self.assertEqual(
                    workspace._test_detector_error,
                    "model file was temporarily unavailable",
                )

                # Simulate expiry of the short negative-cache window.
                workspace._test_detector_checked_at = 0.0
                detector = workspace._get_test_detector()

                self.assertIsNotNone(detector)
                self.assertIsNone(workspace._test_detector_error)
                self.assertEqual(factory.call_count, 2)
            workspace.stop()

    def test_webcam_mode_keeps_camera_calibration_disabled(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = SignDatasetWorkspaceServer.from_options(
                camera_mode="webcam",
                dataset_dir=temporary,
                host="127.0.0.1",
                port=5052,
                fps=20,
                camera_factory=FakeCamera,
            )
            try:
                self.assertFalse(workspace.config.APPLY_CAMERA_CALIBRATION)
                self.assertIsNone(workspace.camera_calibration_info)
            finally:
                workspace.stop()

    def test_picamera_mode_fails_closed_when_npz_profile_is_missing(self):
        camera_factory = mock.Mock()
        config = SimpleNamespace(
            CAMERA_MODE="picam",
            CAMERA_CALIBRATION_FILE=(
                "assets/camera_calibrations/missing-profile.npz"
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(
                RuntimeError,
                "requires a valid .npz camera calibration profile",
            ):
                SignDatasetWorkspaceServer(
                    config,
                    dataset_dir=temporary,
                    host="127.0.0.1",
                    port=5052,
                    target_fps=20,
                    camera_factory=camera_factory,
                )
        camera_factory.assert_not_called()

    def test_remote_bind_is_allowed_and_browser_mutations_remain_same_origin(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = SignDatasetWorkspaceServer(
                SimpleNamespace(),
                dataset_dir=temporary,
                host="0.0.0.0",
                port=5052,
                target_fps=20,
                camera_factory=FakeCamera,
            )
            client = workspace.create_app().test_client()
            remote_base = "http://192.168.1.25"

            page = client.get("/", base_url=remote_base)
            self.assertEqual(page.status_code, 200)

            allowed = client.post(
                "/api/test/debug-options",
                json={"hide_reject_error": True},
                base_url=remote_base,
                headers={"Origin": remote_base},
            )
            self.assertEqual(allowed.status_code, 200, allowed.get_json())
            self.assertTrue(allowed.get_json()["hide_reject_error"])

            blocked = client.post(
                "/api/test/debug-options",
                json={"hide_reject_error": False},
                base_url=remote_base,
                headers={"Origin": "http://untrusted.example"},
            )
            self.assertEqual(blocked.status_code, 403, blocked.get_json())
            workspace.stop()

    def test_train_api_passes_directional_rotation_option_to_training_worker(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            client = workspace.create_app().test_client()
            try:
                with mock.patch.object(
                    workspace,
                    "start_training",
                    return_value=(True, "Training started."),
                ) as start_training:
                    response = client.post(
                        "/api/train",
                        json={"directional_rotation_augmentation": True},
                    )

                self.assertEqual(response.status_code, 202, response.get_json())
                start_training.assert_called_once_with(
                    directional_rotation_augmentation=True
                )
            finally:
                workspace.stop()

    def test_train_api_rejects_non_boolean_directional_rotation_option(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            client = workspace.create_app().test_client()
            try:
                response = client.post(
                    "/api/train",
                    json={"directional_rotation_augmentation": "true"},
                )

                self.assertEqual(response.status_code, 400, response.get_json())
                self.assertIn(
                    "must be a boolean",
                    response.get_json()["message"],
                )
            finally:
                workspace.stop()

    def test_wildcard_bind_lists_loopback_and_lan_access_urls(self):
        class RouteProbe:
            def connect(self, _target):
                pass

            def getsockname(self):
                return ("192.168.1.42", 49152)

            def close(self):
                pass

        local_addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.42", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.10.2", 0)),
        ]
        with mock.patch(
            "train_sign_detector.workspace.socket.getaddrinfo",
            return_value=local_addresses,
        ), mock.patch(
            "train_sign_detector.workspace.socket.gethostname",
            return_value="robot",
        ), mock.patch(
            "train_sign_detector.workspace.socket.socket",
            return_value=RouteProbe(),
        ):
            urls = _workspace_access_urls("0.0.0.0", 5052)

        self.assertEqual(
            urls,
            [
                "http://127.0.0.1:5052",
                "http://192.168.1.42:5052",
            ],
        )

    def test_explicit_bind_host_is_formatted_as_a_browser_url(self):
        self.assertEqual(
            _workspace_access_urls("192.168.1.42", 5052),
            ["http://192.168.1.42:5052"],
        )
        self.assertEqual(
            _workspace_access_urls("::1", 5052),
            ["http://[::1]:5052"],
        )

    def test_startup_prints_access_urls_and_bind_port(self):
        class FakeHttpServer:
            def serve_forever(self):
                pass

            def shutdown(self):
                pass

            def server_close(self):
                pass

        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            output = io.StringIO()
            fake_server = FakeHttpServer()
            with mock.patch(
                "train_sign_detector.workspace.make_server",
                return_value=fake_server,
            ), mock.patch.object(
                workspace, "start"
            ), mock.patch.object(
                workspace, "stop"
            ), mock.patch(
                "train_sign_detector.workspace._workspace_access_urls",
                return_value=[
                    "http://127.0.0.1:5052",
                    "http://192.168.1.42:5052",
                ],
            ), redirect_stdout(output):
                workspace.serve_forever()

            self.assertIn("http://127.0.0.1:5052", output.getvalue())
            self.assertIn("http://192.168.1.42:5052", output.getvalue())
            self.assertIn("127.0.0.1:5052", output.getvalue())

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
        with self.assertRaisesRegex(ValueError, "too small"):
            normalize_bbox({"x1": 10, "y1": 12, "x2": 25, "y2": 35}, shape)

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
                # Notifications are fixed overlays and must not affect layout,
                # crop-selection dimensions, or pointer interaction.
                banner_index = page.index('id="banner"')
                self.assertGreater(banner_index, page.index("</main>"))
                self.assertIn('class="toast-host"', page)
                self.assertIn(".toast-host{position:fixed;", page)
                self.assertIn("pointer-events:none}", page)
                self.assertIn(".toast.show{", page)
                self.assertIn('role="status"', page)
                # The visibility control must stay outside the Test Mode-only
                # diagnostics container so it can be enabled before Test Mode.
                self.assertLess(
                    page.index('id="test_hide_reject_error"'),
                    page.index('id="test_diagnostics"'),
                    "Rejected-candidate filter must be visible outside hidden diagnostics.",
                )
                self.assertIn(
                    "Apply renumbers existing images from this number",
                    page,
                )
                self.assertIn("Saved model unavailable", page)
                self.assertIn("Model unavailable", page)
                self.assertIn("You can use Test Mode without training again.", page)
                self.assertIn("Renumber all ", page)
                for marker in (
                    'id="start_index"',
                    'id="apply_start_index"',
                    'id="download_dataset_zip"',
                    'id="delete_all_samples"',
                    'id="selection_canvas"',
                    'id="label_grid"',
                    'id="cancel_crop"',
                    'id="train_model"',
                    'id="test_mode"',
                    'id="test_diagnostics"',
                    'id="test_hide_reject_error"',
                    'id="test_candidate_list"',
                    'id="gallery_home"',
                    'id="gallery_content"',
                    'id="select_all_filtered"',
                    'id="clear_file_selection"',
                    'id="review_bulk_delete"',
                    'id="delete_review_modal"',
                    'id="delete_review_list"',
                    'id="confirm_bulk_delete"',
                    'id="frame_shell"',
                    'id="save_sample"',
                    'data-view="folders"',
                    'data-view="large"',
                    'data-view="details"',
                    'data-view="list"',
                ):
                    self.assertIn(marker, page)

                scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
                self.assertEqual(len(scripts), 1)
                self.assertNotIn("framePinReady", scripts[0])
                self.assertIn('function releaseFramePin(sequence)', scripts[0])
                self.assertIn('method:"DELETE"', scripts[0])
                self.assertIn('$("cancel_crop").onclick=', scripts[0])
                self.assertIn("resumeLiveStream();", scripts[0])
                self.assertIn('const valid=w>=20&&h>=20&&Number.isInteger(selectionSequence)', scripts[0])
                self.assertIn('post("/api/train",{})', scripts[0])
                self.assertIn('post("/api/test/start",{})', scripts[0])
                self.assertIn('post("/api/test/stop",{})', scripts[0])
                self.assertIn('$("gallery_home").onclick=goDatasetHome;', scripts[0])
                self.assertIn('"/api/samples/bulk-delete"', scripts[0])
                self.assertIn('"/api/collector/settings"', scripts[0])
                self.assertIn('"/api/samples/delete-all"', scripts[0])
                self.assertIn('"/api/dataset/export.zip"', scripts[0])
                self.assertIn("deleteAllDatasetSamples", scripts[0])
                self.assertIn('event.shiftKey', scripts[0])
                self.assertIn('event.ctrlKey||event.metaKey', scripts[0])
                self.assertIn('selectAllFilteredSamples()', scripts[0])
                self.assertIn('renderDeleteReview()', scripts[0])
                self.assertIn('"/api/test/frame.jpg"', scripts[0])
                self.assertIn('"/api/test/save-negative"', scripts[0])
                self.assertIn("renderTestCandidateDiagnostics(test)", scripts[0])
                self.assertIn('post("/api/test/debug-options"', scripts[0])
                self.assertIn("visibleCandidates=hideRejected?", scripts[0])
                self.assertIn("data-save-negative", scripts[0])
                self.assertIn("test-candidate-thumb", scripts[0])
                self.assertIn("/api/test/candidate/", scripts[0])
                self.assertIn('if(test.last_error)', scripts[0])
                camera_actions = re.search(r'<div class="camera-actions">(.*?)</div>', page, re.DOTALL)
                self.assertIsNotNone(camera_actions)
                action_markup = camera_actions.group(1)
                action_ids = ('train_model', 'test_mode', 'clear_selection', 'refresh_gallery')
                action_positions = [action_markup.index(f'id="{item}"') for item in action_ids]
                self.assertEqual(action_positions, sorted(action_positions))
                self.assertIn('height:clamp(220px,43vh,440px)', page)
                self.assertIn('height:calc(100svh - 98px)', page)
                self.assertIn('flex:1 1 auto', page)
                self.assertIn('min-height:0', page)
                self.assertIn('shell.clientHeight-12', scripts[0])
                self.assertNotIn('class="model-toolbar"', page)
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

    def test_collector_settings_api_renumbers_existing_images_and_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8),
                1,
                {"note": "existing sample"},
            )
            old_path = workspace.store.resolve(1, sample["filename"])
            client = workspace.create_app().test_client()

            response = client.put(
                "/api/collector/settings",
                json={"start_index": 1000},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            payload = response.get_json()
            self.assertEqual(payload["settings"]["start_index"], 1000)
            self.assertEqual(payload["settings"]["renumbered_count"], 1)
            self.assertEqual(payload["settings"]["next_index"], 1001)
            new_path = workspace.store.resolve(1, "001000_STOP.png")
            self.assertTrue(new_path.is_file())
            self.assertFalse(old_path.exists())
            self.assertEqual(
                workspace.store.load_metadata(new_path)["filename"],
                "001000_STOP.png",
            )
            self.assertEqual(SignDatasetStore(temporary).start_index, 1000)

            invalid = client.put(
                "/api/collector/settings",
                json={"start_index": -1},
                base_url="http://localhost",
            )
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(workspace.store.start_index, 1000)
            workspace.stop()

    def test_delete_all_api_requires_confirmation_and_removes_all_samples(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            first = workspace.store.save(np.full((24, 28, 3), 90, dtype=np.uint8), 1, {})
            second = workspace.store.save(np.full((24, 28, 3), 150, dtype=np.uint8), 2, {})
            client = workspace.create_app().test_client()

            denied = client.post("/api/samples/delete-all", json={}, base_url="http://localhost")
            self.assertEqual(denied.status_code, 400)
            self.assertEqual(workspace.store.count(), 2)

            response = client.post(
                "/api/samples/delete-all",
                json={"confirm": True},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            self.assertEqual(response.get_json()["deleted_count"], 2)
            self.assertEqual(workspace.store.count(), 0)
            self.assertFalse(workspace.store.resolve(1, first["filename"]).exists())
            self.assertFalse(workspace.store.resolve(2, second["filename"]).exists())
            workspace.stop()

    def test_delete_all_api_refuses_to_mutate_during_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(np.full((24, 28, 3), 90, dtype=np.uint8), 1, {})
            workspace._training_thread = mock.Mock()
            workspace._training_thread.is_alive.return_value = True
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/delete-all",
                json={"confirm": True},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 409)
            self.assertTrue(workspace.store.resolve(1, sample["filename"]).is_file())
            workspace._training_thread = None
            workspace.stop()

    def test_dataset_export_api_returns_zip_with_class_folders(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 3, {"note": "zip test"}
            )
            client = workspace.create_app().test_client()

            response = client.get("/api/dataset/export.zip", base_url="http://localhost")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "application/zip")
            self.assertIn("traffic-sign-dataset.zip", response.headers["Content-Disposition"])
            self.assertEqual(response.headers["X-Dataset-Sample-Count"], "1")
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                names = set(archive.namelist())
                self.assertTrue({f"{class_id}/" for class_id in range(6)}.issubset(names))
                self.assertIn(f"3/{sample['filename']}", names)
                self.assertIn(f"3/{Path(sample['filename']).with_suffix('.json').name}", names)
            response.close()
            workspace.stop()

    def test_bulk_delete_api_removes_selected_samples_and_returns_deleted_items(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            first = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 1, {"note": "first"}
            )
            second = workspace.store.save(
                np.full((24, 28, 3), 150, dtype=np.uint8), 2, {"note": "second"}
            )
            keep = workspace.store.save(
                np.full((24, 28, 3), 210, dtype=np.uint8), 3, {"note": "keep"}
            )
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/bulk-delete",
                json={"samples": [
                    {"class_id": first["class_id"], "filename": first["filename"]},
                    {"class_id": second["class_id"], "filename": second["filename"]},
                ]},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            payload = response.get_json()
            self.assertEqual(payload["deleted_count"], 2)
            self.assertEqual(
                {item["filename"] for item in payload["deleted"]},
                {first["filename"], second["filename"]},
            )
            self.assertEqual(workspace.store.count(), 1)
            self.assertTrue(
                workspace.store.resolve(keep["class_id"], keep["filename"]).is_file()
            )
            workspace.stop()

    def test_bulk_delete_api_does_not_delete_anything_when_a_file_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 1, {}
            )
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/bulk-delete",
                json={"samples": [
                    {"class_id": sample["class_id"], "filename": sample["filename"]},
                    {"class_id": 1, "filename": "999999_STOP.png"},
                ]},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 409)
            self.assertTrue(
                workspace.store.resolve(sample["class_id"], sample["filename"]).is_file()
            )
            self.assertEqual(workspace.store.count(), 1)
            workspace.stop()

    def test_bulk_delete_api_refuses_to_mutate_samples_during_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 1, {}
            )
            workspace._training_thread = mock.Mock()
            workspace._training_thread.is_alive.return_value = True
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/bulk-delete",
                json={"samples": [
                    {"class_id": sample["class_id"], "filename": sample["filename"]}
                ]},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 409)
            self.assertTrue(
                workspace.store.resolve(sample["class_id"], sample["filename"]).is_file()
            )
            workspace._training_thread = None
            workspace.stop()

    def test_bulk_move_api_relabels_selected_samples_and_keeps_unselected_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            first = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 1, {"note": "move first"}
            )
            second = workspace.store.save(
                np.full((24, 28, 3), 150, dtype=np.uint8), 2, {"note": "move second"}
            )
            keep = workspace.store.save(
                np.full((24, 28, 3), 210, dtype=np.uint8), 4, {"note": "keep"}
            )
            original_bytes = workspace.store.resolve(1, first["filename"]).read_bytes()
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/bulk-move",
                json={"samples": [
                    {"class_id": first["class_id"], "filename": first["filename"]},
                    {"class_id": second["class_id"], "filename": second["filename"]},
                ], "target_class_id": 3},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            payload = response.get_json()
            self.assertEqual(payload["moved_count"], 2)
            self.assertEqual(payload["unchanged_count"], 0)
            self.assertEqual(payload["target_class_id"], 3)
            self.assertTrue(
                any(item["filename"].endswith("_TURN_LEFT.png") for item in payload["moved"])
            )
            moved = next(item for item in payload["moved"] if item["source_filename"] == first["filename"])
            destination = workspace.store.resolve(3, moved["filename"])
            self.assertEqual(destination.read_bytes(), original_bytes)
            metadata = workspace.store.load_metadata(destination)
            self.assertEqual(metadata["label_id"], 3)
            self.assertEqual(metadata["label"], "TURN LEFT")
            self.assertEqual(metadata["note"], "move first")
            self.assertTrue(
                workspace.store.resolve(4, keep["filename"]).is_file()
            )
            self.assertEqual(workspace.store.count(), 3)
            workspace.stop()

    def test_bulk_move_api_does_not_move_anything_when_a_file_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 1, {}
            )
            original = workspace.store.resolve(1, sample["filename"])
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/bulk-move",
                json={"samples": [
                    {"class_id": 1, "filename": sample["filename"]},
                    {"class_id": 1, "filename": "999999_STOP.png"},
                ], "target_class_id": 2},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 409)
            self.assertTrue(original.is_file())
            self.assertEqual(workspace.store.count(), 1)
            workspace.stop()

    def test_bulk_move_api_refuses_to_mutate_samples_during_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            sample = workspace.store.save(
                np.full((24, 28, 3), 90, dtype=np.uint8), 1, {}
            )
            original = workspace.store.resolve(1, sample["filename"])
            workspace._training_thread = mock.Mock()
            workspace._training_thread.is_alive.return_value = True
            client = workspace.create_app().test_client()

            response = client.post(
                "/api/samples/bulk-move",
                json={"samples": [
                    {"class_id": 1, "filename": sample["filename"]}
                ], "target_class_id": 5},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 409)
            self.assertTrue(original.is_file())
            workspace._training_thread = None
            workspace.stop()

    def test_workspace_page_exposes_reviewed_bulk_move_controls(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            page = workspace.create_app().test_client().get(
                "/", base_url="http://localhost"
            ).get_data(as_text=True)
            self.assertIn('id="review_bulk_move"', page)
            self.assertIn('id="move_review_modal"', page)
            self.assertIn('id="move_target_class"', page)
            self.assertIn('id="confirm_bulk_move"', page)
            scripts = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
            self.assertEqual(len(scripts), 1)
            self.assertIn('post("/api/samples/bulk-move"', scripts[0])
            self.assertIn("renderMoveReview()", scripts[0])
            self.assertIn("confirmBulkMove()", scripts[0])
            workspace.stop()

    def test_training_api_runs_in_background_and_publishes_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(Path(temporary) / "collected_dataset")
            for class_id in (1, 2):
                for index in range(3):
                    image = np.full(
                        (24, 24, 3),
                        (30 + index * 30, 70 + class_id * 20, 120 + index * 15),
                        dtype=np.uint8,
                    )
                    workspace.store.save(image, class_id, {})

            report_path = Path(temporary) / "svm_model.xml.report.json"
            report_path.write_text(
                json.dumps({"accuracy": 0.875, "samples": 2}),
                encoding="utf-8",
            )
            client = workspace.create_app().test_client()
            with mock.patch(
                "train_sign_detector.classification.train_and_evaluate",
                return_value=object(),
            ), mock.patch(
                "train_sign_detector.classification.MODEL_REPORT_FILE",
                report_path,
            ), mock.patch(
                "traffic_sign_detector.svm_detector.TrafficSignDetector",
                return_value=FakeDetector(),
            ):
                response = client.post("/api/train", json={}, base_url="http://localhost")
                self.assertEqual(response.status_code, 202, response.get_json())
                workspace._training_thread.join(timeout=3.0)
                self.assertFalse(workspace._training_thread.is_alive())

            training = client.get(
                "/api/train/status", base_url="http://localhost"
            ).get_json()["training"]
            self.assertEqual(training["status"], "completed")
            self.assertAlmostEqual(training["accuracy"], 0.875)
            self.assertEqual(training["report"]["samples"], 2)
            workspace.stop()

    def test_test_status_api_exposes_saved_model_without_session_training(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            try:
                client = workspace.create_app().test_client()

                test_payload = client.get(
                    "/api/test/status", base_url="http://localhost"
                ).get_json()["test"]
                training_payload = client.get(
                    "/api/train/status", base_url="http://localhost"
                ).get_json()["training"]

                self.assertTrue(test_payload["available"], test_payload)
                self.assertTrue(test_payload["model_exists"])
                self.assertEqual(test_payload["model_type"], "rtrees")
                self.assertTrue(training_payload["model_available"])
                self.assertEqual(training_payload["model_type"], "rtrees")
                self.assertEqual(training_payload["status"], "idle")
            finally:
                workspace.stop()

    def test_live_test_mode_returns_annotated_frames_and_detection_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            workspace.temporal_tracking_enabled = True
            workspace._test_detector = FakeDetector()
            workspace._test_detector_checked = True
            workspace._publish(np.zeros((60, 80, 3), dtype=np.uint8))
            client = workspace.create_app().test_client()

            invalid_options = client.post(
                "/api/test/debug-options",
                json={"hide_reject_error": "true"},
                base_url="http://localhost",
            )
            self.assertEqual(invalid_options.status_code, 400)
            self.assertIn("boolean", invalid_options.get_json()["message"])

            options = client.post(
                "/api/test/debug-options",
                json={"hide_reject_error": True},
                base_url="http://localhost",
            )
            self.assertEqual(options.status_code, 200, options.get_json())
            self.assertTrue(options.get_json()["hide_reject_error"])

            started = client.post(
                "/api/test/start", json={}, base_url="http://localhost"
            )
            self.assertEqual(started.status_code, 200, started.get_json())

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                with workspace._test_lock:
                    ready = workspace._test_jpeg is not None
                if ready:
                    break
                time.sleep(0.02)

            response = client.get(
                "/api/test/frame.jpg", base_url="http://localhost"
            )
            self.assertEqual(response.status_code, 200, response.data[:200])
            self.assertEqual(response.mimetype, "image/jpeg")
            self.assertEqual(response.headers["X-Detection-Count"], "1")
            self.assertEqual(response.headers["X-Frame-Sequence"], "1")
            test_sequence = int(response.headers["X-Frame-Sequence"])
            self.assertIn(test_sequence, workspace._pinned_frames)

            # The Test Mode preview is annotated/downscaled, but crop selection
            # must still resolve to its exact full-resolution source frame.
            original_source = workspace._frame_by_sequence(test_sequence)[1]
            for value in range(10, 20):
                workspace._publish(
                    np.full((60, 80, 3), value, dtype=np.uint8)
                )
            retained_sequence, retained_source = workspace._frame_by_sequence(
                test_sequence
            )
            self.assertEqual(retained_sequence, test_sequence)
            np.testing.assert_array_equal(retained_source, original_source)
            self.assertEqual(response.headers["X-Frame-Width"], "80")
            self.assertEqual(response.headers["X-Frame-Height"], "60")
            annotated = cv2.imdecode(
                np.frombuffer(response.data, dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            self.assertEqual(annotated.shape, (60, 80, 3))
            response.close()

            status = client.get(
                "/api/test/status", base_url="http://localhost"
            ).get_json()["test"]
            self.assertTrue(status["enabled"])
            self.assertTrue(status["hide_reject_error"])
            self.assertTrue(status["temporal_tracking_enabled"])
            self.assertEqual(status["temporal_tracking_status"], "enabled")
            self.assertIsNotNone(status["inference_ms"])
            self.assertGreaterEqual(status["inference_ms"], 0.0)
            self.assertIsNotNone(status["mean_inference_ms"])
            self.assertTrue(workspace._test_detector.hide_rejected_debug)
            self.assertEqual(status["model_type"], "svm")
            self.assertEqual(status["detections"][0]["label"], "STOP")
            self.assertEqual(status["candidate_count"], 0)
            self.assertEqual(status["candidate_diagnostics"], [])

            stopped = client.post(
                "/api/test/stop", json={}, base_url="http://localhost"
            )
            self.assertEqual(stopped.status_code, 200)
            self.assertFalse(stopped.get_json()["test"]["enabled"])
            workspace.stop()

    def test_training_refuses_to_overlap_a_still_finishing_test_thread(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            workspace._test_thread = mock.Mock()
            workspace._test_thread.is_alive.return_value = True
            workspace._test_enabled = False
            with mock.patch.object(workspace, "stop_test"):
                started, message = workspace.start_training()
            self.assertFalse(started)
            self.assertIn("still finishing", message)
            workspace._test_thread = None
            workspace.stop()

    def test_test_mode_does_not_start_a_second_worker_while_stopping(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            workspace._test_detector = FakeDetector()
            workspace._test_detector_checked = True
            workspace._test_thread = mock.Mock()
            workspace._test_thread.is_alive.return_value = True
            workspace._test_enabled = False

            started, message = workspace.start_test()
            self.assertFalse(started)
            self.assertIn("previous test frame", message)
            workspace._test_thread = None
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
            with workspace._condition:
                workspace._preview_jpeg = workspace._encode_stream_jpeg(original)
                workspace._preview_sequence = 1
                workspace._preview_source_frame = original
                workspace._preview_width = int(original.shape[1])
                workspace._preview_height = int(original.shape[0])
            client = workspace.create_app().test_client()

            frame_response = client.get(
                "/api/frame.jpg", base_url="http://localhost"
            )
            self.assertEqual(frame_response.status_code, 200)
            self.assertEqual(frame_response.headers["X-Preview-FPS"], "8.00")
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
                # Saved crops must come from the pinned full-resolution source,
                # not the lossy downscaled JPEG used by the browser preview.
                (1, {"x1": 8, "y1": 8, "x2": 34, "y2": 34}, original[8:34, 8:34]),
                (2, {"x1": 42, "y1": 8, "x2": 68, "y2": 34}, original[8:34, 42:68]),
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


    def test_live_test_candidate_can_be_saved_once_as_a_hard_negative(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            image = np.full((18, 22, 3), (15, 25, 235), dtype=np.uint8)
            ok, encoded = cv2.imencode(".jpg", image)
            self.assertTrue(ok)
            diagnostic = {
                "index": 3,
                "coordinate": [(4, 5), (26, 23)],
                "predicted_label": 1,
                "predicted_text": "STOP",
                "accepted": True,
                "rejection_reason": "within_class_envelope",
                "nearest_label": 1,
                "distance": 0.2,
                "threshold": 0.5,
                "distance_ratio": 0.4,
                "area": 150.0,
                "aspect_ratio": 1.0,
                "solidity": 0.9,
                "fill_ratio": 0.8,
            }
            workspace._test_enabled = True
            workspace._test_sequence = 44
            workspace._test_candidate_frames[44] = [{
                "diagnostic": diagnostic,
                "crop": image.copy(),
                "saved": False,
            }]
            client = workspace.create_app().test_client()

            preview = client.get(
                "/api/test/candidate/44/3.jpg",
                base_url="http://localhost",
            )
            self.assertEqual(preview.status_code, 200)
            self.assertEqual(preview.mimetype, "image/jpeg")
            preview_image = cv2.imdecode(
                np.frombuffer(preview.data, dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            self.assertIsNotNone(preview_image)
            self.assertEqual(preview_image.shape[:2], (18, 22))

            response = client.post(
                "/api/test/save-negative",
                json={"frame_sequence": 44, "candidate_index": 3},
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 200, response.get_json())
            saved = response.get_json()["sample"]
            self.assertEqual(saved["class_id"], 0)
            self.assertEqual(workspace.store.count(0), 1)
            metadata = workspace.store.load_metadata(
                workspace.store.resolve(0, saved["filename"])
            )
            self.assertEqual(metadata["technique"], "hard_negative")
            self.assertEqual(metadata["source"], "live_test_candidate")
            self.assertEqual(metadata["predicted_label_id"], 1)

            duplicate = client.post(
                "/api/test/save-negative",
                json={"frame_sequence": 44, "candidate_index": 3},
                base_url="http://localhost",
            )
            self.assertEqual(duplicate.status_code, 409)

            workspace._test_candidate_frames[44].append({
                "diagnostic": {**diagnostic, "index": 4},
                "jpeg": encoded.tobytes(),
                "saved": False,
            })
            workspace._training_thread = mock.Mock()
            workspace._training_thread.is_alive.return_value = True
            blocked = client.post(
                "/api/test/save-negative",
                json={"frame_sequence": 44, "candidate_index": 4},
                base_url="http://localhost",
            )
            self.assertEqual(blocked.status_code, 409)
            self.assertEqual(workspace.store.count(0), 1)
            workspace.stop()

    def test_normal_sample_save_is_blocked_while_training_is_running(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = self.create_workspace(temporary)
            workspace._publish(np.full((60, 80, 3), 90, dtype=np.uint8))
            workspace._training_thread = mock.Mock()
            workspace._training_thread.is_alive.return_value = True
            client = workspace.create_app().test_client()
            response = client.post(
                "/api/samples",
                json={
                    "class_id": 1,
                    "frame_sequence": 1,
                    "bbox": {"x1": 8, "y1": 8, "x2": 34, "y2": 34},
                    "technique": "natural",
                    "lighting": "unknown",
                    "view_angle": "front",
                    "padding_percent": 0,
                    "note": "must not mutate a training snapshot",
                },
                base_url="http://localhost",
            )
            self.assertEqual(response.status_code, 409, response.get_json())
            self.assertEqual(workspace.store.count(), 0)
            workspace.stop()


class SignCandidateNmsTests(unittest.TestCase):
    def test_sign_roi_keeps_large_near_camera_objects_inside_frame(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        frame = np.zeros((240, 320, 3), dtype=np.uint8)

        top, bottom = detector.get_roi(frame)

        self.assertEqual(top, 4)
        self.assertEqual(bottom, 235)
        # A close sign spanning almost the complete frame height remains
        # inside the ROI instead of being clipped to the old 10%-80% window.
        self.assertLessEqual(top, 5)
        self.assertGreaterEqual(bottom, 234)

    def test_detector_exposes_crop_colour_and_shape_diagnostics(self):
        class LabelOneModel:
            def predict(self, _features):
                return None, np.asarray([[1.0]], dtype=np.float32)

        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        detector.model = LabelOneModel()
        detector.model_type = "svm"
        detector.feature_version = "hs-hist-hog-clahe-v2"
        detector.rejection_enabled = False
        detector.rejection_calibration = None
        detector.clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        detector.temporal_tracking_enabled = True
        detector._temporal_tracker = None
        detector.count = 0

        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        stop_points = np.asarray(
            [[40, 30], [55, 30], [65, 40], [65, 55],
             [55, 65], [40, 65], [30, 55], [30, 40]],
            dtype=np.int32,
        )
        cv2.fillPoly(frame, [stop_points], (0, 0, 230))
        pending = detector.process_frame(frame)
        self.assertEqual(pending["pending_count"], 1)
        self.assertEqual(pending["detections"], [])
        result = detector.process_frame(frame, debug_frame=frame.copy())

        self.assertGreaterEqual(result["candidate_count"], 1)
        self.assertEqual(len(result["detections"]), 1)
        self.assertEqual(result["detections"][0]["sign_type"], 1)
        diagnostic = next(
            item for item in result["candidate_diagnostics"]
            if item["temporal_confirmed"]
        )
        self.assertEqual(diagnostic["dominant_color"], "red")
        self.assertGreater(diagnostic["red_fraction"], diagnostic["blue_fraction"])
        self.assertGreater(diagnostic["aspect_ratio"], 0.8)
        self.assertGreater(diagnostic["solidity"], 0.8)
        self.assertIn(diagnostic["rejection_reason"], {
            "calibration_unavailable",
            "within_class_envelope",
        })


    def test_svm_error_box_suppresses_a_fully_contained_sign(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        detector.count = 0
        detector.model_type = "svm"
        detector.rejection_enabled = False
        detector.rejection_calibration = None
        detector.temporal_tracking_enabled = False
        detector._temporal_tracker = None
        detector.hide_rejected_debug = False

        def candidate(bounds, label):
            left, top, right, bottom = bounds
            width, height = right - left, bottom - top
            return {
                "bounds": bounds,
                "coordinate": ((left, top), (right, bottom)),
                "crop": np.full((height, width, 3), 90, dtype=np.uint8),
                "area": float(width * height),
                "aspect_ratio": width / float(height),
                "solidity": 0.9,
                "fill_ratio": 0.8,
                "proposal_source": "edge",
                "proposal_score": 0.7,
                "color_fraction": 0.2,
                "edge_density": 0.1,
                "test_label": label,
            }

        proposals = [
            candidate((10, 10, 130, 120), 0),
            candidate((35, 35, 75, 70), 3),
        ]
        frame = np.zeros((160, 160, 3), dtype=np.uint8)
        with mock.patch.object(
            detector, "get_roi", return_value=(0, 160)
        ), mock.patch.object(
            detector,
            "extract_color_proposal_masks",
            return_value={"red": np.zeros((160, 160), dtype=np.uint8)},
        ), mock.patch.object(
            detector, "find_sign_candidates", return_value=proposals
        ), mock.patch.object(
            detector,
            "_predict_features",
            side_effect=[
                (0, None),
                (3, np.zeros(FEATURE_COUNT, dtype=np.float32)),
            ],
        ):
            result = detector.process_frame(frame, debug_frame=frame.copy())

        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["detections"], [])
        self.assertIsNone(result["primary_detection"])
        self.assertEqual(result["sign_type"], -1)
        self.assertEqual(result["suppressed_count"], 1)
        inner = result["candidate_diagnostics"][1]
        self.assertTrue(inner["open_set_accepted"])
        self.assertFalse(inner["accepted"])
        self.assertTrue(inner["suppressed_by_error_container"])
        self.assertEqual(inner["error_container_index"], 0)
        self.assertEqual(
            inner["rejection_reason"],
            "contained_by_error_candidate",
        )

    def test_error_box_must_contain_the_entire_smaller_sign_box(self):
        contains = TrafficSignDetector._fully_contains_box

        self.assertTrue(
            contains((10, 10, 130, 120), (35, 35, 75, 70))
        )
        self.assertFalse(
            contains((10, 10, 60, 60), (35, 35, 75, 70))
        )
        self.assertFalse(
            contains((10, 10, 60, 60), (10, 10, 60, 60))
        )
        self.assertFalse(
            contains((10, 10, 60, 60), (70, 70, 80, 80))
        )

    def test_primary_svm_answer_is_the_largest_bounding_box(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        detector.model = object()
        detector.model_type = "svm"
        detector.feature_version = "hs-hist-hog-clahe-v2"
        detector.rejection_enabled = False
        detector.rejection_calibration = None
        detector.clahe = cv2.createCLAHE(
            clipLimit=2.0, tileGridSize=(8, 8)
        )
        detector.temporal_tracking_enabled = False
        detector._temporal_tracker = None
        detector.count = 0

        # Candidate 0 has the larger bounding box but a smaller contour area.
        # Candidate 1 has the larger contour area; it must not win primary
        # selection because proposal contour areas vary by proposal source.
        candidates = [
            {
                "bounds": (10, 10, 90, 70),
                "coordinate": ((10, 10), (90, 70)),
                "crop": np.full((60, 80, 3), (0, 0, 180), dtype=np.uint8),
                "area": 500.0,
                "aspect_ratio": 80 / 60,
                "solidity": 0.80,
                "fill_ratio": 0.60,
                "proposal_source": "color:red",
                "proposal_score": 0.80,
                "color_fraction": 0.60,
                "edge_density": 0.10,
            },
            {
                "bounds": (110, 10, 160, 50),
                "coordinate": ((110, 10), (160, 50)),
                "crop": np.full((40, 50, 3), (180, 0, 0), dtype=np.uint8),
                "area": 1300.0,
                "aspect_ratio": 50 / 40,
                "solidity": 0.90,
                "fill_ratio": 0.90,
                "proposal_source": "color:blue",
                "proposal_score": 0.90,
                "color_fraction": 0.70,
                "edge_density": 0.20,
            },
        ]
        with mock.patch.object(
            detector, "find_sign_candidates", return_value=candidates
        ), mock.patch.object(
            detector,
            "_predict_features",
            side_effect=[
                (2, np.zeros(FEATURE_COUNT, dtype=np.float32)),
                (3, np.zeros(FEATURE_COUNT, dtype=np.float32)),
            ],
        ):
            result = detector.process_frame(
                np.zeros((100, 180, 3), dtype=np.uint8)
            )

        self.assertEqual(len(result["detections"]), 2)
        self.assertEqual(
            result["primary_detection"]["coordinate"],
            ((10, 10), (90, 70)),
        )
        self.assertEqual(result["coordinate"], ((10, 10), (90, 70)))
        self.assertEqual(result["sign_type"], 2)
        self.assertEqual(result["text"], "TURN RIGHT")
        self.assertEqual(result["primary_detection"]["bbox_area"], 4800.0)
        self.assertEqual(result["primary_detection"]["proposal_area"], 500.0)

    def test_apriltag_ids_and_debug_boxes_keep_full_frame_roi_alignment(self):
        from cv2 import aruco

        config = SimpleNamespace(
            AT_LEFT_ROI=0.0,
            AT_TOP_ROI=0.0,
            AT_RIGHT_ROI=1.0,
            AT_BOTTOM_ROI=1.0,
            ST_LEFT_ROI=0.25,
            ST_TOP_ROI=0.20,
            ST_RIGHT_ROI=1.0,
            ST_BOTTOM_ROI=1.0,
            STREAM=True,
            DEBUG=False,
        )
        dictionary = aruco.getPredefinedDictionary(aruco.DICT_APRILTAG_36h11)
        big_marker = aruco.generateImageMarker(dictionary, 23, 100)
        small_marker = aruco.generateImageMarker(dictionary, 7, 55)

        frame = np.full((300, 400, 3), 255, dtype=np.uint8)
        frame[100:200, 210:310] = cv2.cvtColor(
            big_marker, cv2.COLOR_GRAY2BGR
        )
        frame[125:180, 125:180] = cv2.cvtColor(
            small_marker, cv2.COLOR_GRAY2BGR
        )
        debug_frame = frame.copy()

        tag_frame = crop_image(
            frame,
            config.ST_TOP_ROI,
            config.ST_BOTTOM_ROI,
            config.ST_LEFT_ROI,
            config.ST_RIGHT_ROI,
        )
        tag_debug_frame, debug_bounds = crop_debug_frame_roi(
            debug_frame,
            frame,
            config,
        )
        detected_tags, rendered_roi, largest_tag, _local_coordinate = (
            ApriltagDetector(config).detect(tag_frame, tag_debug_frame)
        )
        self.assertEqual(rendered_roi.shape[:2], tag_frame.shape[:2])
        merge_debug_frame_roi(debug_frame, rendered_roi, debug_bounds)

        source_left = int(config.ST_LEFT_ROI * frame.shape[1])
        source_top = int(config.ST_TOP_ROI * frame.shape[0])
        translate_apriltag_detections(
            detected_tags,
            offset_x=source_left,
            offset_y=source_top,
        )

        self.assertEqual({tag["id"] for tag in detected_tags}, {7, 23})
        self.assertEqual(largest_tag["id"], 23)
        self.assertEqual(largest_tag["coordinate_space"], "full_frame_pixels")
        x1, y1 = largest_tag["coordinate"][0]
        x2, y2 = largest_tag["coordinate"][1]
        self.assertGreaterEqual(x1, 205)
        self.assertGreaterEqual(y1, 95)
        self.assertLessEqual(x2, 315)
        self.assertLessEqual(y2, 205)
        self.assertGreater(largest_tag["bbox_area"], 5_000)

        # The worker draws into a cropped debug canvas; merging it must keep
        # the ID label and green marker outline over the actual full-frame tag.
        self.assertFalse(np.array_equal(
            debug_frame[100:200, 210:310],
            frame[100:200, 210:310],
        ))
        self.assertTrue(any(
            tag["coordinate"][0][0] >= 120
            for tag in detected_tags if tag["id"] == 7
        ))

    def test_async_apriltag_request_uses_roi_sized_debug_canvas(self):
        config = SimpleNamespace(
            WITH_APRILTAG=True,
            WITH_SIGN=False,
            ST_LEFT_ROI=0.25,
            ST_TOP_ROI=0.20,
            ST_RIGHT_ROI=0.90,
            ST_BOTTOM_ROI=0.95,
            TRAFFIC_LIGHTS_ENABLED=False,
            DETECT_OBJECT=False,
        )
        robot = PhysicalModeRuntimeMixin.__new__(PhysicalModeRuntimeMixin)
        robot.runtime_config = config
        robot.stop_hold = SimpleNamespace(active=False)
        robot.crosswalk_time_start = 0
        robot._crosswalk_hardcode_sent = False

        pipeline = SimpleNamespace(
            async_enabled=True,
            apriltag_client=object(),
            traffic_light_client=None,
            object_client=None,
            begin_async_frame=mock.Mock(return_value="submitted"),
        )
        raw_frame = np.full((300, 400, 3), 255, dtype=np.uint8)
        debug_frame = raw_frame.copy()
        receipt = object()

        result = robot._begin_async_perception_frame(
            pipeline,
            receipt,
            raw_frame,
            debug_frame,
        )

        self.assertEqual(result, "submitted")
        submitted_receipt, requests = pipeline.begin_async_frame.call_args.args
        self.assertIs(submitted_receipt, receipt)
        tag_source, tag_debug = requests["apriltag"]
        expected_width = int(0.90 * 400) - int(0.25 * 400)
        expected_height = int(0.95 * 300) - int(0.20 * 300)
        self.assertEqual(tag_source.shape[:2], (expected_height, expected_width))
        self.assertEqual(tag_debug.shape[:2], (expected_height, expected_width))
        np.testing.assert_array_equal(tag_debug, tag_source)

    def test_temporal_tracking_can_be_disabled_for_immediate_per_frame_detections(self):
        class LabelOneModel:
            def predict(self, _features):
                return None, np.asarray([[1.0]], dtype=np.float32)

        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        detector.model = LabelOneModel()
        detector.model_type = "svm"
        detector.feature_version = "hs-spatial-hist-hog-letterbox-v3"
        detector.rejection_enabled = False
        detector.rejection_calibration = None
        detector.clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        detector.count = 0
        detector.temporal_tracking_enabled = True
        tracker = mock.Mock()
        detector._temporal_tracker = tracker

        stop_crop = np.full((48, 48, 3), 245, dtype=np.uint8)
        stop_points = np.asarray(
            [[24, 5], [36, 5], [43, 12], [43, 36],
             [36, 43], [12, 43], [5, 36], [5, 12]],
            dtype=np.int32,
        )
        cv2.fillPoly(stop_crop, [stop_points], (0, 0, 220))
        candidate = {
            "bounds": (20, 20, 68, 68),
            "coordinate": [(20, 20), (68, 68)],
            "crop": stop_crop,
            "area": 1500.0,
            "aspect_ratio": 1.0,
            "solidity": 0.95,
            "fill_ratio": 0.80,
            "proposal_source": "test",
            "proposal_score": 0.9,
            "color_fraction": 0.7,
            "edge_density": 0.2,
        }

        detector.set_temporal_tracking_enabled(False)
        tracker.reset.assert_called_once()
        self.assertIsNone(detector._temporal_tracker)
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        with mock.patch.object(
            detector, "find_sign_candidates", return_value=[candidate]
        ), mock.patch.object(
            detector,
            "_predict_features",
            return_value=(1, np.zeros(FEATURE_COUNT, dtype=np.float32)),
        ):
            result = detector.process_frame(frame)

        self.assertFalse(result["temporal_tracking_enabled"])
        self.assertEqual(result["pending_count"], 0)
        self.assertEqual(result["active_track_count"], 0)
        self.assertEqual(len(result["detections"]), 1)
        self.assertEqual(result["detections"][0]["text"], "STOP")
        diagnostic = result["candidate_diagnostics"][0]
        self.assertEqual(diagnostic["temporal_status"], "disabled")
        self.assertFalse(diagnostic["temporal_confirmed"])
        tracker.update.assert_not_called()

    def test_svm_detector_temporal_tracking_is_opt_in_and_releases_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            detector = TrafficSignDetector(
                model_path=Path(temporary) / "missing-model.xml"
            )
            self.assertFalse(detector.temporal_tracking_enabled)
            self.assertIsNone(detector._temporal_tracker)

            detector.set_temporal_tracking_enabled(True)
            self.assertTrue(detector.temporal_tracking_enabled)
            self.assertIsNotNone(detector._temporal_tracker)

            detector.set_temporal_tracking_enabled(False)
            self.assertFalse(detector.temporal_tracking_enabled)
            self.assertIsNone(detector._temporal_tracker)

    def test_workspace_cli_defaults_tracking_off_and_forwards_stream_limits(self):
        base_args = [
            "--host", "127.0.0.1",
            "--port", "5052",
            "--camera-mode", "webcam",
            "--fps", "30",
            "--stream-fps", "7",
            "--stream-width", "960",
        ]
        for tracking_args, expected in (([], False), (["--enable-temporal-tracking"], True),
                                        (["--disable-temporal-tracking"], False)):
            with self.subTest(tracking_args=tracking_args):
                server = mock.Mock()
                arguments = [*base_args, *tracking_args]
                with mock.patch(
                    "train_sign_detector.workspace.SignDatasetWorkspaceServer.from_options",
                    return_value=server,
                ) as from_options:
                    self.assertEqual(workspace_main(arguments), 0)
                options = from_options.call_args.kwargs
                self.assertEqual(options["temporal_tracking_enabled"], expected)
                self.assertEqual(options["stream_fps"], 7.0)
                self.assertEqual(options["stream_width"], 960)
                server.serve_forever.assert_called_once()
                server.stop.assert_called_once()

    def test_workspace_cli_rejects_invalid_preview_limits(self):
        with mock.patch("train_sign_detector.workspace.SignDatasetWorkspaceServer.from_options") as factory:
            with self.assertRaises(SystemExit):
                workspace_main(["--stream-fps", "0"])
            with self.assertRaises(SystemExit):
                workspace_main(["--stream-width", "200"])
            factory.assert_not_called()

    def test_stop_visual_gate_rejects_brown_objects_and_accepts_red_octagons(self):
        brown_object = np.full((48, 48, 3), 245, dtype=np.uint8)
        cv2.ellipse(
            brown_object,
            (24, 24),
            (10, 14),
            0,
            0,
            360,
            (35, 85, 125),
            -1,
        )
        rejected = TrafficSignDetector._stop_visual_evidence(brown_object)
        self.assertFalse(rejected["accepted"])
        self.assertEqual(rejected["reason"], "insufficient_red_evidence")

        stop_crop = np.full((48, 48, 3), 245, dtype=np.uint8)
        stop_points = np.asarray(
            [[24, 5], [36, 5], [43, 12], [43, 36],
             [36, 43], [12, 43], [5, 36], [5, 12]],
            dtype=np.int32,
        )
        cv2.fillPoly(stop_crop, [stop_points], (0, 0, 220))
        accepted = TrafficSignDetector._stop_visual_evidence(stop_crop)
        self.assertTrue(accepted["accepted"], accepted)
        self.assertGreaterEqual(accepted["vertices"], 6)
        self.assertLessEqual(accepted["vertices"], 10)

    def test_overlapping_contours_are_preserved_for_classification(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        small = np.asarray([[1]], dtype=np.int32)
        large = np.asarray([[2]], dtype=np.int32)
        contours = [small, large]
        areas = {1: 250.0, 2: 400.0}
        bounds = {
            1: (20, 20, 20, 20),
            2: (18, 18, 24, 24),
        }

        def marker(contour):
            return int(contour.reshape(-1)[0])

        with mock.patch(
            "traffic_sign_detector.svm_detector.cv2.findContours",
            side_effect=[(contours, None), ([], None)],
        ), mock.patch(
            "traffic_sign_detector.svm_detector.cv2.contourArea",
            side_effect=lambda contour: areas[marker(contour)],
        ), mock.patch(
            "traffic_sign_detector.svm_detector.cv2.convexHull",
            side_effect=lambda contour: contour,
        ), mock.patch(
            "traffic_sign_detector.svm_detector.cv2.boundingRect",
            side_effect=lambda contour: bounds[marker(contour)],
        ):
            image = np.zeros((80, 80, 3), dtype=np.uint8)
            mask = np.full((80, 80), 255, dtype=np.uint8)
            candidates = detector.find_sign_candidates(
                image,
                image,
                mask,
            )

        self.assertEqual(len(candidates), 2)
        self.assertEqual(
            {candidate["area"] for candidate in candidates},
            {250.0, 400.0},
        )
        self.assertTrue(all(candidate["proposal_source"].startswith("color:") for candidate in candidates))

    def test_edge_proposals_recover_a_nested_boundary_inside_one_colour_blob(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        cv2.rectangle(frame, (10, 10), (90, 90), (0, 0, 220), -1)
        cv2.rectangle(frame, (32, 32), (68, 68), (0, 0, 0), 3)
        merged_colour_mask = np.zeros((100, 100), dtype=np.uint8)
        cv2.rectangle(
            merged_colour_mask, (10, 10), (90, 90), 255, -1
        )

        candidates = detector.find_sign_candidates(
            frame, frame, merged_colour_mask
        )
        edge_candidates = [
            item for item in candidates
            if item["proposal_source"] == "edge"
        ]

        self.assertTrue(edge_candidates)
        self.assertTrue(any(
            abs(
                ((item["bounds"][0] + item["bounds"][2]) / 2.0) - 50
            ) <= 3
            and abs(
                ((item["bounds"][1] + item["bounds"][3]) / 2.0) - 50
            ) <= 3
            for item in edge_candidates
        ))

    def test_rejected_overlapping_background_candidate_cannot_suppress_stop(self):
        detector = TrafficSignDetector.__new__(TrafficSignDetector)
        detector.model = object()
        detector.model_type = "svm"
        detector.feature_version = "hs-hist-hog-clahe-v2"
        detector.rejection_enabled = False
        detector.rejection_calibration = None
        detector.clahe = cv2.createCLAHE(
            clipLimit=2.0, tileGridSize=(8, 8)
        )
        detector.temporal_tracking_enabled = True
        detector._temporal_tracker = None
        detector.count = 0

        def make_candidate_crop(height, width, colour):
            crop = np.full((height, width, 3), colour, dtype=np.uint8)
            if colour[2] > 150 and colour[0] < 50 and height >= 20 and width >= 20:
                cut_x = max(3, int(round(width * 0.30)))
                cut_y = max(3, int(round(height * 0.30)))
                points = np.asarray([
                    [cut_x, 1],
                    [width - cut_x - 1, 1],
                    [width - 1, cut_y],
                    [width - 1, height - cut_y - 1],
                    [width - cut_x - 1, height - 1],
                    [cut_x, height - 1],
                    [1, height - cut_y - 1],
                    [1, cut_y],
                ], dtype=np.int32)
                crop[:] = (0, 0, 0)
                cv2.fillPoly(crop, [points], colour)
            return crop

        def candidate(bounds, label_colour, area):
            x1, y1, x2, y2 = bounds
            return {
                "bounds": bounds,
                "coordinate": [(x1, y1), (x2, y2)],
                "crop": make_candidate_crop(
                    max(1, y2-y1), max(1, x2-x1), label_colour
                ),
                "area": float(area),
                "aspect_ratio": 1.0,
                "solidity": 0.9,
                "fill_ratio": 0.8,
                "proposal_source": "color:test",
                "proposal_score": 0.8,
                "color_fraction": 0.5,
                "edge_density": 0.1,
            }

        # The larger box models a background object. Its closed-set prediction
        # is background (class 0); the smaller, nested box is a real STOP sign.
        proposals = [
            candidate((15, 10, 75, 70), (40, 40, 40), 3600),
            candidate((30, 25, 60, 55), (0, 0, 220), 900),
        ]
        frame = np.zeros((100, 100, 3), dtype=np.uint8)

        with mock.patch.object(
            detector, "find_sign_candidates", return_value=proposals
        ), mock.patch.object(
            detector,
            "_predict_features",
            side_effect=[
                (0, None), (1, None),
                (0, None), (1, None),
            ],
        ):
            detector.process_frame(frame)
            result = detector.process_frame(frame)

        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["rejected_count"], 1)
        self.assertEqual(len(result["detections"]), 1)
        self.assertEqual(result["detections"][0]["sign_type"], 1)
        self.assertEqual(result["detections"][0]["text"], "STOP")
        self.assertTrue(
            result["candidate_diagnostics"][1]["temporal_confirmed"]
        )
        self.assertFalse(
            result["candidate_diagnostics"][0]["duplicate_suppressed"]
        )


class SignDatasetTrainingInputTests(unittest.TestCase):
    def test_end_to_end_training_persists_loadable_open_set_rejector(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "dataset"
            store = SignDatasetStore(root)
            rng = np.random.default_rng(2026)

            for class_id in (0, 1, 4):
                for frame_sequence in range(8):
                    image = np.zeros((40, 40, 3), dtype=np.uint8)
                    if class_id == 1:
                        points = np.asarray(
                            [[10, 0], [30, 0], [39, 10], [39, 30],
                             [30, 39], [10, 39], [0, 30], [0, 10]],
                            dtype=np.int32,
                        )
                        cv2.fillPoly(image, [points], (0, 0, 225))
                        cv2.rectangle(image, (8, 17), (32, 23), (245, 245, 245), -1)
                    elif class_id == 4:
                        image[:] = (24, 24, 24)
                        straight_arrow = np.asarray(
                            [[20, 3], [31, 15], [24, 15], [24, 35],
                             [16, 35], [16, 15], [9, 15]],
                            dtype=np.int32,
                        )
                        cv2.fillPoly(image, [straight_arrow], (245, 245, 245))
                    else:
                        image[:] = (35, 75, 120)
                        cv2.rectangle(image, (3, 5), (18, 30), (15, 25, 235), -1)
                        cv2.circle(image, (29, 12), 7, (235, 40, 20), -1)
                    noise = rng.integers(-12, 13, size=image.shape, dtype=np.int16)
                    image = np.clip(image.astype(np.int16) + noise, 0, 255).astype(np.uint8)
                    store.save(
                        image,
                        class_id,
                        {
                            "source_session_id": "end-to-end-test",
                            "source_frame_sequence": (class_id * 8) + frame_sequence,
                        },
                    )

            model_file = Path(temporary) / "assets" / "svm_model.xml"
            trained = train_and_evaluate(
                retrain=True,
                dataset_path=root,
                model_file=model_file,
                directional_rotation_augmentation=True,
            )
            self.assertIsNotNone(trained)
            self.assertTrue(model_file.is_file())
            self.assertTrue(Path(str(model_file) + ".rejection.npz").is_file())
            metadata = json.loads(
                Path(str(model_file) + ".metadata.json").read_text(encoding="utf-8")
            )
            report = json.loads(
                Path(str(model_file) + ".report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(metadata["feature_version"], FEATURE_VERSION)
            self.assertEqual(metadata["image_size"], [64, 64])
            self.assertEqual(metadata["feature_count"], 2084)
            self.assertIn("64x64 aspect-preserving letterbox", metadata["feature_contract"])
            self.assertEqual(metadata["open_set_rejection"]["algorithm"], "class-prototype-envelope-v2")
            self.assertLessEqual(
                max(metadata["open_set_rejection"]["prototype_counts"].values()),
                24,
            )
            self.assertTrue(metadata["open_set_rejection"]["fingerprint"])
            self.assertTrue(metadata["directional_rotation_augmentation"]["enabled"])
            self.assertEqual(
                set(metadata["open_set_rejection"]["class_counts"]),
                {"0", "1", "2", "3", "4"},
            )
            self.assertEqual(
                report["directional_rotation_augmentation"]["generated_samples"],
                16,
            )
            self.assertEqual(report["validation_groups"], 6)
            self.assertEqual(report["training_groups"], 18)
            self.assertIn("open_set", report)

            detector = TrafficSignDetector(model_path=model_file)
            self.assertIsNotNone(detector.model)
            self.assertTrue(detector.rejection_enabled, detector.rejection_status)
            self.assertEqual(detector.rejection_status, "open-set rejection enabled")


    def test_grouped_stratified_split_keeps_same_source_frame_together(self):
        labels = np.asarray([1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0], dtype=np.int32)
        groups = np.asarray([
            "session-a:1", "session-a:1", "session-a:2",
            "session-a:3", "session-a:4", "session-a:5",
            "session-a:6", "session-a:6", "session-a:7",
            "session-a:8", "session-a:9", "session-a:10",
        ])
        train, holdout = _stratified_split(labels, groups=groups, seed=7)
        self.assertTrue(set(groups[train]).isdisjoint(set(groups[holdout])))
        for class_id in (0, 1):
            self.assertGreaterEqual(int(np.sum(labels[train] == class_id)), 2)
            self.assertGreaterEqual(int(np.sum(labels[holdout] == class_id)), 1)

    def test_open_set_envelope_accepts_known_samples_and_rejects_far_candidates(self):
        rng = np.random.default_rng(42)
        class_zero = rng.normal(0.0, 0.035, size=(12, 24)).astype(np.float32)
        class_one = rng.normal(1.0, 0.035, size=(24, 24)).astype(np.float32)
        features = np.vstack((class_zero, class_one))
        labels = np.asarray([0] * len(class_zero) + [1] * len(class_one), dtype=np.int32)
        calibration = calibrate_class_envelopes(features, labels)

        known = classify_with_envelope(features[15] + 0.002, 1, calibration)
        self.assertTrue(known["accepted"], known)
        self.assertEqual(known["nearest_label"], 1)
        self.assertGreater(known["threshold"], 0.0)

        unknown = classify_with_envelope(np.full((24,), 8.0, dtype=np.float32), 1, calibration)
        self.assertFalse(unknown["accepted"], unknown)
        self.assertEqual(unknown["reason"], "outside_class_envelope")
        self.assertGreater(unknown["distance_ratio"], 1.0)

    def test_open_set_envelope_rejects_svm_knn_class_disagreement(self):
        rng = np.random.default_rng(9)
        class_zero = rng.normal(0.0, 0.02, size=(8, 12)).astype(np.float32)
        class_one = rng.normal(2.0, 0.02, size=(8, 12)).astype(np.float32)
        features = np.vstack((class_zero, class_one))
        labels = np.asarray([0] * 8 + [1] * 8, dtype=np.int32)
        calibration = calibrate_class_envelopes(features, labels)

        decision = classify_with_envelope(features[0], 1, calibration)
        self.assertFalse(decision["accepted"])
        self.assertEqual(decision["reason"], "neighbour_class_disagrees")
        self.assertEqual(decision["nearest_label"], 0)


    def test_open_set_reference_count_is_bounded_for_large_datasets(self):
        rng = np.random.default_rng(20261225)
        features = rng.normal(size=(240, 580)).astype(np.float32)
        labels = np.asarray([0] * 120 + [1] * 120, dtype=np.int32)

        calibration = calibrate_class_envelopes(features, labels)

        self.assertLessEqual(len(calibration["features"]), 48)
        self.assertEqual(
            calibration["prototype_counts"],
            {"0": 24, "1": 24},
        )
        self.assertEqual(calibration["features"].shape[1], 580)

    def test_open_set_calibration_round_trips_without_pickle(self):
        rng = np.random.default_rng(21)
        features = rng.normal(size=(8, 16)).astype(np.float32)
        labels = np.asarray([0] * 4 + [1] * 4, dtype=np.int32)
        calibration = calibrate_class_envelopes(features, labels)
        with tempfile.TemporaryDirectory() as temporary:
            model_file = Path(temporary) / "svm_model.xml"
            _artifact_path, fingerprint = save_calibration(
                model_file, calibration["features"], calibration["labels"]
            )
            settings = {
                key: value
                for key, value in calibration.items()
                if key not in {"features", "labels"}
            }
            settings["fingerprint"] = fingerprint
            loaded = load_calibration(
                model_file,
                {"open_set_rejection": settings},
            )
            self.assertIsNotNone(loaded)
            np.testing.assert_array_equal(loaded["features"], calibration["features"])
            np.testing.assert_array_equal(loaded["labels"], calibration["labels"])
            self.assertEqual(loaded["algorithm"], calibration["algorithm"])

            mismatched = load_calibration(
                model_file,
                {"open_set_rejection": {**settings, "fingerprint": "stale-artifact"}},
            )
            self.assertIsNone(mismatched)

    def test_directional_rotation_variants_map_to_the_correct_classes(self):
        image = np.zeros((24, 28, 3), dtype=np.uint8)
        image[2:9, 12:16] = (20, 140, 230)
        image[10:14, 8:20] = (220, 80, 15)
        original = image.copy()

        straight_variants = _directional_rotation_variants(image, 4)
        self.assertEqual([label for _sample, label in straight_variants], [2, 3])
        np.testing.assert_array_equal(
            straight_variants[0][0],
            cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE),
        )
        np.testing.assert_array_equal(
            straight_variants[1][0],
            cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE),
        )

        left_variants = _directional_rotation_variants(image, 3)
        self.assertEqual([label for _sample, label in left_variants], [2])
        np.testing.assert_array_equal(
            left_variants[0][0],
            cv2.rotate(image, cv2.ROTATE_180),
        )

        right_variants = _directional_rotation_variants(image, 2)
        self.assertEqual([label for _sample, label in right_variants], [3])
        np.testing.assert_array_equal(
            right_variants[0][0],
            cv2.rotate(image, cv2.ROTATE_180),
        )
        np.testing.assert_array_equal(image, original)

    def test_directional_rotation_training_augmentation_adds_target_labels(self):
        rng = np.random.default_rng(2718)
        images = [
            rng.integers(0, 256, size=(24, 28, 3), dtype=np.uint8)
            for _ in range(4)
        ]
        labels = np.asarray([4, 3, 2, 5], dtype=np.int32)

        base_features, base_labels = _augment_training_data(images, labels)
        rotated_features, rotated_labels = _augment_training_data(
            images,
            labels,
            directional_rotation=True,
        )
        calibration_features, calibration_labels = _directional_rotation_features(
            images,
            labels,
        )

        self.assertEqual(base_features.shape, (12, FEATURE_COUNT))
        self.assertEqual(rotated_features.shape, (24, FEATURE_COUNT))
        self.assertEqual(calibration_features.shape, (4, FEATURE_COUNT))
        np.testing.assert_array_equal(
            base_labels,
            np.repeat(labels, 3),
        )
        self.assertEqual(
            {
                class_id: int(np.sum(rotated_labels == class_id))
                for class_id in (2, 3, 4, 5)
            },
            {2: 9, 3: 9, 4: 3, 5: 3},
        )
        np.testing.assert_array_equal(
            calibration_labels,
            np.asarray([2, 3, 2, 3], dtype=np.int32),
        )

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

    def test_shared_feature_extractor_uses_64px_v4_contract(self):
        image = np.zeros((37, 30, 3), dtype=np.uint8)
        features = extract_features(image)

        self.assertEqual(FEATURE_VERSION, "hs-spatial-hist-hog-letterbox-v4")
        self.assertEqual(IMAGE_SIZE, (64, 64))
        self.assertEqual(V4_HOG_FEATURE_COUNT, 1764)
        self.assertEqual(V4_COLOR_FEATURE_COUNT, 320)
        self.assertEqual(FEATURE_COUNT, 2084)
        self.assertEqual(features.shape, (FEATURE_COUNT,))

    def test_v4_features_preserve_spatial_colour_layout(self):
        first = np.zeros((24, 48, 3), dtype=np.uint8)
        first[:, :24] = (0, 0, 230)
        first[:, 24:] = (230, 40, 0)
        second = np.zeros_like(first)
        second[:, :24] = (230, 40, 0)
        second[:, 24:] = (0, 0, 230)

        first_features = extract_features(first, FEATURE_VERSION)
        second_features = extract_features(second, FEATURE_VERSION)

        self.assertEqual(first_features.shape, (FEATURE_COUNT,))
        self.assertFalse(np.allclose(
            first_features[:V4_COLOR_FEATURE_COUNT],
            second_features[:V4_COLOR_FEATURE_COUNT],
        ))

    def test_v3_feature_contract_remains_48px_and_model_compatible(self):
        image = np.zeros((37, 30, 3), dtype=np.uint8)
        features = extract_features(image, V3_FEATURE_VERSION)

        self.assertEqual(V3_FEATURE_VERSION, "hs-spatial-hist-hog-letterbox-v3")
        self.assertEqual(V3_FEATURE_COUNT, 1220)
        self.assertEqual(V3_COLOR_FEATURE_COUNT, 320)
        self.assertEqual(features.shape, (V3_FEATURE_COUNT,))
        self.assertEqual(features.dtype, np.float32)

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
