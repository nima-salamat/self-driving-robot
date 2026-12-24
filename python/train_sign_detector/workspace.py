"""Browser-based traffic-sign crop collection workspace."""

from __future__ import annotations

import argparse
import collections
import ipaddress
import logging
import os
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, Response, jsonify, render_template_string, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.serving import make_server

from calibration.config import create_camera_config
from utils.web_security import is_loopback_host, is_same_origin_request
from vision.camera import Camera

from .dataset_store import SignDatasetStore
from .labels import SIGN_LABELS, label_name
from .workspace_template import SIGN_DATASET_WORKSPACE_HTML


logger = logging.getLogger(__name__)
PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_DATASET_DIR = PACKAGE_DIR / "collected_dataset"
REMOTE_BIND_OPT_IN = "SIGN_DATASET_ALLOW_UNAUTHENTICATED_REMOTE"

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


def normalize_bbox(value, frame_shape, minimum_size=8):
    """Validate a source-frame rectangle and return integer x1,y1,x2,y2."""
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
    ):
        self.host = str(host).strip()
        loopback_bind = _is_loopback_bind_host(self.host)
        remote_opt_in = os.environ.get(REMOTE_BIND_OPT_IN, "").strip().lower() in {
            "1", "true", "yes", "on"
        }
        if not loopback_bind and not remote_opt_in:
            raise ValueError(
                "Sign Dataset Workspace has no authentication or TLS. Remote binding "
                f"requires explicit opt-in via {REMOTE_BIND_OPT_IN}=1 on a trusted "
                "isolated network; prefer an authenticated HTTPS reverse proxy."
            )
        if not loopback_bind:
            logger.warning(
                "Sign Dataset Workspace is exposed on %s without built-in authentication/TLS",
                self.host,
            )
        self.remote_access_enabled = not loopback_bind

        self.config = camera_config
        setattr(self.config, "APPLY_CAMERA_CALIBRATION", False)
        self.dataset_dir = Path(dataset_dir)
        self.store = SignDatasetStore(self.dataset_dir)
        self.port = int(port)
        self.requested_fps = max(1.0, float(target_fps))

        self._condition = threading.Condition()
        self._frames = collections.deque(maxlen=8)
        # Keep a small, short-lived reference to frames actually delivered to
        # the browser. A slow JPEG decode/network must not make the displayed
        # frame disappear from the camera ring before the user can pin it.
        self._served_frames = collections.OrderedDict()
        self._pinned_frames = {}
        self._frame_sequence = 0
        self._stop_event = threading.Event()
        self._camera_thread = None
        self._camera_lock = threading.Lock()
        self._last_camera_error = None
        self._camera_released = False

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
        **kwargs,
    ):
        config = create_camera_config(
            camera_mode=camera_mode,
            camera_index=camera_index,
            width=width,
            height=height,
            target_fps=fps,
        )
        config.APPLY_CAMERA_CALIBRATION = False
        return cls(config, target_fps=fps, **kwargs)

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
        cutoff = time.monotonic() - 300.0
        for sequence, (served_at, _frame) in list(self._served_frames.items()):
            if served_at < cutoff:
                self._served_frames.pop(sequence, None)

    def _remember_served_frame(self, sequence, jpeg_bytes):
        """Retain a compact copy of the exact JPEG delivered for later crop saves."""
        with self._condition:
            self._expire_served_frames_locked()
            self._served_frames[sequence] = (time.monotonic(), bytes(jpeg_bytes))
            self._served_frames.move_to_end(sequence)
            while len(self._served_frames) > 24:
                self._served_frames.popitem(last=False)

    def pin_frame(self, sequence):
        """Keep one displayed camera frame stable while the user labels its crop."""
        with self._condition:
            self._expire_pinned_frames_locked()
            self._expire_served_frames_locked()
            # Prefer the JPEG-backed snapshot actually delivered to the browser.
            served = self._served_frames.get(sequence)
            frame = (
                cv2.imdecode(
                    np.frombuffer(served[1], dtype=np.uint8),
                    cv2.IMREAD_COLOR,
                )
                if served is not None else None
            )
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
            found = next(
                ((seq, frame) for seq, frame in self._frames if seq == sequence),
                None,
            )
            if found is not None:
                seq, frame = found
                return seq, frame.copy()
            return None, None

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
        self._camera_thread = threading.Thread(
            target=self._camera_loop,
            name="sign-dataset-camera",
            daemon=True,
        )
        self._camera_thread.start()

    def stop(self):
        self._stop_event.set()
        with self._condition:
            self._condition.notify_all()
        thread = self._camera_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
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
        with self._condition:
            latest = self._frames[-1] if self._frames else None
        resolution = (
            [int(latest[1].shape[1]), int(latest[1].shape[0])]
            if latest is not None else [0, 0]
        )
        return {
            "dataset_directory": str(self.dataset_dir),
            "sample_count": self.store.count(),
            "folders": self.store.folders(),
            "camera": {
                "initialized": bool(getattr(self.camera, "camera_initialized", False)),
                "requested_fps": self.requested_fps,
                "measured_fps": measured_fps,
                "resolution": resolution,
                "frame_sequence": latest[0] if latest is not None else None,
                "last_error": self._last_camera_error,
            },
        }

    def create_app(self):
        app = Flask(__name__)
        app.config["MAX_CONTENT_LENGTH"] = 32 * 1024

        @app.before_request
        def protect_local_workspace():
            if not self.remote_access_enabled and not is_loopback_host(request.host):
                return jsonify(success=False, message="Local workspace access requires a loopback Host."), 403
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

        @app.get("/api/frame.jpg")
        def api_frame():
            sequence, frame = self._frame_by_sequence()
            if frame is None:
                return jsonify(success=False, message="Waiting for a camera frame."), 503
            try:
                ok, encoded = cv2.imencode(
                    ".jpg", frame,
                    [cv2.IMWRITE_JPEG_QUALITY, 88],
                )
            except Exception:
                logger.exception("Could not encode sign dataset frame")
                return jsonify(success=False, message="Frame encoding failed."), 500
            if not ok:
                return jsonify(success=False, message="Frame encoding failed."), 500
            # Retain the exact JPEG served to the browser, not a second raw
            # full-resolution copy. Save can decode it later using the same
            # frame sequence even after the live ring has advanced.
            jpeg_bytes = encoded.tobytes()
            self._remember_served_frame(sequence, jpeg_bytes)
            response = Response(jpeg_bytes, mimetype="image/jpeg")
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["X-Frame-Sequence"] = str(sequence)
            response.headers["X-Frame-Width"] = str(frame.shape[1])
            response.headers["X-Frame-Height"] = str(frame.shape[0])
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

        @app.get("/api/folders")
        def api_folders():
            return jsonify(folders=self.store.folders())

        @app.get("/api/samples")
        def api_samples():
            raw_class_id = request.args.get("class_id")
            try:
                class_id = None if raw_class_id in (None, "", "all") else int(raw_class_id)
                samples = self.store.samples(class_id)
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            return jsonify(samples=samples)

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
                "source_width": int(frame.shape[1]),
                "source_height": int(frame.shape[0]),
                "selection_bbox": [x1, y1, x2, y2],
                "saved_crop_bbox": [crop_x1, crop_y1, crop_x2, crop_y2],
                "crop_width": int(crop.shape[1]),
                "crop_height": int(crop.shape[0]),
                "padding_percent": float(padding),
            }
            try:
                sample = self.store.save(crop, class_id, metadata)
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
                deleted = self.store.delete(class_id, filename)
            except ValueError as exc:
                return jsonify(success=False, message=str(exc)), 400
            if not deleted:
                return jsonify(success=False, message="Sample not found."), 404
            return jsonify(success=True, message=f"Deleted {filename}.")

        return app

    def serve_forever(self):
        http_server = make_server(self.host, self.port, self.create_app(), threaded=True)
        try:
            self.start()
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
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5052)
    parser.add_argument("--camera-mode", choices=("picam", "webcam", "opencv"))
    parser.add_argument("--camera-index", type=int)
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--fps", type=float, default=20.0)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET_DIR)
    args = parser.parse_args(argv)

    if args.port < 1 or args.port > 65535:
        parser.error("--port must be between 1 and 65535")
    if args.camera_index is not None and args.camera_index < 0:
        parser.error("--camera-index must be non-negative")
    if args.fps <= 0:
        parser.error("--fps must be positive")

    server = SignDatasetWorkspaceServer.from_options(
        camera_mode=args.camera_mode,
        camera_index=args.camera_index,
        width=args.width,
        height=args.height,
        fps=args.fps,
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
