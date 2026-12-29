"""Lane width modeling and left/right boundary plausibility."""
import math

import numpy as np


class LanePairingMixin:
    def _pair_is_plausible(self, left, right, frame_width, prior_width=None,
                           reference_center_x=None):
        """Validate two independently detected boundaries as one lane.

        BEV rectifies the road plane, so the two boundaries should be close
        to parallel. Perspective views do not have that property: the lines
        can converge or diverge around the vanishing point, so a fixed
        cross-boundary tangent-difference threshold is invalid there.
        """
        width = right["x_px"] - left["x_px"]
        center = (right["x_px"] + left["x_px"]) * 0.5
        if width < frame_width * 0.12 or width > frame_width * 0.72:
            return False, width
        if not frame_width * 0.15 <= center <= frame_width * 0.85:
            return False, width

        if reference_center_x is not None:
            margin = frame_width * 0.10
            if left["x_px"] > reference_center_x + margin:
                return False, width
            if right["x_px"] < reference_center_x - margin:
                return False, width

        if self._geometry_mode == "bev":
            angle_difference = self._angle_delta(
                float(left.get("angle_deg", 0.0)),
                float(right.get("angle_deg", 0.0)),
            )
            if angle_difference > 30.0:
                return False, width

            # In BEV, also reject lines that cross or diverge excessively
            # within their shared visible rows; the road plane should be
            # approximately rectified across the two detected ROIs.
            left_line = left.get("line_global")
            right_line = right.get("line_global")
            if left_line is not None and right_line is not None:
                common_top = max(
                    min(left_line[1], left_line[3]),
                    min(right_line[1], right_line[3]),
                )
                common_bottom = min(
                    max(left_line[1], left_line[3]),
                    max(right_line[1], right_line[3]),
                )
                if common_bottom > common_top:
                    for row in np.linspace(common_top, common_bottom, 3):
                        left_x = self._line_x_at(left_line, float(row))
                        right_x = self._line_x_at(right_line, float(row))
                        if left_x is None or right_x is None:
                            continue
                        if right_x <= left_x or abs((right_x - left_x) - width) > max(
                            frame_width * 0.12, width * 0.35
                        ):
                            return False, width

        # Perspective mode intentionally does not compare the two raw
        # tangents. The measured row-dependent width profile is learned only
        # after both independent tracks have been confirmed.
        if prior_width is not None:
            if self._geometry_mode == "bev":
                tolerance = max(
                    frame_width * 0.035,
                    min(frame_width * 0.10, prior_width * 0.15),
                )
            else:
                tolerance = max(
                    frame_width * 0.06,
                    min(frame_width * 0.22, prior_width * 0.28),
                )
            if abs(width - prior_width) > tolerance:
                return False, width
        return True, width

    @staticmethod
    def _line_x_at(line, y):
        if not line:
            return None
        x1, y1, x2, y2 = map(float, line)
        if abs(y2 - y1) < 1e-6:
            return (x1 + x2) * 0.5
        return x1 + (y - y1) * (x2 - x1) / (y2 - y1)

    @staticmethod
    def _reference_row(left_box, right_box):
        """Return the common look-ahead row used by both lane boundaries."""
        overlap_top = max(left_box[1], right_box[1])
        overlap_bottom = min(left_box[3], right_box[3])
        if overlap_bottom > overlap_top:
            return 0.5 * (overlap_top + overlap_bottom)
        return 0.25 * (
            left_box[1] + left_box[3] + right_box[1] + right_box[3]
        )

    def _width_at(self, y, frame_height):
        if self._lane_width_px is None:
            return None
        if self._geometry_mode == "bev":
            return self._lane_width_px
        profile = self._lane_width_profile
        if not profile:
            # _lane_width_px is measured at the shared reference row. It is a
            # sound fallback when perspective samples do not overlap enough
            # to build a row-dependent profile.
            return self._lane_width_px
        ratio = float(y) / max(1.0, float(frame_height))
        keys = sorted(profile)
        if ratio <= keys[0]:
            return profile[keys[0]]
        if ratio >= keys[-1]:
            return profile[keys[-1]]
        for low, high in zip(keys, keys[1:]):
            if low <= ratio <= high:
                amount = (ratio - low) / (high - low)
                return profile[low] * (1.0 - amount) + profile[high] * amount
        return self._lane_width_px

    def _learn_width_profile(self, frame_height, y_ref):
        left = self._sides["left"].line_global
        right = self._sides["right"].line_global
        if not left or not right:
            return
        if self._geometry_mode == "bev":
            # The road plane is rectified: lane separation is one BEV-space
            # distance, not a perspective-dependent function of image row.
            self._lane_width_profile = None
            return

        profile = dict(self._lane_width_profile or {})
        common_top = max(min(left[1], left[3]), min(right[1], right[3]))
        common_bottom = min(max(left[1], left[3]), max(right[1], right[3]))
        if common_bottom <= common_top:
            return
        for offset in (-0.12, 0.0, 0.12):
            y = min(common_bottom, max(common_top, y_ref + offset * frame_height))
            lx, rx = self._line_x_at(left, y), self._line_x_at(right, y)
            if lx is None or rx is None:
                continue
            width = rx - lx
            if width <= 0:
                continue
            key = y / max(1.0, float(frame_height))
            profile[key] = (
                width if key not in profile
                else 0.85 * profile[key] + 0.15 * width
            )
        if len(profile) >= 2:
            self._lane_width_profile = profile

    def _initial_pair(self, left_ranked, right_ranked, frame_width, reference_center_x):
        best = None
        for left_cost, left in left_ranked[:32]:
            for right_cost, right in right_ranked[:32]:
                valid, width = self._pair_is_plausible(
                    left, right, frame_width, prior_width=None,
                    reference_center_x=reference_center_x,
                )
                if not valid:
                    continue
                angle_penalty = min(
                    1.0,
                    self._angle_delta(left["angle_deg"], right["angle_deg"]) / 80.0,
                )
                center_penalty = abs(
                    0.5 * (left["x_px"] + right["x_px"]) - reference_center_x
                ) / max(1.0, frame_width)
                score = left_cost + right_cost + 0.08 * angle_penalty + 0.20 * center_penalty
                if best is None or score < best[0]:
                    best = (score, left, right, width)
        return best

    def _best_pair(self, left_ranked, right_ranked, frame_width, reference_center_x):
        best = None
        prior = self._lane_width_px
        for left_cost, left in left_ranked[:32]:
            for right_cost, right in right_ranked[:32]:
                valid, width = self._pair_is_plausible(
                    left, right, frame_width, prior_width=prior,
                    reference_center_x=reference_center_x,
                )
                if not valid:
                    continue
                tolerance = max(
                    frame_width * 0.045,
                    min(frame_width * 0.12, prior * 0.18),
                )
                width_cost = abs(width - prior) / max(1.0, tolerance)
                center_penalty = abs(
                    0.5 * (left["x_px"] + right["x_px"]) - reference_center_x
                ) / max(1.0, frame_width)
                score = left_cost + right_cost + 0.28 * width_cost + 0.20 * center_penalty
                if best is None or score < best[0]:
                    best = (score, left, right, width)
        return best

    def _confirm_pair_reacquisition(self, pair, frame_width):
        """Require a stable lane pair before replacing a completely lost model."""
        _score, left, right, width = pair
        current = {
            "left_x": float(left["x_px"]),
            "right_x": float(right["x_px"]),
            "width": float(width),
            "left_angle": float(left["angle_deg"]),
            "right_angle": float(right["angle_deg"]),
            "hits": 1,
        }
        previous = self._pair_pending
        if previous is not None:
            position_tolerance = max(frame_width * 0.035, previous["width"] * 0.10)
            width_tolerance = max(frame_width * 0.025, previous["width"] * 0.08)
            consistent = (
                abs(current["left_x"] - previous["left_x"]) <= position_tolerance
                and abs(current["right_x"] - previous["right_x"]) <= position_tolerance
                and abs(current["width"] - previous["width"]) <= width_tolerance
                and self._angle_delta(current["left_angle"], previous["left_angle"]) <= 18.0
                and self._angle_delta(current["right_angle"], previous["right_angle"]) <= 18.0
            )
            if consistent:
                current["hits"] = previous["hits"] + 1

        self._pair_pending = current
        return current["hits"] >= self.reacquire_frames
