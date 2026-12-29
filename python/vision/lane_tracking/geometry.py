"""Boundary prediction and perception payload geometry."""
import math

import numpy as np


class LaneGeometryMixin:
    @staticmethod
    def _stable_line_from_candidate(candidate, x_ref, angle_deg):
        """Build a temporally filtered full-ROI boundary, not a raw Hough fragment."""
        y_ref = float(candidate.get("reference_y_px", 0.0))
        top = float(candidate.get("roi_top_px", candidate["line_global"][1]))
        bottom = float(candidate.get("roi_bottom_px", candidate["line_global"][3]))
        slope = math.tan(math.radians(float(angle_deg)))
        return (
            float(x_ref + slope * (top - y_ref)),
            float(top),
            float(x_ref + slope * (bottom - y_ref)),
            float(bottom),
        )

    def _boundary_x_from_anchor(self, anchor_side, target_side, y, y_ref,
                                frame_height, predict_next_frame=False):
        """Predict the other boundary in the active BEV/perspective geometry."""
        anchor = self._sides[anchor_side]
        if anchor.x_px is None:
            return None
        width = self._width_at(y, frame_height)
        if width is None:
            return None
        slope = 0.0
        if anchor.line_global is not None:
            x1, y1, x2, y2 = anchor.line_global
            if abs(y2 - y1) > 1e-6:
                slope = (x2 - x1) / (y2 - y1)
        anchor_x = anchor.x_px + slope * (float(y) - float(y_ref))
        if predict_next_frame:
            anchor_x += anchor.velocity_px
        direction = 1.0 if target_side == "right" else -1.0
        return float(anchor_x + direction * width)

    def _inferred_boundary_points(self, side, anchor_side, roi, y_ref,
                                  frame_height, samples=7):
        """Sample inferred boundary points from the learned geometry model."""
        _left, top, _right, bottom = roi
        # ROI bottom is exclusive (NumPy slice semantics); keep samples on
        # the final valid image row rather than one pixel outside the crop.
        rows = np.linspace(float(top), float(max(top, bottom - 1)), max(2, int(samples)))
        points = []
        for y in rows:
            x = self._boundary_x_from_anchor(
                anchor_side, side, float(y), y_ref, frame_height
            )
            if x is None or not math.isfinite(x):
                return []
            points.append([float(x), float(y)])
        return points

    @staticmethod
    def _points_to_line(points):
        if len(points) < 2:
            return None
        return [
            float(points[0][0]), float(points[0][1]),
            float(points[-1][0]), float(points[-1][1]),
        ]

    @staticmethod
    def _predicted_line(state, x_ref, y_ref, roi, fallback_angle=0.0):
        left, top, right, bottom = roi
        angle = fallback_angle if fallback_angle is not None else state.angle_deg
        slope = math.tan(math.radians(float(angle)))
        return [
            float(x_ref + slope * (top - y_ref)), float(top),
            float(x_ref + slope * (bottom - y_ref)), float(bottom),
        ]

    def _side_payload(self, side, roi, y_ref, observed, inferred_x,
                      fallback_angle=0.0, hall_result=None, anchor_side=None,
                      frame_height=None, coast_frames=0):
        state = self._sides[side]
        line = state.line_global if observed else None
        coast_limit = max(0, int(coast_frames))
        if state.pending is not None:
            # Keep the old geometry visible while a returning segment is being
            # confirmed. Otherwise the first pending hit is rendered as INFERRED
            # and the overlay flips precisely during reacquisition.
            coast_limit += max(0, int(self.reacquire_frames) - 1)
        coasting = bool(
            not observed
            and state.track_id is not None
            and state.missed_frames > 0
            and state.missed_frames <= coast_limit
        )
        # Preserve the last confirmed line briefly when Hough misses a frame,
        # including the confirmation interval after the segment returns.
        # Do not replace it with the opposite-side width estimate immediately.
        if coasting:
            inferred_x = None
            anchor_side = None
        x_px = state.x_px if observed else inferred_x
        if x_px is None:
            x_px = state.x_px
        inferred = bool(not observed and inferred_x is not None)
        if observed:
            status = "DETECTED"
        elif state.pending is not None:
            status = "REACQUIRING"
        elif coasting:
            status = "COASTING"
        elif inferred:
            status = "INFERRED"
        elif state.x_px is not None and state.missed_frames <= self.max_missed_frames:
            status = "PREDICTED"
        elif state.x_px is not None:
            status = "LOST"
        else:
            status = "UNINITIALIZED"

        predicted_points = []
        prediction_outside_search = False
        if inferred and anchor_side is not None and frame_height is not None:
            predicted_points = self._inferred_boundary_points(
                side, anchor_side, roi, y_ref, frame_height
            )
            roi_left, roi_top, roi_right, roi_bottom = roi
            points_inside = (
                len(predicted_points) >= 2
                and all(
                    roi_left <= point[0] < roi_right
                    and roi_top <= point[1] < roi_bottom
                    for point in predicted_points
                )
            )
            # Never emit an INFERRED boundary whose displayed/search geometry is
            # outside the actual detector crop. Fall back to the ordinary
            # missing/predicted state and let the caller coast or stop safely.
            if not points_inside:
                prediction_outside_search = True
                inferred = False
                inferred_x = None
                x_px = state.x_px
                status = (
                    "PREDICTED"
                    if state.x_px is not None
                    and state.missed_frames <= self.max_missed_frames
                    else "LOST" if state.x_px is not None else "UNINITIALIZED"
                )
                predicted_points = []
        predicted_line = self._points_to_line(predicted_points)
        if predicted_line is None and x_px is not None and (
            not inferred and state.missed_frames <= self.max_missed_frames
        ):
            predicted_line = self._predicted_line(
                state, x_px, y_ref, roi, state.angle_deg
            )
        roi_left, roi_top, roi_right, roi_bottom = roi
        inside_search_roi = bool(
            x_px is not None
            and roi_left <= x_px < roi_right
            and roi_top <= y_ref < roi_bottom
        )
        roi_edge_distances = (
            {
                "left_px": float(x_px - roi_left),
                "right_px": float((roi_right - 1) - x_px),
            }
            if x_px is not None else None
        )
        hall_result = hall_result or {}
        return {
            "side": side,
            "status": status,
            "observed": bool(observed),
            "coasting": coasting,
            "inferred": inferred,
            "track_id": int(state.track_id) if state.track_id is not None else None,
            "x_px": float(x_px) if x_px is not None else None,
            "line": [float(value) for value in line] if line else None,
            "predicted_line": predicted_line,
            "predicted_points": predicted_points,
            "search_roi": [int(value) for value in roi],
            "inside_search_roi": inside_search_roi,
            "roi_edge_distances_px": roi_edge_distances,
            "inference_valid": bool(inferred),
            "model_prediction_outside_search": bool(prediction_outside_search),
            "expected_x": float(inferred_x) if inferred_x is not None else None,
            "reacquiring_line": (
                self._predicted_line(state, state.pending["x_px"], y_ref, roi,
                                     state.pending["angle_deg"])
                if state.pending is not None else None
            ),
            "missed_frames": int(state.missed_frames),
            "pending_hits": int(state.pending["hits"]) if state.pending else 0,
            "pending_required": int(self.reacquire_frames),
            "raw_hough_count": int(hall_result.get("raw_hough_count", 0)),
            "candidate_count": int(hall_result.get("candidate_count", 0)),
            "ranked_count": int(hall_result.get("ranked_count", 0)),
            "temporal_rejected_count": int(hall_result.get("temporal_rejected_count", 0)),
            "matched_tracks": int(hall_result.get("matched_tracks", 0)),
            "hall_satisfied": bool(hall_result.get("hall_satisfied", True)),
            "hall_deficiency": int(hall_result.get("hall_deficiency", 0)),
            "hall_selected_track_id": hall_result.get("selected_track_id"),
            "hall_selected_candidate_index": hall_result.get("selected_candidate_index"),
            "handoff_hall_track_id": state.handoff_hall_track_id,
            "reacquisition_diagnostics": dict(
                self._reacquisition_diagnostics.get(
                    side, {"attempted": False, "reason": "unavailable"}
                )
            ),
        }
