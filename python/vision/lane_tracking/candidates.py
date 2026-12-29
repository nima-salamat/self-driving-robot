"""Lane segment extraction, Hall updates, scoring, and candidate ranking."""
import math

import numpy as np


class LaneCandidateMixin:
    @staticmethod
    def _angle_delta(a, b):
        return abs(float(a) - float(b))

    @staticmethod
    def _roi_tuple(roi):
        values = tuple(int(round(float(value))) for value in roi)
        if len(values) != 4:
            raise ValueError("ROI must be (left, top, right, bottom)")
        left, top, right, bottom = values
        if right <= left or bottom <= top:
            raise ValueError("ROI must have positive width and height")
        return left, top, right, bottom

    def _candidates(self, lines, roi, frame_width, y_ref, preferred_index=None):
        left, top, right, bottom = roi
        roi_height = max(1.0, float(bottom - top))
        raw_source = [] if lines is None else list(lines)

        # Hough output is not ordered by lane relevance. Select a bounded set
        # of useful long segments before running Hall matching, while always
        # retaining the detector's preferred candidate when it supplied one.
        if len(raw_source) > self.max_candidates:
            ranked_source = []
            for index, line in enumerate(raw_source):
                try:
                    values = np.asarray(line, dtype=np.float64).reshape(-1)
                    if values.size < 4 or not np.isfinite(values[:4]).all():
                        continue
                    x1, y1, x2, y2 = map(float, values[:4])
                    if abs(y2 - y1) < 2.0:
                        continue
                    length = math.hypot(x2 - x1, y2 - y1)
                except (TypeError, ValueError, OverflowError):
                    continue
                ranked_source.append((length, index))
            ranked_source.sort(key=lambda item: (-item[0], item[1]))
            chosen = [index for _length, index in ranked_source[:self.max_candidates]]
            if (
                preferred_index is not None
                and 0 <= int(preferred_index) < len(raw_source)
                and int(preferred_index) not in chosen
            ):
                if chosen:
                    chosen[-1] = int(preferred_index)
                else:
                    chosen.append(int(preferred_index))
            source = [(index, raw_source[index]) for index in sorted(set(chosen))]
        else:
            source = list(enumerate(raw_source))

        candidates = []
        for index, line in source:
            try:
                values = np.asarray(line, dtype=np.float64).reshape(-1)
                if values.size < 4 or not np.isfinite(values[:4]).all():
                    continue
                x1, y1, x2, y2 = map(float, values[:4])
            except (TypeError, ValueError, OverflowError):
                continue

            dx, dy = x2 - x1, y2 - y1
            if abs(dy) < 2.0:
                continue
            length = math.hypot(dx, dy)
            if length < max(10.0, roi_height * 0.035):
                continue

            gx1, gx2 = x1 + left, x2 + left
            gy1, gy2 = y1 + top, y2 + top
            slope = dx / dy
            segment_min_y = min(gy1, gy2)
            segment_max_y = max(gy1, gy2)
            y_gap = max(0.0, segment_min_y - y_ref, y_ref - segment_max_y)
            max_y_gap = min(
                roi_height * 0.35,
                max(roi_height * 0.12, length * 0.75),
            )
            if y_gap > max_y_gap:
                continue
            x_ref = gx1 + slope * (y_ref - gy1)
            if (
                not math.isfinite(x_ref)
                or not 0 <= x_ref < frame_width
                or x_ref < left
                or x_ref >= right
            ):
                continue

            y_span = min(1.0, abs(dy) / roi_height)
            length_quality = min(1.0, length / max(1.0, roi_height * 0.60))
            angle = math.degrees(math.atan(slope))
            angle_quality = max(0.0, 1.0 - abs(angle) / 75.0)
            extrapolation_quality = 1.0 - 0.30 * min(
                1.0, y_gap / max(1.0, max_y_gap)
            )
            quality = (
                0.45 * length_quality
                + 0.35 * y_span
                + 0.20 * angle_quality
            ) * extrapolation_quality
            candidates.append({
                "index": int(index),
                "x_px": float(x_ref),
                "slope": float(slope),
                "angle_deg": float(angle),
                "quality": float(max(0.0, min(1.0, quality))),
                "line_global": (
                    float(gx1), float(gy1), float(gx2), float(gy2),
                ),
                "reference_y_px": float(y_ref),
                "roi_top_px": float(top),
                "roi_bottom_px": float(bottom),
            })
        return candidates

    def _hall_update(self, side, candidates, preferred_index, frame_shape):
        """Associate the exact geometry candidates used by the lane tracker.

        Hall and lane ranking must see the same bounded candidate list. Running
        two independent truncation policies can make Hall select a raw Hough
        index that the lane tracker never evaluates, causing identity drops.
        """
        frame_height, frame_width = map(int, frame_shape[:2])
        source = list(candidates or [])
        hall_lines = [item["line_global"] for item in source]

        preferred_local_index = None
        if preferred_index is not None:
            preferred_local_index = next(
                (
                    index for index, item in enumerate(source)
                    if int(item["index"]) == int(preferred_index)
                ),
                None,
            )

        hall = self._hall[side]
        hall.max_missed_frames = self.max_missed_frames
        result = hall.update(
            hall_lines,
            max(1, frame_width),
            max(1, frame_height),
            preferred_index=preferred_local_index,
        )

        def restore_candidate_indices(values):
            restored = []
            for value in values or ():
                try:
                    local_index = int(value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if 0 <= local_index < len(source):
                    restored.append(int(source[local_index]["index"]))
            return restored

        selected_index = None
        selected_id = result.get("selected_track_id")
        if selected_id is not None:
            for item in result.get("candidate_tracks", ()):
                # A newly acquired selected track is present in this frame even
                # though Hall correctly marks it as not matched to prior history.
                if item.get("track_id") == selected_id:
                    local_index = int(item["candidate_index"])
                    if 0 <= local_index < len(source):
                        selected_index = int(source[local_index]["index"])
                    break

        for item in result.get("candidate_tracks", ()):
            local_index = int(item["candidate_index"])
            if 0 <= local_index < len(source):
                item["candidate_index"] = int(source[local_index]["index"])
        for key in (
            "hall_witness_candidate_indices",
            "unmatched_candidate_indices",
        ):
            result[key] = restore_candidate_indices(result.get(key))
        result["selected_candidate_index"] = selected_index
        return result, selected_index

    def _candidate_cost(self, state, candidate, preferred_index,
                        hall_selected_index, frame_width):
        dx = 0.0
        angle_delta = 0.0
        if state.x_px is not None:
            predicted_x = state.x_px + state.velocity_px
            dx = abs(candidate["x_px"] - predicted_x)
            # Each ROI owns its temporal identity and tangent. The other
            # boundary may have a different perspective slope and must never
            # veto a locally valid candidate.
            angle_reference = state.angle_deg
            angle_delta = self._angle_delta(candidate["angle_deg"], angle_reference)
            missed_growth = min(frame_width * 0.12,
                                frame_width * 0.018 * state.missed_frames)
            gate = max(
                frame_width * 0.045,
                min(frame_width * 0.15,
                    frame_width * 0.045 + abs(state.velocity_px) * 0.65),
            ) + missed_growth
            # Lane orientation can change quickly in tight AVIS bends. Position
            # and shared-width gates remain strict; angle is a soft association
            # cue rather than a reason to drop an otherwise local boundary.
            angle_limit = (
                (34.0 if state.missed_frames == 0 else 42.0)
                if self._geometry_mode == "bev"
                else (52.0 if state.missed_frames == 0 else 68.0)
            )
            if dx > gate or angle_delta > angle_limit:
                # Compare against this boundary's own history. Perspective
                # allows a larger tangent change than rectified BEV.
                return None
        position_scale = max(frame_width * 0.06, 1.0)
        position_cost = min(1.5, dx / position_scale)
        angle_cost = min(1.5, angle_delta / 40.0)
        cost = (
            0.52 * position_cost
            + 0.23 * angle_cost
            + 0.25 * (1.0 - candidate["quality"])
        )
        if preferred_index is not None and candidate["index"] == preferred_index:
            cost -= 0.10
        if hall_selected_index is not None and candidate["index"] == hall_selected_index:
            cost -= 0.18
        return float(cost)

    def _ranked(self, side, candidates, preferred_index,
                hall_selected_index, frame_width):
        state = self._sides[side]
        ranked = []
        for candidate in candidates:
            cost = self._candidate_cost(
                state, candidate, preferred_index,
                hall_selected_index, frame_width,
            )
            if cost is not None:
                ranked.append((cost, candidate))
        # A live Hall identity is authoritative among candidates that already
        # passed the boundary track's local position/angle gates. A small score
        # bonus alone lets a brighter shadow or adjacent marking steal the line.
        hall_identity_active = bool(
            state.track_id is not None
            and state.missed_frames <= self.max_missed_frames
            and hall_selected_index is not None
        )
        ranked.sort(key=lambda item: (
            0 if hall_identity_active and item[1]["index"] == hall_selected_index else 1,
            item[0],
            -item[1]["quality"],
            item[1]["index"],
        ))
        return ranked

    def _reacquisition_ranked(self, side, candidates, hall_selected_index,
                              frame_width):
        """Rank fresh ROI candidates after the prior side identity went stale.

        A stale position prediction must not permanently suppress a real line
        that is visibly present in that side's ROI. This fallback is used only
        after the regular temporal gate has rejected every candidate. The
        caller still requires consecutive geometric confirmation before the
        candidate becomes an observed boundary.
        """
        state = self._sides[side]
        if state.x_px is None or state.missed_frames <= 0 or not candidates:
            return []

        # Compare with this side's last known tangent only. In a
        # perspective image the opposite boundary can naturally converge
        # towards the vanishing point at a different angle.
        angle_reference = state.angle_deg

        expected_x = (
            float(state.pending["x_px"])
            if state.pending is not None
            else float(state.x_px + state.velocity_px)
        )
        position_scale = max(frame_width * 0.18, 1.0)
        consistency_scale = max(frame_width * 0.06, 1.0)
        angle_limit = (
            min(58.0, 42.0 + 2.0 * state.missed_frames)
            if self._geometry_mode == "bev"
            else min(78.0, 64.0 + 2.0 * state.missed_frames)
        )
        max_displacement = frame_width * 0.11
        ranked = []
        for candidate in candidates:
            angle_delta = self._angle_delta(
                candidate["angle_deg"], angle_reference
            )
            if angle_delta > angle_limit:
                continue
            displacement = abs(candidate["x_px"] - expected_x)
            # Do not let a stale track jump to an unrelated edge elsewhere
            # in the same ROI. A larger scene-wide change is handled by the
            # explicit full-pair reacquisition state.
            if displacement > max_displacement:
                continue
            consistency_cost = 0.0
            if state.pending is not None:
                consistency_cost = min(
                    1.5,
                    abs(candidate["x_px"] - state.pending["x_px"])
                    / consistency_scale,
                )
            cost = (
                0.34 * min(1.5, displacement / position_scale)
                + 0.22 * min(1.5, angle_delta / max(1.0, angle_limit))
                + 0.28 * (1.0 - candidate["quality"])
                + 0.16 * consistency_cost
            )
            if hall_selected_index is not None and candidate["index"] == hall_selected_index:
                cost -= 0.08
            ranked.append((float(cost), candidate))
        handoff_identity_active = state.handoff_hall_track_id is not None
        ranked.sort(
            key=lambda item: (
                0 if handoff_identity_active and item[1]["index"] == hall_selected_index else 1,
                item[0],
                -item[1]["quality"],
                item[1]["index"],
            )
        )
        return ranked
