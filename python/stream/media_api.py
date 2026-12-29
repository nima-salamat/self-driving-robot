"""StreamMedia endpoints and state operations for the Stream dashboard."""
import sys as _sys
from flask import has_request_context

# These methods were moved from WebStreamer without changing their behavior.
# Bind shared Stream globals at import time; BASE_DIR is deliberately resolved
# dynamically so existing tests/configuration patching of stream.BASE_DIR remains valid.
_stream_module = _sys.modules[__package__]
for _global_name, _global_value in vars(_stream_module).items():
    if not _global_name.startswith('__'):
        globals()[_global_name] = _global_value

class StreamMediaMixin:
    @staticmethod
    def _normalize_stream_jpeg_quality(value):
        try:
            quality = int(value)
        except (TypeError, ValueError, OverflowError):
            return 85
        return max(30, min(100, quality))

    @_config_transaction
    def stream_quality_api(self):
        if request.method == "GET":
            return jsonify(
                quality=self._normalize_stream_jpeg_quality(
                    getattr(self.config, "STREAM_JPEG_QUALITY", 85)
                ),
                minimum=30,
                maximum=100,
                step=5,
                persisted=True,
                preference_scope="mode_ui",
            )
        # This is a dashboard encoding preference, not a robot-motion command.
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or "quality" not in body:
            return jsonify(success=False, message="request body must contain an integer quality"), 400
        value = body.get("quality")
        if isinstance(value, bool):
            return jsonify(success=False, message="quality must be an integer from 30 to 100"), 400
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError):
            return jsonify(success=False, message="quality must be an integer from 30 to 100"), 400
        if not math.isfinite(numeric) or not numeric.is_integer() or not 30 <= numeric <= 100:
            return jsonify(success=False, message="quality must be an integer from 30 to 100"), 400

        quality = int(numeric)
        previous_quality = self._normalize_stream_jpeg_quality(
            getattr(self.config, "STREAM_JPEG_QUALITY", 85)
        )
        previous_preferences = dict(self.ui_settings.get("stream", {}))
        self.ui_settings["stream"] = {"jpeg_quality": quality}
        setattr(self.config, "STREAM_JPEG_QUALITY", quality)
        setattr(self.config, "stream_ui_settings", self.ui_settings)
        if not self.save_ui_settings():
            self.ui_settings["stream"] = previous_preferences or {"jpeg_quality": previous_quality}
            setattr(self.config, "STREAM_JPEG_QUALITY", previous_quality)
            setattr(self.config, "stream_ui_settings", self.ui_settings)
            return jsonify(success=False, message="Could not persist Stream image quality preference"), 500

        # Invalidate the current JPEG even when the source frame has not advanced.
        with self._jpeg_cache_lock:
            self._jpeg_cache = None
            self._jpeg_cache_frame_id = None
            self._jpeg_cache_quality = None
        logger.info("Stream JPEG quality changed and saved to UI preferences: %s", quality)
        return jsonify(success=True, quality=quality, persisted=True, preference_scope="mode_ui")

    def video_feed_frame(self):
        # The City renderer uses this timestamp as demand signal. Do not spend
        # CPU preparing/annotating previews when no dashboard client is viewing.
        if has_request_context():
            self.config.stream_last_viewer_request_at = time.monotonic()
        requested_frame_id = request.args.get("since") if has_request_context() else None
        quality = self._normalize_stream_jpeg_quality(
            getattr(self.config, "STREAM_JPEG_QUALITY", 85)
        )

        def cached_frame_is_current(frame_id):
            with self._jpeg_cache_lock:
                return (
                    self._jpeg_cache is not None
                    and frame_id == self._jpeg_cache_frame_id
                    and quality == getattr(self, "_jpeg_cache_quality", None)
                )

        unchanged_frame = False
        with self._frame_lock:
            frozen = getattr(self.config, "frozen_debug_frame", None)
            if frozen is not None:
                # A frozen source frame still needs a fresh JPEG when quality changes.
                frame_id = f"frozen-{int(getattr(self.config, 'frozen_debug_frame_seq', 0))}"
                unchanged_frame = requested_frame_id is not None and requested_frame_id == str(frame_id)
                frame = (
                    None if unchanged_frame and cached_frame_is_current(frame_id)
                    else frozen.copy()
                )
            else:
                frames_list = getattr(self.config, "debug_frames_list", [])
                frame_id = getattr(
                    self.config,
                    "stream_frame_seq",
                    id(frames_list[-1]) if frames_list and frames_list[-1] is not None else None,
                )
                unchanged_frame = requested_frame_id is not None and requested_frame_id == str(frame_id)
                if not frames_list or frames_list[-1] is None:
                    frame = None
                elif unchanged_frame and cached_frame_is_current(frame_id):
                    frame = None
                else:
                    frame = frames_list[-1].copy() if hasattr(frames_list[-1], "copy") else frames_list[-1]

        cache_headers = {
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }

        if unchanged_frame and frame is None:
            response = Response("", status=204)
            response.headers.update(cache_headers)
            response.headers["X-Stream-Frame-Sequence"] = str(frame_id)
            return response

        if frame is None:
            response = Response("", status=204)
            response.headers.update(cache_headers)
            return response

        with self._jpeg_cache_lock:
            if (
                frame_id != self._jpeg_cache_frame_id
                or quality != getattr(self, "_jpeg_cache_quality", None)
                or self._jpeg_cache is None
            ):
                encode_started = time.monotonic()
                try:
                    ret, buffer = cv2.imencode(
                        ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality]
                    )
                    if not ret:
                        response = Response("", status=204)
                        response.headers.update(cache_headers)
                        return response
                    payload = buffer.tobytes()
                except Exception:
                    logger.exception("Failed to encode stream frame")
                    response = Response("", status=503)
                    response.headers.update(cache_headers)
                    return response
                finally:
                    metrics = getattr(self.config, "runtime_metrics", None)
                    if metrics is not None:
                        metrics.record_stage(
                            "stream_encode",
                            (time.monotonic() - encode_started) * 1000.0,
                        )
                self._jpeg_cache = payload
                self._jpeg_cache_frame_id = frame_id
                self._jpeg_cache_quality = quality
            payload = self._jpeg_cache

        response = Response(payload, mimetype="image/jpeg")
        response.headers.update(cache_headers)
        response.headers["X-Stream-Frame-Sequence"] = str(frame_id)
        response.headers["X-Stream-JPEG-Quality"] = str(quality)
        for key, value in self._feature_diagnostics().items():
            if value is not None:
                response.headers["X-Robot-" + key.replace("_", "-")] = json.dumps(value, separators=(",", ":"))
        return response

    def video_feed(self):
        def generate():
            last_frame_id = None
            last_quality = None
            while True:
                # Keep the demand signal alive for legacy MJPEG clients too.
                self.config.stream_last_viewer_request_at = time.monotonic()
                with self._frame_lock:
                    frozen = getattr(self.config, "frozen_debug_frame", None)
                    if frozen is not None:
                        frame = frozen.copy()
                        frame_id = f"frozen-{int(getattr(self.config, 'frozen_debug_frame_seq', 0))}"
                    else:
                        frames_list = getattr(
                            self.config,
                            "debug_frames_list",
                            [],
                        )
                        frame = (
                            (
                                frames_list[-1].copy()
                                if hasattr(frames_list[-1], "copy")
                                else frames_list[-1]
                            )
                            if frames_list and frames_list[-1] is not None
                            else None
                        )
                        frame_id = getattr(
                            self.config,
                            "stream_frame_seq",
                            id(frame) if frame is not None else None,
                        )

                if frame is None:
                    time.sleep(0.05)
                    continue

                quality = self._normalize_stream_jpeg_quality(
                    getattr(self.config, "STREAM_JPEG_QUALITY", 85)
                )
                if frame_id == last_frame_id and quality == last_quality:
                    time.sleep(0.01)
                    continue

                try:
                    ret, buffer = cv2.imencode(
                        ".jpg",
                        frame,
                        [cv2.IMWRITE_JPEG_QUALITY, quality],
                    )
                except Exception:
                    logger.exception("Failed to encode MJPEG stream frame")
                    time.sleep(0.05)
                    continue

                if not ret:
                    time.sleep(0.05)
                    continue

                last_frame_id = frame_id
                last_quality = quality
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + buffer.tobytes()
                    + b"\r\n"
                )

        return Response(
            generate(),
            mimetype="multipart/x-mixed-replace; boundary=frame",
        )

    def take_picture(self):
        if not self._control_allowed():
            return self._control_denied()
        setattr(self.config, "TAKE_PICTURE", True)
        return jsonify(success=True)

    @_config_transaction
    def toggle_record(self):
        if not self._control_allowed():
            return self._control_denied()
        current = getattr(self.config, "RECORD_VIDEO", False)
        new_val = not current
        setattr(self.config, "RECORD_VIDEO", new_val)
        if not self.save_conf_to_json():
            setattr(self.config, "RECORD_VIDEO", current)
            return jsonify(success=False, message="could not persist recording state; previous value restored"), 500
        return jsonify(success=True, recording=new_val)

    def freeze_frame(self):
        if not self._control_allowed():
            return self._control_denied()
        with self._frame_lock:
            frames_list = getattr(self.config, "debug_frames_list", [])
            frame = frames_list[-1] if isinstance(frames_list, (list, tuple)) and frames_list else None
            frame_copy = getattr(frame, "copy", None)
            if frame is not None and callable(frame_copy) and getattr(frame, "size", 1) != 0:
                setattr(
                    self.config,
                    "frozen_debug_frame",
                    frame_copy(),
                )
                setattr(
                    self.config,
                    "frozen_debug_frame_seq",
                    int(getattr(self.config, "frozen_debug_frame_seq", 0)) + 1,
                )
                return jsonify(success=True)
        return jsonify(success=False, message="No frame available"), 409

    def unfreeze_frame(self):
        if not self._control_allowed():
            return self._control_denied()
        # Serialize freeze-state changes with frame readers so an in-flight
        # request cannot observe a partially updated preview state.
        with self._frame_lock:
            if hasattr(self.config, "frozen_debug_frame"):
                delattr(self.config, "frozen_debug_frame")
        return jsonify(success=True)


def register_media_routes(app, streamer):
    """Register stream media routes on the shared Flask app."""
    app.add_url_rule("/video_feed_frame", "video_feed_frame", streamer.video_feed_frame)
    app.add_url_rule("/video_feed", "video_feed", streamer.video_feed)
    app.add_url_rule("/api/stream/quality", "stream_quality_api", streamer.stream_quality_api, methods=["GET", "POST"])
    app.add_url_rule("/take_picture", "take_picture", streamer.take_picture, methods=["POST"])
    app.add_url_rule("/toggle_record", "toggle_record", streamer.toggle_record, methods=["POST"])
    app.add_url_rule("/freeze_frame", "freeze_frame", streamer.freeze_frame, methods=["POST"])
    app.add_url_rule("/unfreeze_frame", "unfreeze_frame", streamer.unfreeze_frame, methods=["POST"])
