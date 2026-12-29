"""Browser-based traffic-sign crop collection workspace."""

from __future__ import annotations

import argparse
import collections
import ipaddress
import json
import logging
import shutil
import socket
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template_string, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.serving import make_server

from calibration.asset_store import (
    DEFAULT_CALIBRATION_REFERENCE,
    calibration_path_from_reference,
    validate_calibration_file,
)
from calibration.config import create_camera_config
from utils.web_security import is_same_origin_request
from vision.camera import Camera

from .dataset_store import SignDatasetStore
from .labels import SIGN_LABELS, label_name
from .workspace_template import SIGN_DATASET_WORKSPACE_HTML


logger = logging.getLogger(__name__)
PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_DATASET_DIR = PACKAGE_DIR / "collected_dataset"

TECHNIQUES = {
    "natural": "Natural capture",
    "hard_negative": "Hard negative",
    "far_range": "Far range",
    "motion_blur": "Motion blur",
    "partial_occlusion": "Partial occlusion",
    "oblique_view": "Oblique view",
}
LIGHTING_CONDITIONS = {
    "unknown": "Not specified",
    "daylight": "Daylight",
    "shadow": "Shadow",
    "overcast": "Overcast",
    "low_light": "Low light",
    "artificial": "Artificial light",
    "backlight": "Backlight",
}
VIEW_ANGLES = {
    "unknown": "Not specified",
    "front": "Front",
    "oblique": "Oblique",
    "tilted": "Tilted",
}


def _is_loopback_bind_host(host):
    normalized = str(host).strip()
    if normalized.startswith("[") and normalized.endswith("]"):
        normalized = normalized[1:-1]
    if normalized.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _workspace_access_urls(bind_host, port):
    """Return usable browser URLs for the configured workspace bind address."""
    bind_host = str(bind_host or "127.0.0.1").strip()
    port = int(port)

    def format_host(host):
        return f"[{host}]" if ":" in host and not host.startswith("[") else host

    if bind_host not in {"0.0.0.0", "::", ""}:
        return [f"http://{format_host(bind_host)}:{port}"]

    addresses = {"127.0.0.1"}

    try:
        for info in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM
        ):
            address = info[4][0]
            parsed = ipaddress.ip_address(address)
            if not (parsed.is_loopback or parsed.is_link_local or parsed.is_unspecified):
                addresses.add(address)
    except OSError:
        logger.debug("Could not enumerate local IPv4 addresses", exc_info=True)

    # A UDP connect selects the outbound interface without sending a packet.
    probe = None
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("192.0.2.1", 80))
        address = probe.getsockname()[0]
        parsed = ipaddress.ip_address(address)
        if not (parsed.is_loopback or parsed.is_link_local or parsed.is_unspecified):
            addresses.add(address)
    except OSError:
        logger.debug("Could not determine the active LAN address", exc_info=True)
    finally:
        if probe is not None:
            probe.close()

    return [
        f"http://{address}:{port}"
        for address in sorted(addresses, key=lambda item: (item != "127.0.0.1", item))
    ]


def normalize_bbox(value, frame_shape, minimum_size=20):
    """Validate a source-frame crop large enough to retain useful sign geometry."""
    if not isinstance(value, dict):
        raise ValueError("Draw a rectangle around the sign before saving.")
    values = []
    for key in ("x1", "y1", "x2", "y2"):
        number = value.get(key)
        if isinstance(number, bool) or not isinstance(number, (int, float)):
            raise ValueError("Selection coordinates must be numbers.")
        if not np.isfinite(number):
            raise ValueError("Selection coordinates must be finite.")
        values.append(int(round(number)))

    x1, y1, x2, y2 = values
    height, width = frame_shape[:2]
    if x1 < 0 or y1 < 0 or x2 > width or y2 > height:
        raise ValueError("Selection is outside the current camera frame.")
    if x2 - x1 < minimum_size or y2 - y1 < minimum_size:
        raise ValueError("Selection is too small. Draw a larger rectangle.")
    return x1, y1, x2, y2


