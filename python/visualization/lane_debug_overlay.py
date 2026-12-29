"""Render lane-detection diagnostics outside the perception pipeline.

Perception engines return structured geometry in debug.draw_data only when
DEBUG or STREAM is enabled. This module owns all presentation drawing.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

MAX_DEBUG_SEGMENTS_PER_REGION = 96

_DEFAULT_ROI_COLORS = {
    "RL": "#ff7b7b",
    "LL": "#7bffb8",
    "CW": "#ffd27b",
    "ST": "#bf7bff",
    "OBJ": "#ff5757",
    "BEV": "#d946ef",
}


def roi_color_bgr(config, key):
    """Resolve a Stream-configured ROI color and convert CSS RGB to OpenCV BGR."""
    settings = getattr(config, "stream_ui_settings", {}) if config is not None else {}
    colors = settings.get("colors", {}) if isinstance(settings, dict) else {}
    value = colors.get(key) if isinstance(colors, dict) else None
    if not isinstance(value, str) or len(value) != 7 or not value.startswith("#"):
        value = _DEFAULT_ROI_COLORS.get(key, "#9ad0ff")
    try:
        red = int(value[1:3], 16)
        green = int(value[3:5], 16)
        blue = int(value[5:7], 16)
    except (TypeError, ValueError):
        red, green, blue = (0xFF, 0xD0, 0x9A)
    return blue, green, red




def normalize_display_frame(frame, config):
    """Normalize debug/Stream frames to the camera's configured preview size.

    The normal vision path generally uses a resized frame; STOP, marker
    handling and fallback publication can still receive the raw sensor image.
    Normalizing at the display boundary keeps text and annotations consistent.
    """
    if frame is None:
        return None
    try:
        if getattr(frame, "size", 0) == 0 or len(frame.shape) < 2:
            return frame
        camera = getattr(config, "camera", None) if config is not None else None
        target_width = int(getattr(camera, "resize_width", 0) or 0)
        target_height = int(getattr(camera, "resize_height", 0) or 0)
        if target_width <= 0 or target_height <= 0:
            return frame
        height, width = frame.shape[:2]
        if width == target_width and height == target_height:
            return frame
        interpolation = (
            cv2.INTER_AREA
            if width > target_width or height > target_height
            else cv2.INTER_LINEAR
        )
        return cv2.resize(frame, (target_width, target_height), interpolation=interpolation)
    except (AttributeError, TypeError, ValueError, OverflowError, cv2.error):
        return frame


def _finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def resolve_visual_steering_angle(config, controller_angle, vision_angle=None):
    """Return only the controller's last successfully applied steering output.

    The vision target remains accepted for call compatibility, but a
    perception target is not an actuator command and must not replace a
    missing controller output.
    """
    return _finite_number(controller_angle)


def _extract_segment(line):
    try:
        coords = np.asarray(line, dtype=np.float64).reshape(-1)
    except (TypeError, ValueError, OverflowError):
        return None
    if coords.size < 4 or not np.all(np.isfinite(coords[:4])):
        return None
    return tuple(int(round(float(value))) for value in coords[:4])


def _scaled_point(x, y, sx, sy):
    return int(round(float(x) * sx)), int(round(float(y) * sy))


def _draw_segment_list(canvas, segments, offset, sx, sy, color, thickness):
    if segments is None:
        return
    # These lines are presentation-only. Hough may emit a very large candidate
    # set on noisy frames; drawing all of it can monopolize the Stream renderer
    # and compete with camera/perception on small CPUs. Sample the full set so
    # the preview still shows candidates from across the ROI without changing
    # the detector output or the control path.
    try:
        count = len(segments)
    except (TypeError, OverflowError):
        count = 0
    if count > MAX_DEBUG_SEGMENTS_PER_REGION and hasattr(segments, "__getitem__"):
        source_segments = segments
        stride = count / float(MAX_DEBUG_SEGMENTS_PER_REGION)
        segments = (
            source_segments[int(index * stride)]
            for index in range(MAX_DEBUG_SEGMENTS_PER_REGION)
        )
    ox, oy = offset
    for item in segments:
        coords = _extract_segment(item)
        if coords is None:
            continue
        x1, y1, x2, y2 = coords
        p1 = _scaled_point(ox + x1, oy + y1, sx, sy)
        p2 = _scaled_point(ox + x2, oy + y2, sx, sy)
        cv2.line(canvas, p1, p2, color, thickness, cv2.LINE_AA)


def _draw_dashed_line(canvas, p1, p2, color, thickness=2, dash=10, gap=7):
    x1, y1 = map(float, p1)
    x2, y2 = map(float, p2)
    length = math.hypot(x2 - x1, y2 - y1)
    if length < 1.0:
        return
    ux = (x2 - x1) / length
    uy = (y2 - y1) / length
    position = 0.0
    while position < length:
        end = min(length, position + dash)
        start_point = (
            int(round(x1 + ux * position)),
            int(round(y1 + uy * position)),
        )
        end_point = (
            int(round(x1 + ux * end)),
            int(round(y1 + uy * end)),
        )
        cv2.line(canvas, start_point, end_point, color, thickness, cv2.LINE_AA)
        position = end + gap

def _draw_dashed_rectangle(canvas, box, sx, sy, color, thickness=1):
    """Show an adaptive recovery window without replacing the configured ROI."""
    left, top, right, bottom = _scaled_box(box, sx, sy)
    _draw_dashed_line(canvas, (left, top), (right, top), color, thickness, 7, 5)
    _draw_dashed_line(canvas, (right, top), (right, bottom), color, thickness, 7, 5)
    _draw_dashed_line(canvas, (right, bottom), (left, bottom), color, thickness, 7, 5)
    _draw_dashed_line(canvas, (left, bottom), (left, top), color, thickness, 7, 5)



def _draw_lane_tracking(canvas, tracking, boxes, sx, sy, font_scale, thickness):
    if not isinstance(tracking, dict) or not tracking.get("enabled"):
        return
    height, width = canvas.shape[:2]
    y_ref = _finite_number(tracking.get("y_ref_px"))
    if y_ref is not None:
        y = int(round(y_ref * sy))
        cv2.line(canvas, (0, y), (width - 1, y), (115, 115, 115), 1, cv2.LINE_AA)

    side_specs = (
        ("left", "LL", (80, 235, 150), (0, 185, 255)),
        ("right", "RL", (255, 220, 80), (0, 185, 255)),
    )
    for side_name, roi_name, observed_color, inferred_color in side_specs:
        side = tracking.get(side_name) or {}
        line = side.get("line") if side.get("observed") else None
        predicted = side.get("predicted_line")
        pending = side.get("reacquiring_line")
        if isinstance(line, (list, tuple)) and len(line) >= 4:
            x1, y1, x2, y2 = map(float, line[:4])
            cv2.line(
                canvas,
                _scaled_point(x1, y1, sx, sy),
                _scaled_point(x2, y2, sx, sy),
                observed_color,
                max(2, thickness + 1),
                cv2.LINE_AA,
            )
        elif isinstance(side.get("predicted_points"), (list, tuple)) and len(side.get("predicted_points")) >= 2:
            points = [
                _scaled_point(point[0], point[1], sx, sy)
                for point in side["predicted_points"]
                if isinstance(point, (list, tuple)) and len(point) >= 2
            ]
            for start, end in zip(points, points[1:]):
                _draw_dashed_line(
                    canvas, start, end, inferred_color,
                    max(2, thickness + 1), dash=9, gap=6,
                )
        elif isinstance(predicted, (list, tuple)) and len(predicted) >= 4:
            x1, y1, x2, y2 = map(float, predicted[:4])
            if side.get("coasting"):
                # A one/two-frame Hough dropout keeps the last measured
                # geometry solid; it is not yet a new inferred boundary.
                cv2.line(
                    canvas,
                    _scaled_point(x1, y1, sx, sy),
                    _scaled_point(x2, y2, sx, sy),
                    observed_color,
                    max(2, thickness),
                    cv2.LINE_AA,
                )
            else:
                _draw_dashed_line(
                    canvas,
                    _scaled_point(x1, y1, sx, sy),
                    _scaled_point(x2, y2, sx, sy),
                    inferred_color,
                    max(2, thickness + 1),
                )
        if isinstance(pending, (list, tuple)) and len(pending) >= 4:
            x1, y1, x2, y2 = map(float, pending[:4])
            _draw_dashed_line(canvas, _scaled_point(x1, y1, sx, sy),
                              _scaled_point(x2, y2, sx, sy), (0, 220, 255),
                              max(2, thickness + 1), dash=5, gap=4)

        status = str(side.get("status") or "UNKNOWN").upper()
        track_id = side.get("track_id")
        if status == "DETECTED":
            label = f"{side_name.upper()} DETECTED"
            if track_id is not None:
                label += f" #{int(track_id)}"
            color = observed_color
        elif status == "REACQUIRING":
            reacquiring_label = "REACQUIRING {}/{}".format(
                int(side.get("pending_hits", 0)),
                int(side.get("pending_required", 3)),
            )
            label = (
                f"{side_name.upper()} INFERRED · {reacquiring_label}"
                if side.get("inferred") else f"{side_name.upper()} {reacquiring_label}"
            )
            color = (0, 220, 255)
        elif "INFERRED" in status:
            missed = int(side.get("missed_frames", 0))
            label = "{} INFERRED {}f".format(side_name.upper(), missed)
            color = inferred_color
        elif status == "COASTING":
            label = "{} TRACK HOLD {}f".format(
                side_name.upper(), int(side.get("missed_frames", 0))
            )
            color = observed_color

        elif status == "PREDICTED":
            label = "{} PREDICTED {}f".format(
                side_name.upper(), int(side.get("missed_frames", 0))
            )
            color = inferred_color
        else:
            label = f"{side_name.upper()} LOST"
            color = (60, 70, 255)

        detector_stats = "H{}/C{}/T{}".format(
            int(side.get("raw_hough_count", 0)),
            int(side.get("candidate_count", 0)),
            int(side.get("ranked_count", 0)),
        )
        label += " [" + detector_stats + "]"

        recovery = side.get("recovery") or {}
        if recovery and not recovery.get("prediction_valid", True):
            distances = recovery.get("edge_distances_px") or {}
            outside = max(
                _finite_number(distances.get("outside_left_px")) or 0.0,
                _finite_number(distances.get("outside_right_px")) or 0.0,
            )
            reason = str(recovery.get("reason") or "")
            if reason == "predicted_boundary_outside_recovery_limit":
                label += " · OUTSIDE ROI {:.0f}px".format(outside)

        configured_box = boxes.get(roi_name)
        search_box = side.get("search_roi") or configured_box
        if configured_box:
            left, top, _right, _bottom = _scaled_box(configured_box, sx, sy)
            text_x = max(4, min(width - 4, left + 4))
            text_y = max(14, min(height - 4, top + 17))
        elif search_box:
            left, top, _right, _bottom = _scaled_box(search_box, sx, sy)
            text_x = max(4, min(width - 4, left + 4))
            text_y = max(14, min(height - 4, top + 17))
        else:
            text_x = 6 if side_name == "left" else max(6, width // 2)
            text_y = 18

        # The solid rectangle is always the exact configured ROI. An expanded
        # temporal search corridor is shown separately with a dashed outline.
        if search_box and configured_box:
            if tuple(map(int, search_box)) != tuple(map(int, configured_box)):
                _draw_dashed_rectangle(
                    canvas, search_box, sx, sy, inferred_color, 1
                )
                label += " · RECOVERY SEARCH"
        expected_x = _finite_number(side.get("expected_x"))
        if expected_x is not None and y_ref is not None:
            expected_point = _scaled_point(expected_x, y_ref, sx, sy)
            cv2.drawMarker(canvas, expected_point, (0, 220, 255),
                           cv2.MARKER_CROSS, max(7, int(10 * min(sx, sy))),
                           max(1, thickness), cv2.LINE_AA)
        cv2.putText(
            canvas, label, (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX, font_scale,
            (0, 0, 0), max(2, thickness + 2), cv2.LINE_AA,
        )
        cv2.putText(
            canvas, label, (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX, font_scale,
            color, thickness, cv2.LINE_AA,
        )

    lane_center = _finite_number(tracking.get("lane_center_px"))
    if lane_center is not None and y_ref is not None:
        point = _scaled_point(lane_center, y_ref, sx, sy)
        cv2.circle(canvas, point, max(4, int(round(5 * min(sx, sy)))),
                   (255, 255, 255), -1, cv2.LINE_AA)
        cv2.circle(canvas, point, max(5, int(round(7 * min(sx, sy)))),
                   (0, 210, 255), 2, cv2.LINE_AA)

    center_points = tracking.get("center_points") or ()
    scaled_centers = [
        _scaled_point(float(point[0]), float(point[1]), sx, sy)
        for point in center_points
        if isinstance(point, (list, tuple)) and len(point) >= 2
    ]
    if len(scaled_centers) >= 2:
        cv2.polylines(canvas, [np.asarray(scaled_centers, dtype=np.int32)],
                      False, (255, 255, 255), max(1, thickness), cv2.LINE_AA)
        for point in scaled_centers:
            cv2.circle(canvas, point, max(3, thickness + 1), (0, 210, 255), -1, cv2.LINE_AA)

    steering_center = _finite_number(tracking.get("steering_center_px"))
    if steering_center is not None and y_ref is not None:
        control_point = _scaled_point(steering_center, y_ref, sx, sy)
        cv2.drawMarker(canvas, control_point, (255, 255, 255), cv2.MARKER_TILTED_CROSS,
                       max(9, int(13 * min(sx, sy))), max(2, thickness), cv2.LINE_AA)

    state = str(tracking.get("state") or "UNKNOWN").upper()
    lane_width = _finite_number(tracking.get("lane_width_px"))
    geometry_mode = str(tracking.get("geometry_mode") or "perspective").upper()
    width_model = str(tracking.get("lane_width_model") or "perspective_profile").upper()
    summary = f"LANE TRACK: {state} | {geometry_mode} / {width_model}"
    confidence = _finite_number(tracking.get("perception_quality"))
    if lane_width is not None:
        summary += f" | WIDTH {lane_width:.0f}px"
    if confidence is not None:
        summary += f" | CONF {confidence:.2f}"
    if tracking.get("pair_reacquire_required"):
        pending_hits = int(tracking.get("pair_pending_hits", 0))
        pending_required = int(tracking.get("pair_pending_required", 3))
        summary += f" | PAIR REACQUIRE {pending_hits}/{pending_required}"
    summary_scale = max(0.30, min(0.48, font_scale + 0.05))
    if not tracking.get("suppress_labels", False):
        cv2.putText(
            canvas, summary, (7, max(16, int(20 * sy))),
            cv2.FONT_HERSHEY_SIMPLEX, summary_scale,
            (0, 0, 0), max(2, thickness + 2), cv2.LINE_AA,
        )
        cv2.putText(
            canvas, summary, (7, max(16, int(20 * sy))),
            cv2.FONT_HERSHEY_SIMPLEX, summary_scale,
            (255, 255, 255), thickness, cv2.LINE_AA,
        )


def _scaled_box(box, sx, sy):
    left, top, right, bottom = box
    return (
        int(round(left * sx)),
        int(round(top * sy)),
        int(round(right * sx)),
        int(round(bottom * sy)),
    )


def _draw_classical(canvas, data, config):
    height, width = canvas.shape[:2]
    source_width = max(1, int(data.get("frame_width", width)))
    source_height = max(1, int(data.get("frame_height", height)))
    sx, sy = width / source_width, height / source_height
    # roi_bounds describes the actual detector crop (which can be a
    # temporary recovery window); configured_roi_bounds is the user's exact
    # persisted rectangle and remains the solid ROI outline.
    boxes = data.get("roi_bounds") or {}
    configured = data.get("configured_roi_bounds")
    display_boxes = dict(boxes)
    if isinstance(configured, dict):
        display_boxes.update(configured)
    if config is None:
        return

    rl_color = roi_color_bgr(config, "RL")
    ll_color = roi_color_bgr(config, "LL")
    cw_color = roi_color_bgr(config, "CW")
    lane_mode = str(getattr(config, "LANE_ROI_MODE", "rectangle")).lower()
    lane_is_trapezoid = lane_mode == "trapezoid"
    cw_is_trapezoid = bool(getattr(config, "CW_TRAPEZOID_MODE", False))

    rl_box = display_boxes.get("RL")
    ll_box = display_boxes.get("LL")
    cw_box = display_boxes.get("CW")
    if rl_box:
        left, top, right, bottom = _scaled_box(rl_box, sx, sy)
        if lane_is_trapezoid:
            base_width = (float(getattr(config, "RL_RIGHT_ROI", 0.9)) -
                          float(getattr(config, "RL_LEFT_ROI", 0.6))) * source_width * sx
            top_right = left + int(round(base_width * float(getattr(config, "RL_TOP_WIDTH_FACTOR", 0.85))))
            cv2.polylines(canvas, [np.asarray([
                [left, top], [top_right, top], [right, bottom], [left, bottom]
            ], dtype=np.int32)], True, rl_color, 1, cv2.LINE_AA)
        else:
            cv2.rectangle(canvas, (left, top), (right, bottom), rl_color, 1)
    if ll_box:
        left, top, right, bottom = _scaled_box(ll_box, sx, sy)
        if lane_is_trapezoid:
            base_width = (float(getattr(config, "LL_RIGHT_ROI", 0.5)) -
                          float(getattr(config, "LL_LEFT_ROI", 0.2))) * source_width * sx
            top_left = right - int(round(base_width * float(getattr(config, "LL_TOP_WIDTH_FACTOR", 0.85))))
            cv2.polylines(canvas, [np.asarray([
                [top_left, top], [right, top], [right, bottom], [left, bottom]
            ], dtype=np.int32)], True, ll_color, 1, cv2.LINE_AA)
        else:
            cv2.rectangle(canvas, (left, top), (right, bottom), ll_color, 1)
    if cw_box:
        left, top, right, bottom = _scaled_box(cw_box, sx, sy)
        if cw_is_trapezoid:
            factor = float(getattr(config, "CW_TOP_WIDTH_FACTOR", 0.9))
            box_width = right - left
            inset = int(round(box_width * (1.0 - factor) / 2.0))
            cv2.polylines(canvas, [np.asarray([
                [left + inset, top], [right - inset, top],
                [right, bottom], [left, bottom]
            ], dtype=np.int32)], True, cw_color, 1, cv2.LINE_AA)
        else:
            cv2.rectangle(canvas, (left + 1, top), (right - 1, bottom), cw_color, 1)

    crosswalk_geometry = data.get("crosswalk_geometry")
    if isinstance(crosswalk_geometry, dict):
        bbox = crosswalk_geometry.get("bbox")
        try:
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise ValueError("crosswalk bbox must contain left, top, right, bottom")
            left, top, right, bottom = (float(value) for value in bbox)
            if not all(np.isfinite(value) for value in (left, top, right, bottom)):
                raise ValueError("crosswalk bbox must be finite")
            if right <= left or bottom <= top:
                raise ValueError("crosswalk bbox must have positive area")
            first = _scaled_point(left, top, sx, sy)
            second = _scaled_point(right, bottom, sx, sy)
            cv2.rectangle(canvas, first, second, (0, 235, 255), 2, cv2.LINE_AA)
            if not data.get("suppress_labels", False):
                label = "CROSSWALK · " + str(crosswalk_geometry.get("color", "UNKNOWN"))
                text_x = max(4, min(width - 4, first[0] + 3))
                text_y = first[1] - 8 if first[1] > 24 else min(height - 4, second[1] + 18)
                cv2.putText(canvas, label, (text_x, text_y),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 0, 0), 3, cv2.LINE_AA)
                cv2.putText(canvas, label, (text_x, text_y),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 235, 255), 1, cv2.LINE_AA)
        except (TypeError, ValueError, IndexError, OverflowError):
            pass

    offsets = data.get("line_offsets") or {}
    line_sets = data.get("lines") or {}
    for key, color, thickness in (
        ("RL", rl_color, 2),
        ("LL", ll_color, 2),
        ("CW", cw_color, 2),
    ):
        _draw_segment_list(
            canvas, line_sets.get(key), offsets.get(key, (0, 0)),
            sx, sy, color, thickness,
        )

    for key, color in (("RL", rl_color), ("LL", ll_color)):
        mid_x = _finite_number((data.get("midpoints") or {}).get(key))
        box = boxes.get(key) or display_boxes.get(key)
        if mid_x is None or not box:
            continue
        left, top, right, bottom = box
        local_x = left + mid_x
        point = _scaled_point(local_x, (top + bottom) / 2.0, sx, sy)
        cv2.circle(canvas, point, max(3, int(round(4 * min(sx, sy)))), color, -1)

    _draw_lane_tracking(
        canvas,
        data.get("lane_tracking"),
        display_boxes,
        sx,
        sy,
        max(0.30, min(0.48, height / 1200.0)),
        max(1, int(round(height / 720.0))),
    )

    font_scale = max(0.24, min(0.38, height / 1400.0))
    thickness = max(1, int(round(height / 720.0)))
    settings = getattr(config, "stream_ui_settings", {}) if config is not None else {}
    selected = settings.get("frame_overlay", {}) if isinstance(settings, dict) else {}
    show_candidate_labels = selected.get("candidate_labels", True) is not False
    label = "Candidate:"
    (_, label_height), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness)
    candidate_label_items = (("RL", rl_color), ("LL", ll_color)) if show_candidate_labels and not data.get("suppress_labels", False) else ()
    for key, color in candidate_label_items:
        box = display_boxes.get(key)
        if not box:
            continue
        left, top, _, _ = _scaled_box(box, sx, sy)
        x = max(4, min(width - 4, left + 4))
        y = max(label_height + 4, min(height - 4, top + max(12, int(height * 0.04))))
        cv2.putText(canvas, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, font_scale, color, thickness, cv2.LINE_AA)

    center_x = _finite_number(data.get("frame_center_x"))
    if center_x is None:
        center_x = source_width / 2.0
    center_x = int(round(center_x * sx))
    cv2.line(canvas, (center_x, 0), (center_x, height), (0, 0, 255), 1, cv2.LINE_AA)

    lane_center_x = _finite_number(data.get("lane_center_x"))
    center_offset = _finite_number(data.get("lane_center_offset_px"))
    if lane_center_x is not None:
        perception_x = int(round(lane_center_x * sx))
        perception_x = int(np.clip(perception_x, 0, width - 1))
        cv2.line(canvas, (perception_x, 0), (perception_x, height), (180, 0, 255), 1, cv2.LINE_AA)
    elif center_offset is not None:
        perception_center = _finite_number(data.get("frame_center_x"))
        if perception_center is None:
            perception_center = source_width / 2.0
        perception_x = int(round((perception_center - center_offset) * sx))
        perception_x = int(np.clip(perception_x, 0, width - 1))
        cv2.line(canvas, (perception_x, 0), (perception_x, height), (180, 0, 255), 1, cv2.LINE_AA)

def _draw_blsf(canvas, data, config):
    height, width = canvas.shape[:2]
    source_width = max(1, int(data.get("frame_width", width)))
    source_height = max(1, int(data.get("frame_height", height)))
    sx, sy = width / source_width, height / source_height
    y_values = np.arange(source_height, dtype=np.float32)
    for model, key in ((data.get("left_model"), "LL"), (data.get("right_model"), "RL")):
        if model is None:
            continue
        try:
            x_values = np.polyval(np.asarray(model, dtype=np.float64), y_values)
        except (TypeError, ValueError, np.linalg.LinAlgError):
            continue
        points = np.column_stack((x_values * sx, y_values * sy)).astype(np.int32)
        valid = (points[:, 0] >= 0) & (points[:, 0] < width) & (points[:, 1] >= 0) & (points[:, 1] < height)
        points = points[valid]
        if len(points) > 1:
            cv2.polylines(canvas, [points], False, roi_color_bgr(config, key), 2, cv2.LINE_AA)

    center_x = int(round(width / 2.0))
    cv2.line(canvas, (center_x, 0), (center_x, height), (0, 0, 255), 1, cv2.LINE_AA)

    source_center = _finite_number(data.get("lane_center_x"))
    if source_center is not None:
        x = int(np.clip(round(source_center * sx), 0, width - 1))
        cv2.line(canvas, (x, 0), (x, height), (180, 0, 255), 1, cv2.LINE_AA)

    roi = data.get("crosswalk_roi")
    if roi and len(roi) == 4:
        top, bottom, left, right = roi
        left, top, right, bottom = _scaled_box((left, top, right, bottom), sx, sy)
        cv2.rectangle(canvas, (left, top), (right, bottom), roi_color_bgr(config, "CW"), 1)
        _draw_segment_list(
            canvas,
            data.get("crosswalk_lines"),
            (int(roi[2]), int(roi[0])),
            sx, sy, roi_color_bgr(config, "CW"), 2,
        )
def _draw_ml(canvas, data):
    height, width = canvas.shape[:2]
    source_width = max(1, int(data.get("frame_width", width)))
    mask = data.get("mask")
    if mask is not None:
        try:
            mask_array = np.asarray(mask, dtype=np.float32)
            if mask_array.ndim == 2 and mask_array.size:
                if mask_array.shape != (height, width):
                    mask_array = cv2.resize(mask_array, (width, height), interpolation=cv2.INTER_LINEAR)
                mask_u8 = np.uint8(np.clip(mask_array, 0.0, 1.0) * 255.0)
                _, binary = cv2.threshold(mask_u8, 100, 255, cv2.THRESH_BINARY)
                contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                cv2.drawContours(canvas, contours, -1, (0, 255, 0), 2)
        except (TypeError, ValueError, cv2.error):
            pass
    frame_center = int(round(width / 2.0))
    cv2.line(canvas, (frame_center, 0), (frame_center, height), (0, 0, 255), 1, cv2.LINE_AA)
    center_x = _finite_number(data.get("center_x"))
    if center_x is not None:
        x = int(np.clip(round(center_x * width / source_width), 0, width - 1))
        cv2.line(canvas, (x, 0), (x, height), (180, 0, 255), 1, cv2.LINE_AA)


def steering_marker_x(width, config, steering_angle):
    """Return marker x as a function of actual servo angle/direction."""
    angle = _finite_number(steering_angle)
    center = _finite_number(getattr(config, "SERVO_CENTER", 95))
    minimum = _finite_number(getattr(config, "MIN_SERVO_ANGLE", 55))
    maximum = _finite_number(getattr(config, "MAX_SERVO_ANGLE", 125))
    if angle is None or center is None or minimum is None or maximum is None or not minimum < center < maximum:
        return None
    direction = str(getattr(config, "SERVO_DIRECTION", "ltr")).strip().lower()
    servo_sign = -1.0 if direction == "rtl" else 1.0
    physical_delta = (angle - center) * servo_sign
    if physical_delta >= 0:
        available = (center - minimum) if direction == "rtl" else (maximum - center)
    else:
        available = (maximum - center) if direction == "rtl" else (center - minimum)
    if available <= 0:
        return None
    ratio = float(np.clip(physical_delta / available, -1.0, 1.0))
    if width <= 1:
        return 0
    # Keep the visual pointer on an inset steering rail, never against the frame edge.
    rail_center = (width - 1) / 2.0
    rail_half_span = (width - 1) * 0.22
    lower_bound = (width - 1) * 0.28
    upper_bound = (width - 1) * 0.72
    marker_x = rail_center + ratio * rail_half_span
    return int(round(np.clip(marker_x, lower_bound, upper_bound)))


def _draw_servo_guide(canvas, config, steering_angle):
    angle = _finite_number(steering_angle)
    if angle is None:
        return
    height, width = canvas.shape[:2]
    center = _finite_number(getattr(config, "SERVO_CENTER", 95))
    if center is None:
        return
    marker_x = steering_marker_x(width, config, angle)
    if marker_x is None:
        return
    marker_y = int(height * 0.58)
    center_x = int(round(width / 2.0))
    cv2.line(canvas, (marker_x, marker_y), (marker_x, height - 1), (255, 0, 255), 2, cv2.LINE_AA)
    cv2.line(canvas, (center_x, height - 10), (marker_x, marker_y), (255, 0, 255), 2, cv2.LINE_AA)
    direction_delta = (angle - center) * (-1 if str(getattr(config, "SERVO_DIRECTION", "ltr")).lower() == "rtl" else 1)
    direction_label = "CENTER" if abs(direction_delta) < 0.5 else ("RIGHT" if direction_delta > 0 else "LEFT")
    label = "Applied {:.0f} deg | Center {:.0f} deg | {}".format(angle, center, direction_label)
    font_scale = max(0.35, min(0.65, height / 800.0))
    thickness = max(1, int(round(height / 480.0)))
    (label_width, label_height), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness)
    label_x = int(np.clip(marker_x + 7, 4, max(4, width - label_width - 4)))
    label_y = max(label_height + 4, marker_y - 8)
    cv2.putText(canvas, label, (label_x, label_y), cv2.FONT_HERSHEY_SIMPLEX, font_scale, (255, 0, 255), thickness, cv2.LINE_AA)


def render_lane_debug_overlay(frame, draw_data=None, config=None, steering_angle=None):
    """Return a separate annotated frame; never mutate the camera/perception frame."""
    if frame is None:
        return None
    try:
        if getattr(frame, "size", 0) == 0 or len(frame.shape) < 2:
            return None
    except (AttributeError, TypeError):
        return None

    canvas = frame.copy()
    data = draw_data if isinstance(draw_data, dict) else {}
    kind = data.get("kind")
    if kind == "classical":
        _draw_classical(canvas, data, config)
    elif kind == "blsf":
        _draw_blsf(canvas, data, config)
    elif kind == "ml":
        _draw_ml(canvas, data)
    if config is not None:
        settings = getattr(config, "stream_ui_settings", {})
        selected = settings.get("frame_overlay", {}) if isinstance(settings, dict) else {}
        if selected.get("servo_guide", True) is not False and not data.get("suppress_labels", False):
            _draw_servo_guide(canvas, config, steering_angle)
    return canvas
