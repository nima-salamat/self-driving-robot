"""Configurable, compact telemetry text for the City/Race Stream frame overlay."""
from __future__ import annotations

import math

import cv2
import numpy as np


DEFAULT_FRAME_OVERLAY = {
    "fps": True,
    "realfps": False,
    "status": True,
    "applied_angle": True,
    "vision_angle": False,
    "servo_center": True,
    "crosswalk": False,
    "sign": False,
    "last_tag": False,
    "error": False,
    "lane_type": False,
    "speed": False,
    "confidence": False,
    "obstacle": False,
    "servo_guide": True,
    "candidate_labels": True,
}
FRAME_OVERLAY_LABELS = {
    "fps": "Processing FPS (1-second rate)",
    "realfps": "Camera FPS",
    "status": "Mode status",
    "applied_angle": "Applied steering output angle",
    "vision_angle": "Vision steering target (diagnostic)",
    "servo_center": "Servo center",
    "crosswalk": "Crosswalk state",
    "sign": "Detected sign",
    "last_tag": "Last seen sign/tag (sticky)",
    "error": "Lane error",
    "lane_type": "Lane detection type",
    "speed": "Commanded speed",
    "confidence": "Perception confidence",
    "obstacle": "Obstacle planner state",
    "servo_guide": "Servo steering guide",
    "candidate_labels": "Lane ROI candidate labels",
}


def _safe_text(value, limit=28):
    text = str(value if value is not None else "N/A")
    return " ".join(text.replace("\r", " ").replace("\n", " ").split())[:limit]


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _format_number(value, decimals=1):
    number = _number(value)
    if number is None:
        return "N/A"
    return f"{number:.{decimals}f}"


def build_frame_telemetry(
    config,
    *,
    processing_fps=None,
    camera_fps=None,
    status=None,
    instant_fps=None,
    real_fps=None,
    applied_angle=None,
    vision_angle=None,
    crosswalk=None,
    sign=None,
    last_tag=None,
    error=None,
    lane_type=None,
    speed=None,
    confidence=None,
    obstacle=None,
    max_line_length=58,
):
    """Return only selected data fields, wrapped into short overlay lines."""
    settings = getattr(config, "stream_ui_settings", {})
    selected = settings.get("frame_overlay", {}) if isinstance(settings, dict) else {}
    enabled = dict(DEFAULT_FRAME_OVERLAY)
    if isinstance(selected, dict):
        enabled.update({
            key: value for key, value in selected.items()
            if key in enabled and isinstance(value, bool)
        })

    # Backward-compatible aliases for older callers. Physical City/Race now
    # pass the one-second processing rate and the camera's measured frame rate.
    if processing_fps is None:
        processing_fps = instant_fps
    if camera_fps is None:
        camera_fps = real_fps

    tokens = []
    if enabled["fps"]:
        tokens.append("FPS:" + _format_number(processing_fps))
    if enabled["realfps"]:
        tokens.append("CameraFPS:" + _format_number(camera_fps))
    if enabled["status"]:
        tokens.append("Status:" + _safe_text(status, 22))
    if enabled["applied_angle"]:
        tokens.append("Steering:" + _format_number(applied_angle))
    if enabled["vision_angle"] and vision_angle is not None:
        tokens.append("VisionTarget:" + _format_number(vision_angle))
    if enabled["servo_center"]:
        tokens.append("Center:" + _format_number(getattr(config, "SERVO_CENTER", 95), 0))
    if enabled["crosswalk"] and crosswalk is not None:
        tokens.append("Crosswalk:" + ("yes" if bool(crosswalk) else "no"))
    if enabled["sign"] and sign not in (None, "", "None"):
        tokens.append("Sign:" + _safe_text(sign, 18))
    if enabled["last_tag"] and last_tag not in (None, "", "None"):
        # This value is intentionally sticky between marker observations. Make
        # that explicit so it is not confused with the ID drawn on this frame.
        tokens.append("LastTag:" + _safe_text(last_tag, 18))
    if enabled["error"]:
        tokens.append("Error:" + _format_number(error))
    if enabled["lane_type"] and lane_type not in (None, ""):
        tokens.append("Lane:" + _safe_text(lane_type, 18))
    if enabled["speed"]:
        tokens.append("Speed:" + _format_number(speed, 0))
    if enabled["confidence"] and isinstance(confidence, dict):
        score = _number(confidence.get("score"))
        if score is not None:
            name = _safe_text(confidence.get("name", ""), 12)
            tokens.append("Conf:" + f"{score:.2f}" + ((" " + name) if name else ""))
    if enabled["obstacle"] and isinstance(obstacle, dict):
        state = _safe_text(obstacle.get("state", "N/A"), 12)
        reason = _safe_text(obstacle.get("reason", ""), 16)
        tokens.append("Obstacle:" + state + ((" " + reason) if reason else ""))

    lines = []
    current = ""
    for token in tokens:
        candidate = token if not current else current + "  |  " + token
        if current and len(candidate) > max(20, int(max_line_length)):
            lines.append(current)
            current = token
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines



def draw_frame_telemetry(frame, lines, *, origin=(10, 20)):
    """Return a frame copy with the configured telemetry lines rendered."""
    if frame is None:
        return None

    display_frame = frame.copy()
    height, width = display_frame.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = 0.3
    thickness = 1
    line_height = 15
    org_x, org_y_start = map(int, origin)

    for index, line in enumerate(lines or ()):
        y_pos = org_y_start + (index * line_height)
        (text_width, text_height), baseline = cv2.getTextSize(
            str(line), font, scale, thickness
        )
        pad = 4
        x1 = max(0, org_x - pad)
        y1 = max(0, y_pos - text_height - pad)
        x2 = min(width, org_x + text_width + pad)
        y2 = min(height, y_pos + baseline + pad)

        roi = display_frame[y1:y2, x1:x2]
        if roi.size > 0:
            blurred = cv2.GaussianBlur(roi, (15, 15), 0)
            lightened = cv2.addWeighted(
                blurred, 0.3, np.full_like(blurred, 255), 0.7, 0
            )
            display_frame[y1:y2, x1:x2] = lightened

        cv2.putText(
            display_frame, str(line), (org_x, y_pos),
            font, scale, (0, 0, 0), thickness,
        )

    return display_frame