class SignDatasetWorkspaceServer:
    """Owns one camera producer and exposes a local crop-labelling web app."""

    def __init__(
        self,
        camera_config,
        dataset_dir=DEFAULT_DATASET_DIR,
        host="127.0.0.1",
        port=5052,
        target_fps=20.0,
        camera_factory=Camera,
        temporal_tracking_enabled=False,
        stream_fps=8.0,
        stream_width=1280,
    ):
        if not isinstance(temporal_tracking_enabled, bool):
            raise ValueError("temporal_tracking_enabled must be a boolean")
        if isinstance(stream_fps, bool) or not np.isfinite(float(stream_fps)):
            raise ValueError("stream_fps must be finite")
        if not 1.0 <= float(stream_fps) <= 30.0:
            raise ValueError("stream_fps must be between 1 and 30")
        if isinstance(stream_width, bool) or not isinstance(stream_width, int):
            raise ValueError("stream_width must be an integer")
        if not 320 <= stream_width <= 3840:
            raise ValueError("stream_width must be between 320 and 3840")
        self.temporal_tracking_enabled = temporal_tracking_enabled
        self.stream_fps = float(stream_fps)
        self.stream_width = int(stream_width)
        self._source_jpeg_quality = 90
        self._preview_jpeg_quality = 78
        self.host = str(host).strip()
        if not _is_loopback_bind_host(self.host):
            logger.warning(
                "Sign Dataset Workspace is listening on %s without built-in authentication/TLS; "
                "any client that can reach this port may access and modify the dataset. "
                "Restrict access with a trusted-network firewall.",
                self.host,
            )

        self.config = camera_config
        camera_mode = str(
            getattr(self.config, "CAMERA_MODE", "opencv")
        ).strip().lower()
        self.camera_calibration_enabled = camera_mode == "picam"
        calibration_reference = getattr(
            self.config,
            "CAMERA_CALIBRATION_FILE",
            DEFAULT_CALIBRATION_REFERENCE,
        )
        setattr(self.config, "CAMERA_CALIBRATION_FILE", calibration_reference)
        setattr(
            self.config,
            "APPLY_CAMERA_CALIBRATION",
            self.camera_calibration_enabled,
        )
        self.camera_calibration_info = None
        if self.camera_calibration_enabled:
            try:
                calibration_path = calibration_path_from_reference(
                    calibration_reference,
                    require_exists=True,
                )
                self.camera_calibration_info = validate_calibration_file(
                    calibration_path
                )
            except (OSError, TypeError, ValueError, KeyError) as exc:
                raise RuntimeError(
                    "Picamera2 Dataset Studio requires a valid .npz camera "
                    "calibration profile under python/assets/camera_calibrations/. "
                    "Create/export a calibration profile first. "
                    f"Details: {exc}"
                ) from exc

            image_size = self.camera_calibration_info.get("image_size")
            profile_size = (
                f"{image_size[0]}x{image_size[1]}"
                if isinstance(image_size, (list, tuple)) and len(image_size) == 2
                else "unspecified"
            )
            logger.info(
                "Dataset Studio Picamera2 undistortion enabled with %s "
                "(calibration resolution: %s)",
                calibration_path.name,
                profile_size,
            )

        self.dataset_dir = Path(dataset_dir)
        self.store = SignDatasetStore(self.dataset_dir)
        self._capture_session_id = uuid.uuid4().hex
        self.port = int(port)
        self.requested_fps = max(1.0, float(target_fps))

        self._condition = threading.Condition()
        self._frames = collections.deque(maxlen=4)
        self._dataset_stats_lock = threading.Lock()
        self._dataset_stats_cache = None
        self._dataset_stats_cached_at = 0.0
        # The browser only receives a downscaled, pre-encoded preview. Keep the
        # source frame reference for its sequence so drawn crops remain full-res.
        self._preview_jpeg = None
        self._preview_sequence = None
        self._preview_source_frame = None
        self._preview_width = 0
        self._preview_height = 0
        self._preview_encoded_fps = 0.0
        self._preview_times = deque(maxlen=20)
        self._preview_thread = None
        self._served_frames = collections.OrderedDict()
        self._pinned_frames = {}
        self._frame_sequence = 0
        self._stop_event = threading.Event()
        self._camera_thread = None
        self._camera_lock = threading.Lock()
        self._last_camera_error = None
        self._camera_released = False

        self._training_lock = threading.Lock()
        self._training_state_lock = threading.Lock()
        self._training_thread = None
        self._training_state = {
            "status": "idle",
            "phase": "Not trained in this session",
            "message": "Collect labelled samples, then train the model.",
            "accuracy": None,
            "report": None,
            "error": None,
        }

        self._test_lock = threading.Lock()
        self._test_stop_event = threading.Event()
        self._test_thread = None
        self._test_detector = None
        self._test_detector_checked = False
        self._test_detector_checked_at = 0.0
        self._test_detector_retry_interval_s = 2.0
        self._test_detector_error = None
        self._test_enabled = False
        self._test_hide_reject_error = False
        self._test_jpeg = None
        self._test_sequence = None
        self._test_source_sequence = None
        self._test_source_frame = None
        self._test_result = None
        # A small bounded history lets the UI save a reviewed hard-negative
        # crop even if a newer test frame has already been processed.
        self._test_candidate_frames = collections.OrderedDict()
        self._test_error = None
        self._test_fps = 0.0
        self._test_times = deque(maxlen=20)

        self.camera = camera_factory(config=self.config)
        self.camera.set_frame_rate(self.requested_fps)
        applied_fps = getattr(self.camera, "requested_frame_rate", None)
        if applied_fps is not None:
            self.requested_fps = float(applied_fps)

    @classmethod
    def from_options(
        cls,
        camera_mode=None,
        camera_index=None,
        width=None,
        height=None,
        fps=20.0,
        temporal_tracking_enabled=False,
        stream_fps=8.0,
        stream_width=1280,
        **kwargs,
    ):
        config = create_camera_config(
            camera_mode=camera_mode,
            camera_index=camera_index,
            width=width,
            height=height,
            target_fps=fps,
        )
        return cls(
            config,
            target_fps=fps,
            temporal_tracking_enabled=temporal_tracking_enabled,
            stream_fps=stream_fps,
            stream_width=stream_width,
            **kwargs,
        )

    def _publish(self, frame):
        if (
            frame is None
            or getattr(frame, "size", 0) == 0
            or getattr(frame, "dtype", None) != np.uint8
            or getattr(frame, "ndim", 0) != 3
            or frame.shape[2] != 3
        ):
            return
        with self._condition:
            self._frame_sequence += 1
            self._frames.append((self._frame_sequence, frame.copy()))
            self._condition.notify_all()

    def _expire_pinned_frames_locked(self):
        cutoff = time.monotonic() - 120.0
        for sequence, (pinned_at, _frame) in list(self._pinned_frames.items()):
            if pinned_at < cutoff:
                self._pinned_frames.pop(sequence, None)

    def _expire_served_frames_locked(self):
        cutoff = time.monotonic() - 120.0
        for sequence, (served_at, _frame) in list(self._served_frames.items()):
            if served_at < cutoff:
                self._served_frames.pop(sequence, None)

    def _remember_served_frame(self, sequence, jpeg_bytes):
        """Retain a compact copy of the exact JPEG delivered for later crop saves."""
        with self._condition:
            self._expire_served_frames_locked()
            self._served_frames[sequence] = (time.monotonic(), bytes(jpeg_bytes))
            self._served_frames.move_to_end(sequence)
            while len(self._served_frames) > 8:
                self._served_frames.popitem(last=False)

    def pin_frame(self, sequence, *, source_frame=None):
        """Keep one displayed camera frame stable while the user labels its crop."""
        with self._condition:
            self._expire_pinned_frames_locked()
            self._expire_served_frames_locked()
            existing = self._pinned_frames.get(sequence)
            if existing is not None:
                self._pinned_frames[sequence] = (time.monotonic(), existing[1])
                return True
            # The API passes the source reference captured atomically with the
            # preview bytes. This avoids a race where the encoder advances
            # between the response snapshot and pin creation.
            frame = source_frame
            served = self._served_frames.get(sequence) if frame is None else None
            if frame is None:
                frame = (
                    cv2.imdecode(
                        np.frombuffer(served[1], dtype=np.uint8),
                        cv2.IMREAD_COLOR,
                    )
                    if served is not None else None
                )
            if (
                frame is None
                and self._preview_sequence == sequence
                and self._preview_source_frame is not None
            ):
                frame = self._preview_source_frame.copy()
            if frame is None:
                frame = next(
                    (frame for current, frame in self._frames if current == sequence),
                    None,
                )
            if frame is None:
                return False
            if sequence not in self._pinned_frames and len(self._pinned_frames) >= 4:
                oldest = min(
                    self._pinned_frames,
                    key=lambda key: self._pinned_frames[key][0],
                )
                self._pinned_frames.pop(oldest, None)
            # The pinned snapshot is immutable: it is never handed back to the
            # camera producer, so retaining this reference avoids another full
            # resolution frame copy on the Raspberry Pi.
            self._pinned_frames[sequence] = (time.monotonic(), frame)
            return True

    def release_pinned_frame(self, sequence):
        with self._condition:
            self._pinned_frames.pop(sequence, None)

    def _frame_by_sequence(self, sequence=None):
        with self._condition:
            self._expire_pinned_frames_locked()
            self._expire_served_frames_locked()
            if sequence is None:
                if not self._frames:
                    return None, None
                seq, frame = self._frames[-1]
                return seq, frame.copy()
            pinned = self._pinned_frames.get(sequence)
            if pinned is not None:
                return sequence, pinned[1].copy()
            served = self._served_frames.get(sequence)
            if served is not None:
                decoded = cv2.imdecode(
                    np.frombuffer(served[1], dtype=np.uint8),
                    cv2.IMREAD_COLOR,
                )
                if decoded is not None and decoded.size:
                    return sequence, decoded
            if (
                self._preview_sequence == sequence
                and self._preview_source_frame is not None
            ):
                return sequence, self._preview_source_frame.copy()
            found = next(
                ((seq, frame) for seq, frame in self._frames if seq == sequence),
                None,
            )
            if found is not None:
                seq, frame = found
                return seq, frame.copy()
            return None, None

    def _folder_snapshot(self):
        now = time.monotonic()
        with self._dataset_stats_lock:
            if (
                self._dataset_stats_cache is not None
                and now - self._dataset_stats_cached_at < 2.0
            ):
                return [dict(item) for item in self._dataset_stats_cache]
            snapshot = self.store.folders()
            self._dataset_stats_cache = [dict(item) for item in snapshot]
            self._dataset_stats_cached_at = now
            return [dict(item) for item in snapshot]

    def _invalidate_folder_snapshot(self):
        with self._dataset_stats_lock:
            self._dataset_stats_cache = None
            self._dataset_stats_cached_at = 0.0

    def _set_training_state(self, **updates):
        with self._training_state_lock:
            self._training_state.update(updates)
            return dict(self._training_state)

    def training_status(self):
        with self._training_state_lock:
            state = dict(self._training_state)
        state["sample_count"] = self.store.count()

        # Training status is session-scoped, but a usable model may have been
        # trained and saved by an earlier run. Report the persisted runtime
        # model independently from this session's training history.
        detector = self._get_test_detector()
        state["model_available"] = detector is not None
        state["model_type"] = (
            detector.model_type if detector is not None else None
        )
        state["model_feature_version"] = (
            detector.feature_version if detector is not None else None
        )
        state["model_path"] = str(
            getattr(
                detector,
                "model_file",
                self._default_runtime_model_path(),
            )
            if detector is not None
            else self._default_runtime_model_path()
        )
        state["model_load_error"] = self._test_detector_error
        return state

    @staticmethod
    def _default_runtime_model_path():
        from train_sign_detector.classification import MODEL_FILE
        return Path(MODEL_FILE)

    def start_training(self, directional_rotation_augmentation=False):
        """Start training, optionally synthesizing directional arrow classes."""
        if not isinstance(directional_rotation_augmentation, bool):
            raise ValueError("directional_rotation_augmentation must be a boolean.")
        self.stop_test()
        with self._training_lock:
            if self._training_thread is not None and self._training_thread.is_alive():
                return False, "Training is already running."
            with self._test_lock:
                if self._test_thread is not None and self._test_thread.is_alive():
                    return False, "The last Test Mode frame is still finishing. Stop Test Mode and retry."
            if self.store.count() < 6:
                return False, "Collect at least 6 labelled crops before training."
            self._set_training_state(
                status="running",
                phase="Preparing dataset",
                message=(
                    "Reading labelled crops and checking class balance…"
                    + (
                        " Directional rotations are enabled for TURN RIGHT / TURN LEFT."
                        if directional_rotation_augmentation else ""
                    )
                ),
                directional_rotation_augmentation=directional_rotation_augmentation,
                accuracy=None,
                report=None,
                error=None,
            )
            self._training_thread = threading.Thread(
                target=self._training_worker,
                args=(directional_rotation_augmentation,),
                name="sign-dataset-training",
                daemon=True,
            )
            self._training_thread.start()
        return True, "Training started."

    def _training_worker(self, directional_rotation_augmentation=False):
        try:
            self._set_training_state(
                phase="Training SVM",
                message=(
                    "Extracting HOG/HSV features, augmenting lighting and evaluating a held-out split…"
                    + (
                        " Generating clockwise/counterclockwise directional samples."
                        if directional_rotation_augmentation else ""
                    )
                ),
            )
            from .classification import MODEL_REPORT_FILE, train_and_evaluate

            model = train_and_evaluate(
                retrain=True,
                dataset_path=self.dataset_dir,
                directional_rotation_augmentation=directional_rotation_augmentation,
            )
            if model is None:
                raise RuntimeError(
                    "Training did not produce a model. Check that at least two classes have enough samples."
                )

            self._set_training_state(
                phase="Loading runtime detector",
                message="Training finished. Loading the same model used by City/Race runtime…",
            )
            from traffic_sign_detector.svm_detector import TrafficSignDetector

            detector = TrafficSignDetector()
            self._configure_test_detector(detector)
            if detector.model is None or detector.model_type != "svm":
                raise RuntimeError(
                    "The trained SVM was saved, but the runtime detector could not load it."
                )

            try:
                report = json.loads(
                    Path(MODEL_REPORT_FILE).read_text(encoding="utf-8")
                )
            except (OSError, ValueError, TypeError):
                report = None

            with self._test_lock:
                self._test_detector = detector
                self._test_detector_checked = True
                self._test_detector_checked_at = time.monotonic()
                self._test_detector_error = None
                self._test_jpeg = None
                self._test_sequence = None
                self._test_result = None
                self._test_candidate_frames.clear()
                self._test_error = None

            accuracy = report.get("accuracy") if isinstance(report, dict) else None
            open_set = report.get("open_set") if isinstance(report, dict) else None
            open_set_message = ""
            if isinstance(open_set, dict):
                open_set_message = (
                    " Open-set rejection calibrated; held-out "
                    f"{open_set.get('rejected_samples', 0)}/"
                    f"{open_set.get('accepted_samples', 0) + open_set.get('rejected_samples', 0)} "
                    "candidates rejected, STOP precision "
                    f"{float(open_set.get('stop_precision', 0.0)):.2f}."
                )
            self._set_training_state(
                status="completed",
                phase="Training complete",
                message=(
                    "SVM trained and runtime detector loaded successfully."
                    + open_set_message
                ),
                accuracy=accuracy,
                report=report,
                error=None,
            )
        except Exception as exc:
            logger.exception("Traffic-sign model training failed")
            self._set_training_state(
                status="failed",
                phase="Training failed",
                message=str(exc),
                error=str(exc),
            )

    def _configure_test_detector(self, detector):
        """Apply workspace-only Test Mode switches to a detector instance."""
        setter = getattr(detector, "set_temporal_tracking_enabled", None)
        if callable(setter):
            setter(self.temporal_tracking_enabled)

    def _get_test_detector(self):
        with self._test_lock:
            if (
                self._test_detector is not None
                and getattr(self._test_detector, "model", None) is not None
            ):
                return self._test_detector

            now = time.monotonic()
            if (
                self._test_detector_checked
                and now - self._test_detector_checked_at
                < self._test_detector_retry_interval_s
            ):
                return None

            self._test_detector_checked = True
            self._test_detector_checked_at = now
            try:
                from traffic_sign_detector.svm_detector import TrafficSignDetector

                detector = TrafficSignDetector()
                self._configure_test_detector(detector)
            except Exception as exc:
                logger.exception("Could not initialize traffic-sign test detector")
                self._test_detector = None
                self._test_detector_error = str(exc)
                return None

            if getattr(detector, "model", None) is None:
                self._test_detector = None
                self._test_detector_error = getattr(
                    detector,
                    "model_load_error",
                    None,
                ) or "The model loader returned no trained model."
                return None

            self._test_detector = detector
            self._test_detector_error = None
            return detector

    def test_status(self):
        detector = self._get_test_detector()
        with self._test_lock:
            result = dict(self._test_result or {})
            model_path = Path(
                getattr(
                    detector,
                    "model_file",
                    self._default_runtime_model_path(),
                )
                if detector is not None
                else self._default_runtime_model_path()
            )
            return {
                "available": detector is not None,
                "model_path": str(model_path),
                "model_exists": model_path.is_file(),
                "model_load_error": self._test_detector_error,
                "enabled": self._test_enabled,
                "hide_reject_error": self._test_hide_reject_error,
                "temporal_tracking_enabled": self.temporal_tracking_enabled,
                "temporal_tracking_status": (
                    "enabled" if self.temporal_tracking_enabled else "disabled"
                ),
                "pending_count": result.get("pending_count", 0),
                "active_track_count": result.get("active_track_count", 0),
                "inference_ms": result.get("inference_ms"),
                "mean_inference_ms": result.get("mean_inference_ms"),
                "model_type": detector.model_type if detector is not None else None,
                "feature_version": detector.feature_version if detector is not None else None,
                "frame_sequence": self._test_sequence,
                "fps": self._test_fps,
                "processed_frames": result.get("processed_frames", 0),
                "detections": result.get("detections", []),
                "detection_count": result.get("detection_count", 0),
                "candidate_count": result.get("candidate_count", 0),
                "rejected_count": result.get("rejected_count", 0),
                "suppressed_count": result.get("suppressed_count", 0),
                "candidate_diagnostics": [
                    {
                        **item,
                        "saved_as_error": any(
                            int(cached["diagnostic"].get("index", -1)) == int(item.get("index", -2))
                            and cached["saved"]
                            for cached in self._test_candidate_frames.get(
                                self._test_sequence, []
                            )
                        ),
                    }
                    for item in result.get("candidate_diagnostics", [])
                ],
                "rejection_enabled": result.get("rejection_enabled", False),
                "rejection_status": (
                    getattr(detector, "rejection_status", "open-set status unavailable")
                    if detector is not None else "detector unavailable"
                ),
                "last_error": self._test_error,
            }

    def set_test_debug_options(self, *, hide_reject_error):
        """Set presentation-only filters for the Traffic Sign Test Mode."""
        if not isinstance(hide_reject_error, bool):
            raise ValueError("hide_reject_error must be a boolean")
        with self._test_lock:
            self._test_hide_reject_error = hide_reject_error
        return hide_reject_error

    def start_test(self):
        if self._training_thread is not None and self._training_thread.is_alive():
            return False, "Wait for training to finish before starting Test Mode."
        detector = self._get_test_detector()
        if detector is None:
            detail = self._test_detector_error or (
                f"No trained model was found at {self._default_runtime_model_path()}."
            )
            return (
                False,
                "Could not load an existing traffic-sign model. "
                f"{detail} Train a new model only if you want to replace it.",
            )
        with self._test_lock:
            if self._test_thread is not None and self._test_thread.is_alive():
                if self._test_enabled:
                    return True, "Test Mode is already running."
                return False, "The previous test frame is still finishing. Retry in a moment."
            self._test_stop_event.clear()
            self._test_enabled = True
            self._test_jpeg = None
            self._test_sequence = None
            self._test_source_sequence = None
            self._test_source_frame = None
            self._test_result = {
                "processed_frames": 0,
                "detection_count": 0,
                "detections": [],
                "candidate_count": 0,
                "rejected_count": 0,
                "suppressed_count": 0,
                "candidate_diagnostics": [],
                "rejection_enabled": False,
                "temporal_tracking_enabled": self.temporal_tracking_enabled,
                "pending_count": 0,
                "active_track_count": 0,
                "width": 0,
                "height": 0,
            }
            self._test_candidate_frames.clear()
            self._test_error = None
            self._test_times.clear()
            self._test_thread = threading.Thread(
                target=self._test_loop,
                name="sign-dataset-live-test",
                daemon=True,
            )
            self._test_thread.start()
        return True, "Live Test Mode started."

    def stop_test(self):
        self._test_stop_event.set()
        with self._test_lock:
            self._test_enabled = False
            thread = self._test_thread
            source_sequence = self._test_source_sequence
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        with self._test_lock:
            if thread is not None and not thread.is_alive():
                self._test_thread = None
            latest_source_sequence = self._test_source_sequence
            self._test_jpeg = None
            self._test_sequence = None
            self._test_source_sequence = None
            self._test_source_frame = None
        for sequence in {source_sequence, latest_source_sequence}:
            if sequence is not None:
                self.release_pinned_frame(sequence)
        return True

    def _test_loop(self):
        from collections import deque as _deque

        last_sequence = None
        next_tick = time.monotonic()
        local_times = _deque(maxlen=20)
        local_inference_ms = _deque(maxlen=20)

        while not self._test_stop_event.is_set():
            sequence, frame = self._frame_by_sequence()
            if frame is None or sequence == last_sequence:
                self._test_stop_event.wait(0.04)
                continue

            started = time.monotonic()
            try:
                with self._test_lock:
                    detector = self._test_detector
                    hide_rejected_debug = self._test_hide_reject_error
                if detector is None or detector.model is None:
                    raise RuntimeError("The runtime traffic-sign model is unavailable.")

                # This setting controls only the debug rendering generated by
                # SVM. Candidate decisions and diagnostics remain untouched.
                debug_options_setter = getattr(
                    detector, "set_debug_overlay_options", None
                )
                if callable(debug_options_setter):
                    debug_options_setter(hide_rejected=hide_rejected_debug)

                annotated = frame.copy()
                result = detector.process_frame(frame, debug_frame=annotated)
                inference_ms = (time.monotonic() - started) * 1000.0
                local_inference_ms.append(inference_ms)
                mean_inference_ms = (
                    sum(local_inference_ms) / len(local_inference_ms)
                    if local_inference_ms else inference_ms
                )
                detections = result.get("detections") or []
                if not detections:
                    cv2.putText(
                        annotated,
                        "NO SIGNS DETECTED",
                        (12, 28),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.65,
                        (180, 190, 205),
                        2,
                        cv2.LINE_AA,
                    )
                model_text = str(detector.model_type or "MODEL").upper()
                tracking_text = (
                    "TRACKING ON"
                    if self.temporal_tracking_enabled else "TRACKING OFF"
                )
                cv2.putText(
                    annotated,
                    (
                        f"TEST MODE | {model_text} | {tracking_text} | "
                        f"{inference_ms:.0f}ms ({mean_inference_ms:.0f}ms AVG) | "
                        f"{len(detections)} DETECTION(S)"
                    ),
                    (12, annotated.shape[0] - 14),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.52,
                    (65, 220, 245),
                    2,
                    cv2.LINE_AA,
                )
                encoded = self._encode_stream_jpeg(
                    annotated,
                    quality=self._preview_jpeg_quality,
                )

                local_times.append(started)
                measured_fps = (
                    (len(local_times) - 1) / (local_times[-1] - local_times[0])
                    if len(local_times) > 1 and local_times[-1] > local_times[0]
                    else 0.0
                )
                normalized_detections = [
                    {
                        "label": str(item.get("text", "")),
                        "class_id": int(item.get("sign_type", -1)),
                        "coordinate": item.get("coordinate"),
                        "novelty_ratio": item.get("novelty_ratio"),
                    }
                    for item in detections
                ]
                candidate_diagnostics = result.get("candidate_diagnostics") or []
                cached_candidates = []
                for item in candidate_diagnostics[:12]:
                    try:
                        first, second = item["coordinate"]
                        x1, y1 = int(first[0]), int(first[1])
                        x2, y2 = int(second[0]), int(second[1])
                        crop = frame[max(0, y1):min(frame.shape[0], y2),
                                     max(0, x1):min(frame.shape[1], x2)]
                        if crop.size == 0:
                            continue
                        # Keep a view into this processed source frame. Its
                        # backing frame remains alive through the view, while JPEG
                        # compression is deferred until a user opens/saves the crop.
                        cached_candidates.append({
                            "diagnostic": dict(item),
                            "crop": crop,
                            "saved": False,
                        })
                    except (KeyError, TypeError, ValueError, IndexError):
                        logger.debug("Skipping malformed test candidate diagnostic")
                public_diagnostics = [
                    {key: value for key, value in item.items() if key != "crop"}
                    for item in candidate_diagnostics[:12]
                ]
                with self._test_lock:
                    self._test_candidate_frames[sequence] = cached_candidates
                    self._test_candidate_frames.move_to_end(sequence)
                    while len(self._test_candidate_frames) > 4:
                        self._test_candidate_frames.popitem(last=False)
                    self._test_jpeg = encoded
                    self._test_sequence = sequence
                    self._test_source_sequence = sequence
                    self._test_source_frame = frame
                    self._test_fps = measured_fps
                    self._test_result = {
                        "processed_frames": int(
                            (self._test_result or {}).get("processed_frames", 0)
                        ) + 1,
                        "detection_count": len(normalized_detections),
                        "detections": normalized_detections,
                        "candidate_count": int(result.get("candidate_count", len(candidate_diagnostics))),
                        "rejected_count": int(result.get("rejected_count", 0)),
                        "suppressed_count": int(result.get("suppressed_count", 0)),
                        "candidate_diagnostics": public_diagnostics,
                        "rejection_enabled": bool(result.get("rejection_enabled", False)),
                        "temporal_tracking_enabled": bool(
                            result.get("temporal_tracking_enabled", self.temporal_tracking_enabled)
                        ),
                        "pending_count": int(result.get("pending_count", 0)),
                        "active_track_count": int(result.get("active_track_count", 0)),
                        "inference_ms": round(inference_ms, 2),
                        "mean_inference_ms": round(mean_inference_ms, 2),
                        "width": int(annotated.shape[1]),
                        "height": int(annotated.shape[0]),
                    }
                    self._test_error = None
                last_sequence = sequence
            except Exception as exc:
                logger.exception("Live traffic-sign test failed")
                with self._test_lock:
                    self._test_error = str(exc)
                self._test_stop_event.wait(0.15)

            # Test inference is bounded independently of camera capture FPS.
            period = 1.0 / self.stream_fps
            next_tick = max(next_tick + period, time.monotonic())
            self._test_stop_event.wait(max(0.0, next_tick - time.monotonic()))

        with self._test_lock:
            self._test_enabled = False
            source_sequence = self._test_source_sequence
            self._test_source_sequence = None
            self._test_source_frame = None
            self._test_jpeg = None
        if source_sequence is not None:
            self.release_pinned_frame(source_sequence)

    def _encode_stream_jpeg(self, frame, *, quality=None):
        """Encode a bounded-width preview while preserving the source aspect ratio."""
        if frame is None or getattr(frame, "size", 0) == 0:
            raise ValueError("Cannot encode an empty preview frame.")
        height, width = frame.shape[:2]
        preview = frame
        if width > self.stream_width:
            scale = self.stream_width / float(width)
            target = (
                max(1, int(round(width * scale))),
                max(1, int(round(height * scale))),
            )
            preview = cv2.resize(frame, target, interpolation=cv2.INTER_AREA)
        selected_quality = (
            self._preview_jpeg_quality if quality is None else int(quality)
        )
        ok, encoded = cv2.imencode(
            ".jpg",
            preview,
            [cv2.IMWRITE_JPEG_QUALITY, selected_quality],
        )
        if not ok:
            raise RuntimeError("Could not encode the stream preview frame.")
        return encoded.tobytes()

    def _preview_loop(self):
        """Encode each newest camera frame at the configured preview rate."""
        last_sequence = None
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            with self._condition:
                while (
                    not self._stop_event.is_set()
                    and (
                        not self._frames
                        or self._frames[-1][0] == last_sequence
                    )
                ):
                    self._condition.wait(timeout=0.5)
                if self._stop_event.is_set():
                    break
                sequence, frame = self._frames[-1]

            now = time.monotonic()
            if now < next_tick:
                self._stop_event.wait(next_tick - now)
                continue

            if self._test_enabled:
                # Test Mode publishes its own annotated preview. Avoid encoding
                # a second unannotated JPEG in parallel at the same FPS.
                self._stop_event.wait(1.0 / self.stream_fps)
                continue

            try:
                jpeg = self._encode_stream_jpeg(frame)
                completed_at = time.monotonic()
                self._preview_times.append(completed_at)
                measured_fps = (
                    (len(self._preview_times) - 1)
                    / (self._preview_times[-1] - self._preview_times[0])
                    if len(self._preview_times) > 1
                    and self._preview_times[-1] > self._preview_times[0]
                    else 0.0
                )
                with self._condition:
                    self._preview_jpeg = jpeg
                    self._preview_sequence = sequence
                    self._preview_source_frame = frame
                    self._preview_width = int(frame.shape[1])
                    self._preview_height = int(frame.shape[0])
                    self._preview_encoded_fps = measured_fps
                    self._condition.notify_all()
                last_sequence = sequence
            except Exception:
                logger.exception("Traffic-sign stream preview encoding failed")

            period = 1.0 / self.stream_fps
            next_tick = max(next_tick + period, time.monotonic())

    def _camera_loop(self):
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            try:
                with self._camera_lock:
                    frame, _ = self.camera.capture_frame(with_resize=False)
                    valid = bool(getattr(self.camera, "last_capture_valid", frame is not None))
                if valid and frame is not None and getattr(frame, "size", 0):
                    self._last_camera_error = None
                    self._publish(frame)
                else:
                    self._last_camera_error = "Camera frame is unavailable."
            except Exception as exc:
                self._last_camera_error = str(exc)
                logger.exception("Traffic-sign dataset camera loop failed")

            period = 1.0 / self.requested_fps
            next_tick += period
            sleep_for = next_tick - time.monotonic()
            if sleep_for > 0:
                self._stop_event.wait(sleep_for)
            else:
                next_tick = time.monotonic()

        with self._camera_lock:
            try:
                self.camera.release()
            except Exception:
                logger.exception("Failed to release sign dataset camera")
            finally:
                self._camera_released = True

    def start(self):
        if self._camera_thread is not None and self._camera_thread.is_alive():
            return
        self._stop_event.clear()
        self._preview_thread = threading.Thread(
            target=self._preview_loop,
            name="sign-dataset-preview-encoder",
            daemon=True,
        )
        self._preview_thread.start()
        self._camera_thread = threading.Thread(
            target=self._camera_loop,
            name="sign-dataset-camera",
            daemon=True,
        )
        self._camera_thread.start()

    def stop(self):
        self.stop_test()
        self._stop_event.set()
        with self._condition:
            self._condition.notify_all()
        thread = self._camera_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        preview_thread = self._preview_thread
        if (
            preview_thread is not None
            and preview_thread.is_alive()
            and preview_thread is not threading.current_thread()
        ):
            preview_thread.join(timeout=2.0)
        if thread is None and not self._camera_released:
            with self._camera_lock:
                try:
                    self.camera.release()
                except Exception:
                    logger.exception("Failed to release sign dataset camera")
                finally:
                    self._camera_released = True
        elif thread is not None and not thread.is_alive():
            self._camera_thread = None

    def status(self):
        measured_fps = getattr(self.camera, "measured_frame_rate", None)
        folders = self._folder_snapshot()
        with self._condition:
            latest = self._frames[-1] if self._frames else None
        resolution = (
            [int(latest[1].shape[1]), int(latest[1].shape[0])]
            if latest is not None else [0, 0]
        )
        return {
            "dataset_directory": str(self.dataset_dir),
            "sample_count": sum(int(item.get("count", 0)) for item in folders),
            "folders": folders,
            "camera": {
                "initialized": bool(getattr(self.camera, "camera_initialized", False)),
                "requested_fps": self.requested_fps,
                "measured_fps": measured_fps,
                "resolution": resolution,
                "frame_sequence": latest[0] if latest is not None else None,
                "last_error": self._last_camera_error,
            },
            "stream": {
                "preview_fps_limit": self.stream_fps,
                "preview_encoded_fps": self._preview_encoded_fps,
                "preview_width_limit": self.stream_width,
                "preview_sequence": self._preview_sequence,
                "preview_resolution": [
                    self._preview_width,
                    self._preview_height,
                ],
            },
        }

    def create_app(self):
        app = Flask(__name__)
        app.config["MAX_CONTENT_LENGTH"] = 256 * 1024

        @app.before_request
        def protect_browser_requests():
            # Remote clients are allowed when the server is intentionally bound
            # beyond loopback. Keep the same-origin guard for browser mutations.
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                if not is_same_origin_request(request):
                    return jsonify(
                        success=False,
                        message="State-changing requests must be same-origin.",
                    ), 403
            return None

        @app.errorhandler(RequestEntityTooLarge)
        def request_too_large(_error):
            return jsonify(success=False, message="Request payload is too large."), 413

        @app.get("/")
        def index():
            return render_template_string(SIGN_DATASET_WORKSPACE_HTML)

        @app.get("/api/status")
        def api_status():
            return jsonify(self.status())

        @app.get("/api/collector/settings")
        def api_get_collector_settings():
            return jsonify(settings={"start_index": self.store.start_index})

        @app.put("/api/collector/settings")
        def api_update_collector_settings():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or "start_index" not in payload:
                return jsonify(
                    success=False,
                    message="start_index must be supplied as a non-negative integer.",
                ), 400
            try:
                with self._training_lock:
                    training_thread = self._training_thread
                    if training_thread is not None and training_thread.is_alive():
                        return jsonify(
                            success=False,
                            message="Image numbering cannot be changed while SVM training is running.",
                        ), 409
                    start_index, renamed_count = self.store.apply_start_index(
                        payload["start_index"]
                    )
                    self._invalidate_folder_snapshot()
            except FileExistsError as exc:
                return jsonify(success=False, message=str(exc)), 409
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            except OSError as exc:
                logger.exception("Could not apply traffic-sign collector numbering")
                return jsonify(
                    success=False,
                    message=f"Could not apply image numbering: {exc}",
                ), 500
            next_index = start_index + renamed_count
            return jsonify(
                success=True,
                message=(
                    f"Renumbered {renamed_count} existing images starting at "
                    f"{start_index}. New captures will continue at {next_index}."
                ),
                settings={
                    "start_index": start_index,
                    "renumbered_count": renamed_count,
                    "next_index": next_index,
                },
            )

        @app.get("/api/dataset/export.zip")
        def api_export_dataset():
            temporary_dir = Path(tempfile.mkdtemp(prefix="traffic-sign-dataset-"))
            archive_path = temporary_dir / "traffic-sign-dataset.zip"
            try:
                with self._training_lock:
                    sample_count = self.store.write_archive(archive_path)
                response = send_file(
                    archive_path,
                    mimetype="application/zip",
                    as_attachment=True,
                    download_name="traffic-sign-dataset.zip",
                    conditional=False,
                )
                response.headers["Cache-Control"] = "no-store"
                response.headers["X-Dataset-Sample-Count"] = str(sample_count)
                response.call_on_close(
                    lambda: shutil.rmtree(temporary_dir, ignore_errors=True)
                )
                return response
            except OSError as exc:
                shutil.rmtree(temporary_dir, ignore_errors=True)
                logger.exception("Could not export traffic-sign dataset")
                return jsonify(
                    success=False,
                    message=f"Could not create dataset ZIP: {exc}",
                ), 500

        @app.delete("/api/frame/<int:sequence>/pin")
        def api_release_frame_pin(sequence):
            self.release_pinned_frame(sequence)
            return jsonify(success=True, released=True, sequence=sequence)

        @app.get("/api/frame.jpg")
        def api_frame():
            with self._condition:
                jpeg = self._preview_jpeg
                sequence = self._preview_sequence
                width = self._preview_width
                height = self._preview_height
                encoded_fps = self._preview_encoded_fps
                source_frame = self._preview_source_frame
            if jpeg is None or sequence is None:
                return jsonify(success=False, message="Waiting for the preview encoder."), 503

            # Pin the exact full-resolution source associated with this preview.
            # The next browser poll releases the old sequence, so idle browsing
            # retains only a tiny bounded number of raw frames.
            if not self.pin_frame(sequence, source_frame=source_frame):
                return jsonify(
                    success=False,
                    message="The source frame expired before it could be pinned.",
                ), 503

            response = Response(jpeg, mimetype="image/jpeg")
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["X-Frame-Sequence"] = str(sequence)
            response.headers["X-Frame-Width"] = str(width)
            response.headers["X-Frame-Height"] = str(height)
            response.headers["X-Preview-FPS"] = f"{self.stream_fps:.2f}"
            response.headers["X-Encoded-FPS"] = f"{encoded_fps:.2f}"
            return response

        @app.post("/api/frame/<int:sequence>/pin")
        def api_pin_frame(sequence):
            if not self.pin_frame(sequence):
                return jsonify(
                    success=False,
                    message="That frame is no longer available. Wait for a new frame and draw again.",
                ), 409
            return jsonify(success=True, frame_sequence=sequence)

        @app.delete("/api/frame/<int:sequence>/pin")
        def api_release_frame(sequence):
            self.release_pinned_frame(sequence)
            return jsonify(success=True)

        @app.post("/api/train")
        def api_start_training():
            payload = request.get_json(silent=True)
            if payload is None:
                payload = {}
            if not isinstance(payload, dict):
                return jsonify(
                    success=False,
                    message="Expected a JSON object for training options.",
                ), 400
            directional_rotation = payload.get(
                "directional_rotation_augmentation",
                False,
            )
            if not isinstance(directional_rotation, bool):
                return jsonify(
                    success=False,
                    message="directional_rotation_augmentation must be a boolean.",
                ), 400
            try:
                started, message = self.start_training(
                    directional_rotation_augmentation=directional_rotation
                )
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            status_code = 202 if started else 409
            return jsonify(success=started, message=message, training=self.training_status()), status_code

        @app.get("/api/train/status")
        def api_training_status():
            return jsonify(training=self.training_status())

        @app.get("/api/test/status")
        def api_test_status():
            return jsonify(test=self.test_status())

        @app.post("/api/test/start")
        def api_start_test():
            started, message = self.start_test()
            return jsonify(success=started, message=message, test=self.test_status()), (
                200 if started else 409
            )

        @app.post("/api/test/stop")
        def api_stop_test():
            self.stop_test()
            return jsonify(success=True, message="Test Mode stopped.", test=self.test_status())

        @app.post("/api/test/debug-options")
        def api_test_debug_options():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or "hide_reject_error" not in payload:
                return jsonify(
                    success=False,
                    message="hide_reject_error must be supplied as a boolean",
                ), 400
            try:
                enabled = self.set_test_debug_options(
                    hide_reject_error=payload["hide_reject_error"]
                )
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            return jsonify(success=True, hide_reject_error=enabled)

        @app.get("/api/test/candidate/<int:sequence>/<int:candidate_index>.jpg")
        def api_test_candidate(sequence, candidate_index):
            with self._test_lock:
                frame_candidates = self._test_candidate_frames.get(sequence)
                candidate = next(
                    (
                        item for item in (frame_candidates or [])
                        if int(item["diagnostic"].get("index", -1)) == candidate_index
                    ),
                    None,
                )
                if candidate is None:
                    return jsonify(
                        success=False,
                        message="That candidate crop has expired.",
                    ), 404
                crop = candidate.get("crop")
                jpeg = candidate.get("jpeg")

            if crop is not None:
                crop_ok, crop_encoded = cv2.imencode(
                    ".jpg",
                    crop,
                    [cv2.IMWRITE_JPEG_QUALITY, 82],
                )
                if not crop_ok:
                    return jsonify(
                        success=False,
                        message="Could not encode the requested candidate crop.",
                    ), 500
                jpeg = crop_encoded.tobytes()
            if jpeg is None:
                return jsonify(
                    success=False,
                    message="That candidate crop has expired.",
                ), 404

            response = Response(bytes(jpeg), mimetype="image/jpeg")
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["X-Frame-Sequence"] = str(sequence)
            response.headers["X-Candidate-Index"] = str(candidate_index)
            return response

        @app.get("/api/test/frame.jpg")
        def api_test_frame():
            with self._test_lock:
                jpeg = self._test_jpeg
                sequence = self._test_sequence
                source_sequence = self._test_source_sequence
                source_frame = self._test_source_frame
                result = dict(self._test_result or {})
                count = int(result.get("detection_count", 0))
                candidate_count = int(result.get("candidate_count", 0))
                rejected_count = int(result.get("rejected_count", 0))
                suppressed_count = int(result.get("suppressed_count", 0))
                rejection_enabled = bool(result.get("rejection_enabled", False))
                width = int(result.get("width", 0))
                height = int(result.get("height", 0))
                fps = self._test_fps
                error = self._test_error
                enabled = self._test_enabled
            if not enabled:
                return jsonify(success=False, message="Test Mode is not running."), 409
            if jpeg is None:
                return jsonify(
                    success=False,
                    message=error or "Waiting for the first analysed frame.",
                ), 503
            if (
                sequence is None
                or source_sequence != sequence
                or source_frame is None
                or not self.pin_frame(sequence, source_frame=source_frame)
            ):
                return jsonify(
                    success=False,
                    message="The analysed source frame is no longer available.",
                ), 503
            response = Response(jpeg, mimetype="image/jpeg")
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["X-Frame-Sequence"] = str(sequence)
            response.headers["X-Detection-Count"] = str(count)
            response.headers["X-Candidate-Count"] = str(candidate_count)
            response.headers["X-Rejected-Count"] = str(rejected_count)
            response.headers["X-Suppressed-Count"] = str(suppressed_count)
            response.headers["X-Rejection-Enabled"] = "1" if rejection_enabled else "0"
            response.headers["X-Test-FPS"] = f"{fps:.2f}"
            response.headers["X-Preview-FPS"] = f"{self.stream_fps:.2f}"
            response.headers["X-Frame-Width"] = str(width)
            response.headers["X-Frame-Height"] = str(height)
            return response

        @app.post("/api/test/save-negative")
        def api_save_test_negative():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify(success=False, message="Expected a JSON request body."), 400
            try:
                sequence = payload.get("frame_sequence")
                candidate_index = payload.get("candidate_index")
                if isinstance(sequence, bool) or isinstance(candidate_index, bool):
                    raise ValueError("Invalid candidate reference.")
                sequence = int(sequence)
                candidate_index = int(candidate_index)
                if sequence <= 0 or candidate_index < 0:
                    raise ValueError("Invalid candidate reference.")
            except (TypeError, ValueError, OverflowError) as exc:
                return jsonify(success=False, message=str(exc)), 400

            # Keep the training lock until the write completes. Otherwise a
            # training worker could start after the check but before save().
            with self._training_lock:
                training_thread = self._training_thread
                if training_thread is not None and training_thread.is_alive():
                    return jsonify(
                        success=False,
                        message="Hard negatives cannot be added while SVM training is running.",
                    ), 409

                with self._test_lock:
                    frame_candidates = self._test_candidate_frames.get(sequence)
                    candidate = next(
                        (
                            item for item in (frame_candidates or [])
                            if int(item["diagnostic"].get("index", -1)) == candidate_index
                        ),
                        None,
                    )
                    if candidate is None:
                        return jsonify(
                            success=False,
                            message="That test candidate has expired. Use a candidate from the latest diagnostics.",
                        ), 409
                    if candidate["saved"]:
                        return jsonify(success=False, message="This candidate was already saved."), 409
                    candidate["saved"] = True
                    cached_crop = candidate.get("crop")
                    crop_jpeg = candidate.get("jpeg")
                    diagnostic = dict(candidate["diagnostic"])

                try:
                    if cached_crop is not None:
                        crop = np.asarray(cached_crop).copy()
                    elif crop_jpeg is not None:
                        crop = cv2.imdecode(
                            np.frombuffer(bytes(crop_jpeg), dtype=np.uint8),
                            cv2.IMREAD_COLOR,
                        )
                    else:
                        crop = None
                    if crop is None or crop.size == 0:
                        raise ValueError("Could not decode the candidate crop.")

                    predicted_label = int(diagnostic.get("predicted_label", 0))
                    first, second = diagnostic["coordinate"]
                    metadata = {
                        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "technique": "hard_negative",
                        "technique_label": TECHNIQUES["hard_negative"],
                        "lighting": "unknown",
                        "lighting_label": LIGHTING_CONDITIONS["unknown"],
                        "view_angle": "unknown",
                        "view_angle_label": VIEW_ANGLES["unknown"],
                        "note": "Reviewed from Live Test Mode and saved as ERROR / hard negative.",
                        "source": "live_test_candidate",
                        "source_frame_sequence": sequence,
                        "source_session_id": self._capture_session_id,
                        "selection_bbox": [
                            int(first[0]), int(first[1]), int(second[0]), int(second[1])
                        ],
                        "predicted_label_id": predicted_label,
                        "predicted_label": label_name(predicted_label),
                        "rejection_reason": str(diagnostic.get("rejection_reason", "")),
                        "nearest_label_id": diagnostic.get("nearest_label"),
                        "novelty_distance": diagnostic.get("distance"),
                        "novelty_threshold": diagnostic.get("threshold"),
                        "novelty_ratio": diagnostic.get("distance_ratio"),
                    }
                    sample = self.store.save(crop, 0, metadata)
                    self._invalidate_folder_snapshot()
                except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError) as exc:
                    with self._test_lock:
                        candidate["saved"] = False
                    logger.exception("Could not save reviewed hard-negative candidate")
                    return jsonify(success=False, message=f"Could not save hard negative: {exc}"), 500

            return jsonify(
                success=True,
                message=f"Saved {sample['filename']} as ERROR / hard negative.",
                sample=sample,
            )

        @app.get("/api/folders")
        def api_folders():
            return jsonify(folders=self._folder_snapshot())

        @app.get("/api/samples")
        def api_samples():
            raw_class_id = request.args.get("class_id")
            try:
                class_id = None if raw_class_id in (None, "", "all") else int(raw_class_id)
                # Keep the no-parameters form for existing integrations, while
                # the browser gallery always uses bounded server-side pages.
                if "limit" not in request.args and "offset" not in request.args:
                    samples = self.store.samples(class_id)
                    return jsonify(samples=samples, total=len(samples))
                raw_offset = request.args.get("offset", "0")
                raw_limit = request.args.get("limit", "48")
                if not raw_offset.isdecimal() or not raw_limit.isdecimal():
                    raise ValueError("offset and limit must be non-negative integers")
                offset, limit = int(raw_offset), int(raw_limit)
                query = request.args.get("q", "")
                samples, total = self.store.sample_page(
                    class_id,
                    offset=offset,
                    limit=limit,
                    query=query,
                )
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            return jsonify(
                samples=samples,
                total=total,
                offset=offset,
                limit=limit,
                has_more=(offset + len(samples)) < total,
            )

        @app.get("/api/sample-refs")
        def api_sample_refs():
            raw_class_id = request.args.get("class_id")
            try:
                class_id = None if raw_class_id in (None, "", "all") else int(raw_class_id)
                references = self.store.sample_refs(
                    class_id,
                    query=request.args.get("q", ""),
                )
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            return jsonify(samples=references, total=len(references))

        @app.post("/api/samples")
        def api_save_sample():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify(success=False, message="Expected a JSON request body."), 400

            raw_class_id = payload.get("class_id")
            if isinstance(raw_class_id, bool):
                return jsonify(success=False, message="Invalid traffic-sign class."), 400
            try:
                class_id = int(raw_class_id)
                if class_id not in SIGN_LABELS:
                    raise ValueError("Unsupported traffic-sign class.")
                sequence = payload.get("frame_sequence")
                if isinstance(sequence, bool):
                    raise ValueError("Invalid frame sequence.")
                sequence = int(sequence)
                padding = payload.get("padding_percent", 5)
                if isinstance(padding, bool) or not isinstance(padding, (int, float)):
                    raise ValueError("Padding must be a number.")
                if not np.isfinite(padding) or padding < 0 or padding > 25:
                    raise ValueError("Padding must be between 0 and 25 percent.")
                technique = str(payload.get("technique", "natural"))
                lighting = str(payload.get("lighting", "unknown"))
                angle = str(payload.get("view_angle", "unknown"))
                if technique not in TECHNIQUES:
                    raise ValueError("Unsupported capture technique.")
                if lighting not in LIGHTING_CONDITIONS:
                    raise ValueError("Unsupported lighting condition.")
                if angle not in VIEW_ANGLES:
                    raise ValueError("Unsupported view angle.")
                note = str(payload.get("note", "")).strip()
                if len(note) > 240:
                    raise ValueError("Notes must be 240 characters or fewer.")
            except (TypeError, ValueError, OverflowError) as exc:
                return jsonify(success=False, message=str(exc)), 400

            _, frame = self._frame_by_sequence(sequence)
            if frame is None:
                return jsonify(
                    success=False,
                    message="That frame has expired. Draw the selection on the newest frame and try again.",
                ), 409
            try:
                x1, y1, x2, y2 = normalize_bbox(payload.get("bbox"), frame.shape)
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400

            pad_x = int(round((x2 - x1) * float(padding) / 100.0))
            pad_y = int(round((y2 - y1) * float(padding) / 100.0))
            crop_x1 = max(0, x1 - pad_x)
            crop_y1 = max(0, y1 - pad_y)
            crop_x2 = min(frame.shape[1], x2 + pad_x)
            crop_y2 = min(frame.shape[0], y2 + pad_y)
            crop = frame[crop_y1:crop_y2, crop_x1:crop_x2].copy()
            metadata = {
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "technique": technique,
                "technique_label": TECHNIQUES[technique],
                "lighting": lighting,
                "lighting_label": LIGHTING_CONDITIONS[lighting],
                "view_angle": angle,
                "view_angle_label": VIEW_ANGLES[angle],
                "note": note,
                "source_frame_sequence": sequence,
                "source_session_id": self._capture_session_id,
                "source_width": int(frame.shape[1]),
                "source_height": int(frame.shape[0]),
                "selection_bbox": [x1, y1, x2, y2],
                "saved_crop_bbox": [crop_x1, crop_y1, crop_x2, crop_y2],
                "crop_width": int(crop.shape[1]),
                "crop_height": int(crop.shape[0]),
                "padding_percent": float(padding),
            }
            try:
                with self._training_lock:
                    training_thread = self._training_thread
                    if training_thread is not None and training_thread.is_alive():
                        return jsonify(
                            success=False,
                            message="Samples cannot be added while SVM training is running.",
                        ), 409
                    sample = self.store.save(crop, class_id, metadata)
                self._invalidate_folder_snapshot()
            except (OSError, ValueError) as exc:
                logger.exception("Could not store labelled traffic-sign crop")
                return jsonify(success=False, message=f"Could not save sample: {exc}"), 500
            self.release_pinned_frame(sequence)
            return jsonify(success=True, message=f"Saved {sample['filename']}.", sample=sample)

        @app.get("/api/samples/<int:class_id>/<path:filename>")
        def api_get_sample(class_id, filename):
            try:
                path = self.store.resolve(class_id, filename)
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            if not path.exists():
                return jsonify(success=False, message="Sample not found."), 404
            return send_file(path, max_age=0)

        @app.delete("/api/samples/<int:class_id>/<path:filename>")
        def api_delete_sample(class_id, filename):
            try:
                with self._training_lock:
                    training_thread = self._training_thread
                    if training_thread is not None and training_thread.is_alive():
                        return jsonify(
                            success=False,
                            message="Samples cannot be deleted while SVM training is running.",
                        ), 409
                    deleted = self.store.delete(class_id, filename)
                    if deleted:
                        self._invalidate_folder_snapshot()
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            if not deleted:
                return jsonify(success=False, message="Sample not found."), 404
            return jsonify(success=True, message=f"Deleted {filename}.")

        @app.post("/api/samples/bulk-delete")
        def api_bulk_delete_samples():
            payload = request.get_json(silent=True)
            selected = payload.get("samples") if isinstance(payload, dict) else None
            if not isinstance(selected, list) or not selected:
                return jsonify(
                    success=False,
                    message="Select at least one sample to delete.",
                ), 400
            if len(selected) > 2000:
                return jsonify(
                    success=False,
                    message="A single deletion batch can contain at most 2,000 samples.",
                ), 413
            try:
                with self._training_lock:
                    training_thread = self._training_thread
                    if training_thread is not None and training_thread.is_alive():
                        return jsonify(
                            success=False,
                            message="Samples cannot be deleted while SVM training is running.",
                        ), 409
                    deleted = self.store.delete_many(selected)
                    self._invalidate_folder_snapshot()
            except FileNotFoundError as exc:
                return jsonify(success=False, message=str(exc)), 409
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            except OSError as exc:
                logger.exception("Could not complete bulk traffic-sign sample deletion")
                return jsonify(
                    success=False,
                    message=f"Bulk deletion could not be completed: {exc}",
                ), 500
            return jsonify(
                success=True,
                message=f"Deleted {len(deleted)} samples.",
                deleted=deleted,
                deleted_count=len(deleted),
            )

        @app.post("/api/samples/delete-all")
        def api_delete_all_samples():
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or payload.get("confirm") is not True:
                return jsonify(
                    success=False,
                    message="Explicit confirmation is required to delete the complete dataset.",
                ), 400
            try:
                with self._training_lock:
                    training_thread = self._training_thread
                    if training_thread is not None and training_thread.is_alive():
                        return jsonify(
                            success=False,
                            message="Samples cannot be deleted while SVM training is running.",
                        ), 409
                    deleted_count = self.store.delete_all()
                    self._invalidate_folder_snapshot()
            except OSError as exc:
                logger.exception("Could not clear the traffic-sign dataset")
                return jsonify(
                    success=False,
                    message=f"Could not delete the complete dataset: {exc}",
                ), 500
            return jsonify(
                success=True,
                message=f"Deleted all {deleted_count} samples.",
                deleted_count=deleted_count,
            )

        @app.post("/api/samples/bulk-move")
        def api_bulk_move_samples():
            payload = request.get_json(silent=True)
            selected = payload.get("samples") if isinstance(payload, dict) else None
            target_class_id = payload.get("target_class_id") if isinstance(payload, dict) else None
            if not isinstance(selected, list) or not selected:
                return jsonify(
                    success=False,
                    message="Select at least one sample to move.",
                ), 400
            if len(selected) > 2000:
                return jsonify(
                    success=False,
                    message="A single move batch can contain at most 2,000 samples.",
                ), 413
            try:
                with self._training_lock:
                    training_thread = self._training_thread
                    if training_thread is not None and training_thread.is_alive():
                        return jsonify(
                            success=False,
                            message="Samples cannot be moved while SVM training is running.",
                        ), 409
                    result = self.store.move_many(selected, target_class_id)
                    self._invalidate_folder_snapshot()
            except FileNotFoundError as exc:
                return jsonify(success=False, message=str(exc)), 409
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            except OSError as exc:
                logger.exception("Could not complete bulk traffic-sign sample move")
                return jsonify(
                    success=False,
                    message=f"Bulk move could not be completed: {exc}",
                ), 500

            moved = result["moved"]
            unchanged = result["unchanged"]
            message = (
                f"Moved {len(moved)} samples to {label_name(int(target_class_id))}."
                if moved else
                f"No files moved; all {len(unchanged)} selected samples were already in that class."
            )
            if unchanged and moved:
                message += f" {len(unchanged)} were already in the destination."
            return jsonify(
                success=True,
                message=message,
                moved=moved,
                moved_count=len(moved),
                unchanged=unchanged,
                unchanged_count=len(unchanged),
                target_class_id=int(target_class_id),
            )

        return app

    def serve_forever(self):
        http_server = make_server(self.host, self.port, self.create_app(), threaded=True)
        try:
            self.start()
            access_urls = _workspace_access_urls(self.host, self.port)
            print("Traffic-sign Dataset Studio is ready. Open one of these URLs:", flush=True)
            for url in access_urls:
                print(f"  {url}", flush=True)
            if self.host in {"0.0.0.0", "::", ""}:
                print(
                    f"  Bind address: {self.host or '0.0.0.0'}:{self.port} "
                    "(listen on all interfaces; not a browser URL)",
                    flush=True,
                )
            logger.info("Traffic-sign dataset workspace listening on %s:%s", self.host, self.port)
            http_server.serve_forever()
        finally:
            http_server.shutdown()
            http_server.server_close()
            self.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Collect and label traffic-sign crops in a browser workspace."
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind address; use 0.0.0.0 to listen on all interfaces (no built-in authentication/TLS).",
    )
    parser.add_argument("--port", type=int, default=5052)
    parser.add_argument("--camera-mode", choices=("picam", "webcam", "opencv"))
    parser.add_argument("--camera-index", type=int)
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--fps", type=float, default=20.0)
    tracking = parser.add_mutually_exclusive_group()
    tracking.add_argument(
        "--enable-temporal-tracking",
        action="store_true",
        dest="temporal_tracking_enabled",
        help="Enable SVM multi-frame object tracking/confirmation in Live Test Mode.",
    )
    tracking.add_argument(
        "--disable-temporal-tracking",
        action="store_false",
        dest="temporal_tracking_enabled",
        help=argparse.SUPPRESS,
    )
    parser.set_defaults(temporal_tracking_enabled=False)
    parser.add_argument(
        "--stream-fps",
        type=float,
        default=8.0,
        help="Maximum browser preview and Live Test inference rate (1-30 FPS).",
    )
    parser.add_argument(
        "--stream-width",
        type=int,
        default=1280,
        help="Maximum JPEG preview width; source-resolution crops are preserved.",
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_DIR)
    args = parser.parse_args(argv)

    if args.port < 1 or args.port > 65535:
        parser.error("--port must be between 1 and 65535")
    if args.camera_index is not None and args.camera_index < 0:
        parser.error("--camera-index must be non-negative")
    if args.fps <= 0:
        parser.error("--fps must be positive")
    if not np.isfinite(args.stream_fps) or not 1.0 <= args.stream_fps <= 30.0:
        parser.error("--stream-fps must be between 1 and 30")
    if not 320 <= args.stream_width <= 3840:
        parser.error("--stream-width must be between 320 and 3840")

    server = SignDatasetWorkspaceServer.from_options(
        camera_mode=args.camera_mode,
        camera_index=args.camera_index,
        width=args.width,
        height=args.height,
        fps=args.fps,
        temporal_tracking_enabled=args.temporal_tracking_enabled,
        stream_fps=args.stream_fps,
        stream_width=args.stream_width,
        dataset_dir=args.dataset,
        host=args.host,
        port=args.port,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Stopping traffic-sign dataset workspace.")
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
