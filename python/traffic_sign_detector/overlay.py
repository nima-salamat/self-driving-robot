"""Render asynchronous sign-detector results on the current full camera frame.

Detector workers operate on the configured ST ROI. This module owns the single
coordinate-space conversion back to camera pixels and deliberately redraws
diagnostic records instead of transporting an old annotated frame from a worker.
"""

import math

import cv2


def sign_roi_offset(frame_shape, config):
    """Return the clamped top-left offset of the ST ROI in full-frame pixels."""
    height, width = frame_shape[:2]
    try:
        left = int(float(getattr(config, "ST_LEFT_ROI", 0.0)) * width)
        top = int(float(getattr(config, "ST_TOP_ROI", 0.0)) * height)
    except (TypeError, ValueError, OverflowError):
        left = top = 0
    return max(0, min(width, left)), max(0, min(height, top))


def translate_sign_coordinate(coordinate, frame_shape, config):
    """Translate a detector-local [(x1,y1),(x2,y2)] box into full-frame pixels."""
    if not isinstance(coordinate, (tuple, list)) or len(coordinate) != 2:
        return None
    left, top = sign_roi_offset(frame_shape, config)
    try:
        points = []
        for point in coordinate:
            if not isinstance(point, (tuple, list)) or len(point) != 2:
                return None
            x, y = float(point[0]), float(point[1])
            if not (math.isfinite(x) and math.isfinite(y)):
                return None
            points.append((int(round(x)) + left, int(round(y)) + top))
    except (TypeError, ValueError, OverflowError):
        return None
    return points


def _draw_box(frame, coordinate, label, color):
    if not coordinate:
        return False
    (x1, y1), (x2, y2) = coordinate
    height, width = frame.shape[:2]
    x1, x2 = max(0, min(width - 1, x1)), max(0, min(width - 1, x2))
    y1, y2 = max(0, min(height - 1, y1)), max(0, min(height - 1, y2))
    if x2 <= x1 or y2 <= y1:
        return False
    cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
    cv2.putText(
        frame,
        str(label)[:72],
        (x1, max(15, y1 - 8)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        color,
        2,
        cv2.LINE_AA,
    )
    return True


def draw_sign_result_overlay(
    debug_frame,
    source_frame,
    sign_result,
    config,
    *,
    hide_rejected=False,
):
    """Draw all available sign diagnostics at correct full-frame coordinates.

    The async result may have been produced from an earlier camera frame, but
    only its boxes/labels are reused. The image underneath always remains the
    current frame being rendered by the City/Race stream loop.
    """
    if (
        debug_frame is None
        or source_frame is None
        or not isinstance(sign_result, dict)
        or getattr(debug_frame, "size", 0) == 0
        or getattr(source_frame, "size", 0) == 0
    ):
        return 0

    drawn = 0
    diagnostics = sign_result.get("candidate_diagnostics")
    if isinstance(diagnostics, list) and diagnostics:
        temporal_enabled = bool(sign_result.get("temporal_tracking_enabled", False))
        for diagnostic in diagnostics:
            if not isinstance(diagnostic, dict):
                continue
            accepted = bool(diagnostic.get("accepted", diagnostic.get("open_set_accepted", False)))
            suppressed = bool(diagnostic.get("suppressed_by_error_container", False))
            duplicate = bool(diagnostic.get("duplicate_suppressed", False))
            if hide_rejected and not accepted:
                continue

            predicted = str(diagnostic.get("predicted_text") or "UNKNOWN")
            if suppressed:
                color = (180, 180, 180)
                label = "SUPPRESSED IN ERROR: " + predicted
            elif duplicate:
                color = (180, 180, 180)
                label = "DUPLICATE: " + predicted
            elif not accepted:
                color = (0, 165, 255)
                label = "REJECT: " + predicted
            elif temporal_enabled and not bool(diagnostic.get("temporal_confirmed", False)):
                color = (0, 200, 255)
                label = "PENDING: " + predicted
            else:
                color = (0, 210, 0)
                label = "ACCEPT: " + predicted

            ratio = diagnostic.get("distance_ratio")
            if ratio is not None:
                try:
                    ratio = float(ratio)
                    if math.isfinite(ratio):
                        label += f" {ratio:.2f}x"
                except (TypeError, ValueError, OverflowError):
                    pass
            coordinate = translate_sign_coordinate(
                diagnostic.get("coordinate"),
                source_frame.shape,
                config,
            )
            drawn += int(_draw_box(debug_frame, coordinate, label, color))
        return drawn

    detections = sign_result.get("detections")
    if not isinstance(detections, list) or not detections:
        primary = sign_result.get("primary_detection")
        detections = [primary] if isinstance(primary, dict) else []

    for detection in detections:
        if not isinstance(detection, dict):
            continue
        label = detection.get("text") or sign_result.get("text") or "SIGN"
        coordinate = translate_sign_coordinate(
            detection.get("coordinate"),
            source_frame.shape,
            config,
        )
        drawn += int(_draw_box(debug_frame, coordinate, label, (0, 210, 0)))
    return drawn
