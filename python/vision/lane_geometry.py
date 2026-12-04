"""Reusable pure geometry helpers for classical lane-line processing.

Mode-specific camera projection and lane-angle calibration intentionally remain
in City and Race. These helpers only score candidate segments and select the
best representative line from one ROI.
"""

import math

import numpy as np


def extract_line(line):
    """Normalize an OpenCV line segment to exactly four coordinates."""
    coordinates = np.asarray(line).reshape(-1)
    if coordinates.size != 4:
        raise ValueError(
            "Expected a line segment with 4 coordinates, "
            f"got shape {np.asarray(line).shape}"
        )
    return coordinates


def angle_target_score(angle, target_angle, sigma):
    """Return the existing Gaussian-like score for an angle target."""
    diff = abs(angle - target_angle)
    return math.exp(-(diff ** 2) / (2 * sigma ** 2))


def best_midpoint_x(
    lines,
    roi_w,
    roi_h,
    side="",
    *,
    angle_side=None,
    expected_lane_angle=None,
    extract_line_fn=extract_line,
    angle_score_fn=angle_target_score,
):
    """Choose the strongest lane-line segment using the legacy weighted score."""
    if lines is None or len(lines) == 0:
        return None

    roi_w_center = roi_w / 2
    roi_h_bottom = roi_h
    max_length = math.sqrt(math.pow(roi_w, 2) + math.pow(roi_h, 2))

    # The target angle depends on the mode calibration, not on the line.
    # Resolve it once per ROI instead of recalculating camera geometry for
    # every Hough candidate.
    angle_reference = angle_side or side
    if angle_reference in {"left", "right"}:
        target_angle = (
            90
            if expected_lane_angle is None
            else expected_lane_angle(angle_reference)
        )
        angle_sigma = 20
    else:
        target_angle = 90
        angle_sigma = 25

    best_x_mid = None
    best_score = -1

    for line in lines:
        x1, y1, x2, y2 = extract_line_fn(line)

        slope = (y2 - y1) / (x2 - x1 + 1e-9)
        angle = abs(math.degrees(math.atan(slope)))
        length = math.hypot(x2 - x1, y2 - y1)

        x_mid = (x1 + x2) / 2
        y_mid = (y1 + y2) / 2

        norm_length = min(length / max_length, 1)
        norm_y = min(y_mid / roi_h_bottom, 1)

        if side == "right":
            norm_x_side = max(0.0, min(1.0, 1.0 - (x_mid / roi_w)))
        elif side == "left":
            norm_x_side = max(0.0, min(1.0, x_mid / roi_w))
        else:
            norm_x_side = max(
                0.0,
                min(1.0, 1.0 - abs(x_mid - roi_w_center) / roi_w_center),
            )

        angle_score = angle_score_fn(
            angle, target_angle, sigma=angle_sigma
        )

        score = (
            0.25 * norm_length
            + 0.45 * norm_x_side
            + 0.10 * norm_y
            + 0.20 * angle_score
        )

        if score > best_score:
            best_x_mid = x_mid
            best_score = score

    return best_x_mid


def line_index_for_midpoint(lines, midpoint, *, extract_line_fn=extract_line):
    """Return the line whose horizontal midpoint is closest to the target."""
    if lines is None or midpoint is None:
        return None

    best_index, best_distance = None, float("inf")
    for index, line in enumerate(lines):
        x1, _y1, x2, _y2 = extract_line_fn(line)
        distance = abs(float((x1 + x2) * 0.5) - float(midpoint))
        if distance < best_distance:
            best_index, best_distance = index, distance
    return best_index
