"""Lane search-region recovery and side-to-side handoff decisions."""
import math

import numpy as np


class LaneRecoveryMixin:
    def handoff_search_roi(
        self,
        target_side,
        base_roi,
        frame_shape,
        max_expansion_fraction=0.50,
    ):
        """Expand only the target ROI's inner edge until it covers its inherited line.

        A right-side ROI expands leftward; a left-side ROI expands rightward.
        The user's configured ROI remains untouched and expansion is bounded.
        """
        target_side = str(target_side or "").strip().lower()
        if target_side not in self._sides:
            return {
                "valid": False,
                "reason": "invalid_target_side",
                "roi": base_roi,
                "expanded": False,
            }

        frame_height, frame_width = map(int, frame_shape[:2])
        frame_height = max(1, frame_height)
        frame_width = max(1, frame_width)
        box = self._roi_tuple(base_roi)
        left, top, right, bottom = box
        state = self._sides[target_side]
        if state.track_id is None or state.line_global is None or self._lane_width_px is None:
            return {
                "valid": False,
                "reason": "inherited_boundary_unavailable",
                "roi": box,
                "configured_roi": box,
                "expanded": False,
                "expected_x": None,
                "track_id": state.track_id,
            }

        rows = np.linspace(float(top), float(max(top, bottom - 1)), 7)
        sample_x = [
            self._line_x_at(state.line_global, float(row))
            for row in rows
        ]
        if (
            len(sample_x) != len(rows)
            or any(value is None or not math.isfinite(float(value)) for value in sample_x)
            or min(sample_x) < 0.0
            or max(sample_x) >= float(frame_width)
        ):
            return {
                "valid": False,
                "reason": "inherited_boundary_outside_frame",
                "roi": box,
                "configured_roi": box,
                "expanded": False,
                "expected_x": float(state.x_px),
                "track_id": int(state.track_id),
            }

        try:
            expansion_fraction = float(max_expansion_fraction)
        except (TypeError, ValueError, OverflowError):
            expansion_fraction = 0.50
        if not math.isfinite(expansion_fraction):
            expansion_fraction = 0.50
        expansion_fraction = max(0.05, min(0.75, expansion_fraction))
        max_extra = max(1, int(round(frame_width * expansion_fraction)))
        margin = max(4, int(round((right - left) * 0.08)))
        minimum_x = float(min(sample_x))
        maximum_x = float(max(sample_x))

        search_left, search_right = left, right
        if target_side == "right":
            desired_left = int(math.floor(minimum_x - margin))
            lower_limit = max(0, left - max_extra)
            search_left = max(lower_limit, min(left, desired_left))
            contained = search_left <= minimum_x - margin + 1.0
        else:
            desired_right = int(math.ceil(maximum_x + margin)) + 1
            upper_limit = min(frame_width, right + max_extra)
            search_right = min(upper_limit, max(right, desired_right))
            contained = search_right >= maximum_x + margin

        search_roi = (search_left, top, search_right, bottom)
        valid = bool(
            contained
            and search_right > search_left
            and search_left <= minimum_x
            and maximum_x < search_right
        )
        return {
            "valid": valid,
            "reason": "inherited_line_inside_expanded_roi" if valid else "handoff_expansion_limit_reached",
            "roi": search_roi if valid else box,
            "configured_roi": box,
            "expanded": search_roi != box if valid else False,
            "expected_x": float(state.x_px),
            "expected_x_min": minimum_x,
            "expected_x_max": maximum_x,
            "track_id": int(state.track_id),
            "max_expansion_px": int(max_extra),
            "margin_px": int(margin),
        }

    def recovery_rois(
        self, left_roi, right_roi, frame_shape,
        max_expansion_fraction=0.18, geometry_mode=None,
        preserve_lane_width=False,
    ):
        """Return bounded recovery crops justified by the current lane geometry.

        The user's configured ROI is never modified. While one boundary is
        visible, its tangent and the active BEV/perspective width model predict
        the missing boundary. The search crop may expand only by a bounded
        amount and only when every predicted sample remains inside it.

        After both previously tracked boundaries have exceeded the coast window,
        stale geometry is retired and both ROIs become a temporary full-width
        pair reacquisition band. A new pair is then confirmed over consecutive
        frames by update().
        """
        if geometry_mode is not None:
            self.set_geometry_mode(geometry_mode)
        elif self._geometry_mode is None:
            self.set_geometry_mode("perspective")

        frame_height, frame_width = map(int, frame_shape[:2])
        frame_height = max(1, frame_height)
        frame_width = max(1, frame_width)
        self.set_roi_configuration(
            left_roi, right_roi, frame_shape,
            preserve_lane_width=preserve_lane_width,
        )
        boxes = {
            "left": self._roi_tuple(left_roi),
            "right": self._roi_tuple(right_roi),
        }

        previously_learned = (
            self._lane_width_px is not None
            and self._last_lane_center_px is not None
            and all(
                state.track_id is not None
                and state.missed_frames > self.max_missed_frames
                for state in self._sides.values()
            )
        )
        if previously_learned and not self._reacquiring_pair:
            self._reacquiring_pair = True
            self._pair_pending = None

        if self._reacquiring_pair:
            left_box, right_box = boxes["left"], boxes["right"]
            overlap_top = max(left_box[1], right_box[1])
            overlap_bottom = min(left_box[3], right_box[3])
            if overlap_bottom <= overlap_top:
                overlap_top = min(left_box[1], right_box[1])
                overlap_bottom = max(left_box[3], right_box[3])
            pair_roi = (0, overlap_top, frame_width, overlap_bottom)
            return {
                side: {
                    "roi": pair_roi,
                    "configured_roi": boxes[side],
                    "expanded": pair_roi != boxes[side],
                    "expected_x": None,
                    "expected_points": [],
                    "prediction_valid": False,
                    "pair_reacquire": True,
                    "missed_frames": int(self._sides[side].missed_frames),
                    "max_expansion_px": 0,
                    "edge_distances_px": None,
                    "reason": "full_frame_pair_reacquisition",
                    "geometry_mode": self._geometry_mode,
                }
                for side in ("left", "right")
            }

        try:
            expansion_fraction = float(max_expansion_fraction)
        except (TypeError, ValueError, OverflowError):
            expansion_fraction = 0.18
        if not math.isfinite(expansion_fraction):
            expansion_fraction = 0.18
        expansion_fraction = max(0.02, min(0.35, expansion_fraction))

        y_ref = self._reference_row(boxes["left"], boxes["right"])
        results = {}

        for side in ("left", "right"):
            box = boxes[side]
            state = self._sides[side]
            anchor_side = "right" if side == "left" else "left"
            anchor = self._sides[anchor_side]
            base_width = max(1, box[2] - box[0])
            max_extra = min(
                frame_width * expansion_fraction,
                max(base_width * 0.75, frame_width * 0.05),
            )

            sample_y = np.linspace(
                float(box[1]), float(max(box[1], box[3] - 1)), 7
            )

            # Hysteresis: keep the detector in a stable, bounded corridor
            # around a confirmed track. A temporary Hough dropout must not
            # switch immediately to a differently-shaped prediction from the
            # opposite boundary; that is a common source of DETECTED/INFERRED
            # flicker in perspective and on partially occluded lane paint.
            if (
                state.observed
                and state.track_id is not None
                and state.line_global is not None
                and state.pending is None
            ):
                track_x = []
                for y in sample_y:
                    value = self._line_x_at(state.line_global, float(y))
                    if value is not None and math.isfinite(value):
                        track_x.append(
                            float(value + state.velocity_px)
                        )
                if len(track_x) == len(sample_y):
                    hold_margin = max(3.0, base_width * 0.08)
                    desired_left = min(float(box[0]), min(track_x) - hold_margin)
                    desired_right = max(float(box[2]), max(track_x) + hold_margin)
                    search_left = max(
                        0,
                        int(math.floor(max(float(box[0]) - max_extra, desired_left))),
                    )
                    search_right = min(
                        frame_width,
                        int(math.ceil(min(float(box[2]) + max_extra, desired_right))),
                    )
                    search_roi = (
                        search_left, int(box[1]),
                        max(search_left + 1, search_right), int(box[3]),
                    )
                    corridor_inside = (
                        all(0.0 <= x < float(frame_width) for x in track_x)
                        and all(
                            search_roi[0] <= x < search_roi[2]
                            and search_roi[1] <= y < search_roi[3]
                            for x, y in zip(track_x, sample_y)
                        )
                    )
                    if corridor_inside:
                        expanded = search_roi != box
                        results[side] = {
                            "roi": search_roi,
                            "configured_roi": box,
                            "expanded": expanded,
                            "expected_x": float(state.x_px + state.velocity_px),
                            "expected_points": [
                                [float(x), float(y)]
                                for x, y in zip(track_x, sample_y)
                            ],
                            "prediction_valid": True,
                            "pair_reacquire": False,
                            "missed_frames": 0,
                            "max_expansion_px": float(max_extra),
                            "edge_distances_px": {
                                "to_outer_edge_px": (
                                    float(state.x_px - box[0])
                                    if side == "left"
                                    else float((box[2] - 1) - state.x_px)
                                ),
                                "to_inner_edge_px": (
                                    float((box[2] - 1) - state.x_px)
                                    if side == "left"
                                    else float(state.x_px - box[0])
                                ),
                                "outside_left_px": max(
                                    0.0, float(box[0]) - min(track_x)
                                ),
                                "outside_right_px": max(
                                    0.0, max(track_x) - float(box[2] - 1)
                                ),
                            },
                            "reason": (
                                "observed_track_hysteresis"
                                if expanded else "tracking"
                            ),
                            "geometry_mode": self._geometry_mode,
                        }
                        continue

            if state.missed_frames == 0 and state.pending is None:
                results[side] = {
                    "roi": box,
                    "configured_roi": box,
                    "expanded": False,
                    "recheck": False,
                    "expected_x": state.x_px,
                    "expected_points": [],
                    "prediction_valid": True,
                    "pair_reacquire": False,
                    "missed_frames": 0,
                    "max_expansion_px": float(max_extra),
                    "edge_distances_px": None,
                    "reason": "tracking",
                    "geometry_mode": self._geometry_mode,
                }
                continue

            sample_x = []
            expected = None
            missed = int(state.missed_frames)
            # Keep searching around this ROI's own last confirmed line
            # throughout a one-sided dropout. The opposite side's lane-width
            # estimate is reserved for steering inference, never for deciding
            # where this ROI is allowed to look.
            use_own_track_grace = (
                state.track_id is not None
                and state.x_px is not None
                and state.line_global is not None
                and missed > 0
            )
            # If this ROI has never yielded usable geometry, the opposite
            # boundary may provide a bounded fallback search corridor. Once
            # this side has its own track, it always gets first priority.
            has_anchor_prediction = (
                not use_own_track_grace
                and self._lane_width_px is not None
                and anchor.observed
                and anchor.x_px is not None
            )

            if use_own_track_grace:
                slope = 0.0
                if state.line_global is not None:
                    x1, y1, x2, y2 = state.line_global
                    if abs(y2 - y1) > 1e-6:
                        slope = (x2 - x1) / (y2 - y1)
                expected = float(
                    state.x_px + state.velocity_px * missed
                )
                sample_x = [
                    expected + slope * (float(y) - y_ref)
                    for y in sample_y
                ]
            elif has_anchor_prediction:
                for y in sample_y:
                    value = self._boundary_x_from_anchor(
                        anchor_side, side, float(y), y_ref, frame_height,
                        predict_next_frame=True,
                    )
                    if value is not None and math.isfinite(value):
                        sample_x.append(float(value))
                expected = self._boundary_x_from_anchor(
                    anchor_side, side, y_ref, y_ref, frame_height,
                    predict_next_frame=True,
                )
            elif state.track_id is not None and state.x_px is not None:
                slope = 0.0
                if state.line_global is not None:
                    x1, y1, x2, y2 = state.line_global
                    if abs(y2 - y1) > 1e-6:
                        slope = (x2 - x1) / (y2 - y1)
                expected = float(state.x_px + state.velocity_px)
                sample_x = [
                    expected + slope * (float(y) - y_ref)
                    for y in sample_y
                ]

            if (
                expected is None
                or not math.isfinite(float(expected))
                or len(sample_x) != len(sample_y)
            ):
                results[side] = {
                    "roi": box,
                    "configured_roi": box,
                    "expanded": False,
                    "expected_x": None,
                    "expected_points": [],
                    "prediction_valid": False,
                    "pair_reacquire": False,
                    "recheck": bool(state.missed_frames > 0),
                    "missed_frames": int(state.missed_frames),
                    "max_expansion_px": float(max_extra),
                    "edge_distances_px": None,
                    "reason": "no_confirmed_geometric_prediction",
                    "geometry_mode": self._geometry_mode,
                }
                continue

            inside_frame = all(
                0.0 <= x < float(frame_width) for x in sample_x
            )
            # Signed distances from the predicted reference point to the
            # configured ROI's outer and inner vertical edges.
            if side == "left":
                outer_distance = float(expected - box[0])
                inner_distance = float((box[2] - 1) - expected)
            else:
                inner_distance = float(expected - box[0])
                outer_distance = float((box[2] - 1) - expected)
            outside_left = max(0.0, float(box[0]) - min(sample_x))
            outside_right = max(0.0, max(sample_x) - float(box[2] - 1))
            edge_distances = {
                "to_outer_edge_px": outer_distance,
                "to_inner_edge_px": inner_distance,
                "outside_left_px": outside_left,
                "outside_right_px": outside_right,
            }

            prediction_valid = (
                inside_frame
                and outside_left <= max_extra
                and outside_right <= max_extra
            )
            if not prediction_valid:
                results[side] = {
                    "roi": box,
                    "configured_roi": box,
                    "expanded": False,
                    "expected_x": float(expected),
                    "expected_points": [
                        [float(x), float(y)]
                        for x, y in zip(sample_x, sample_y)
                    ],
                    "prediction_valid": False,
                    "pair_reacquire": False,
                    "missed_frames": int(state.missed_frames),
                    "max_expansion_px": float(max_extra),
                    "edge_distances_px": edge_distances,
                    "reason": "predicted_boundary_outside_recovery_limit",
                    "geometry_mode": self._geometry_mode,
                }
                continue

            miss_count = max(1, int(state.missed_frames))
            miss_growth = min(0.12, 0.025 * max(0, miss_count - 1))
            margin = max(
                3.0,
                base_width * (0.08 + miss_growth)
                + min(base_width * 0.20, abs(state.velocity_px) * 0.60),
            )
            desired_left = min(float(box[0]), min(sample_x) - margin)
            desired_right = max(float(box[2]), max(sample_x) + margin)
            search_left = max(
                0,
                int(math.floor(max(float(box[0]) - max_extra, desired_left))),
            )
            search_right = min(
                frame_width,
                int(math.ceil(min(float(box[2]) + max_extra, desired_right))),
            )
            search_roi = (
                search_left, int(box[1]),
                max(search_left + 1, search_right), int(box[3]),
            )
            samples_contained = all(
                search_roi[0] <= x < search_roi[2]
                and search_roi[1] <= y < search_roi[3]
                for x, y in zip(sample_x, sample_y)
            )
            if not samples_contained:
                search_roi = box
                prediction_valid = False
                reason = "predicted_boundary_not_contained"
            else:
                reason = (
                    "independent_track_recovery"
                    if use_own_track_grace
                    else "predicted_track_recovery"
                    if search_roi != box else "prediction_inside_configured_roi"
                )

            results[side] = {
                "roi": search_roi,
                "configured_roi": box,
                "expanded": search_roi != box,
                "expected_x": float(expected),
                "expected_points": [
                    [float(x), float(y)]
                    for x, y in zip(sample_x, sample_y)
                ],
                "prediction_valid": bool(prediction_valid),
                "pair_reacquire": False,
                "recheck": bool(state.missed_frames > 0),
                "missed_frames": int(state.missed_frames),
                "max_expansion_px": float(max_extra),
                "edge_distances_px": edge_distances,
                "reason": reason,
                "geometry_mode": self._geometry_mode,
            }
        return results
