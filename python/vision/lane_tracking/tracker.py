"""Joint temporal tracking of the left and right lane boundaries.

The per-ROI Hall matcher maintains segment identities. This tracker adds a
shared lane-width model, temporal prediction, side-aware geometric gates, and
confirmed reacquisition.
"""
from __future__ import annotations

import copy
import math

import numpy as np

from vision.hall_line_tracking import HallLineTracker
from vision.lane_tracking.candidates import LaneCandidateMixin
from vision.lane_tracking.geometry import LaneGeometryMixin
from vision.lane_tracking.pairing import LanePairingMixin
from vision.lane_tracking.recovery import LaneRecoveryMixin
from vision.lane_tracking.state import BoundaryState


class LaneBoundaryTracker(
    LaneCandidateMixin, LanePairingMixin, LaneGeometryMixin, LaneRecoveryMixin
):
    """Track a lane as a pair of boundaries rather than unrelated line picks.

    Coordinates are measured in the full camera frame at a common look-ahead
    row. The learned boundary separation is retained while either side is
    occluded. A returning boundary must satisfy the lane-width gate; by default
    one valid Hough segment is sufficient to restore the observation.
    """

    def __init__(self, max_missed_frames=4, reacquire_frames=3, max_candidates=32):
        self.max_missed_frames = max(1, int(max_missed_frames))
        self.reacquire_frames = max(1, int(reacquire_frames))
        self.max_candidates = max(8, int(max_candidates))
        self._sides = {"left": BoundaryState(), "right": BoundaryState()}
        self._hall = {
            side: HallLineTracker(
                max_missed_frames=self.max_missed_frames,
                max_candidates=self.max_candidates,
            )
            for side in ("left", "right")
        }
        self._next_track_id = 1
        self._lane_width_px = None
        self._lane_width_profile = None
        self._geometry_mode = None
        self._roi_signature = None
        self._last_lane_center_px = None
        self._last_lane_center_velocity_px = 0.0
        self._frame_index = 0
        self._reacquiring_pair = False
        self._pair_pending = None
        self._reacquisition_diagnostics = {
            side: {"attempted": False, "reason": "not_started"}
            for side in ("left", "right")
        }

    def _clear_lane_model(self):
        """Clear stale geometry while preserving the active ROI and transform mode."""
        for state in self._sides.values():
            state.track_id = None
            state.x_px = None
            state.velocity_px = 0.0
            state.angle_deg = 0.0
            state.line_global = None
            state.reference_y_px = None
            state.missed_frames = 0
            state.age = 0
            state.pending = None
            state.observed = False
            state.handoff_hall_track_id = None
        for tracker in self._hall.values():
            tracker.reset()
        self._next_track_id = 1
        self._lane_width_px = None
        self._lane_width_profile = None
        self._last_lane_center_px = None
        self._last_lane_center_velocity_px = 0.0

    def reset(self):
        """Forget lane geometry, ROI identity, and all temporal associations."""
        self._clear_lane_model()
        self._roi_signature = None
        self._frame_index = 0
        self._reacquiring_pair = False
        self._pair_pending = None

    def set_geometry_mode(self, mode):
        """Reset stale lane state when switching between BEV and perspective."""
        value = str(mode or "perspective").strip().lower()
        normalized = "bev" if value in {
            "bev", "birdseye", "bird's-eye", "birdseyeview"
        } else "perspective"
        if self._geometry_mode is not None and self._geometry_mode != normalized:
            self.reset()
        self._geometry_mode = normalized
        return normalized

    def set_roi_configuration(
        self, left_roi, right_roi, frame_shape, preserve_lane_width=False
    ):
        """Invalidate ROI-specific tracks while optionally retaining calibrated width."""
        height, width = map(int, frame_shape[:2])
        signature = (
            self._roi_tuple(left_roi),
            self._roi_tuple(right_roi),
            width,
            height,
        )
        if self._roi_signature is not None and signature != self._roi_signature:
            geometry_mode = self._geometry_mode
            lane_width = self._lane_width_px if preserve_lane_width else None
            lane_width_profile = (
                copy.deepcopy(self._lane_width_profile)
                if preserve_lane_width else None
            )
            self.reset()
            self._geometry_mode = geometry_mode
            if lane_width is not None and math.isfinite(float(lane_width)) and lane_width > 0:
                self._lane_width_px = float(lane_width)
                self._lane_width_profile = lane_width_profile
        self._roi_signature = signature
        return signature

    def handoff_side(self, source_side, target_side, expected_track_id=None):
        """Move one confirmed physical boundary track to the opposite ROI owner.

        The learned lane-width model is deliberately preserved. That lets the
        target ROI infer the other boundary while the source ROI is disabled.
        """
        source_side = str(source_side or "").strip().lower()
        target_side = str(target_side or "").strip().lower()
        if source_side not in self._sides or target_side not in self._sides:
            return {"ok": False, "reason": "invalid_side"}
        if source_side == target_side:
            return {"ok": False, "reason": "source_and_target_are_identical"}

        source = self._sides[source_side]
        if source.track_id is None or source.x_px is None or source.line_global is None:
            return {"ok": False, "reason": "source_boundary_has_no_confirmed_track"}
        if expected_track_id is not None:
            try:
                expected_track_id = int(expected_track_id)
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "reason": "expected_boundary_track_id_invalid"}
            if int(source.track_id) != expected_track_id:
                return {
                    "ok": False,
                    "reason": "source_boundary_identity_mismatch",
                    "track_id": int(source.track_id),
                    "expected_track_id": expected_track_id,
                }
        if self._lane_width_px is None or not math.isfinite(float(self._lane_width_px)):
            return {"ok": False, "reason": "lane_width_model_unavailable"}
        source_hall = self._hall[source_side]
        hall_track_id = source_hall._selected_track_id
        if hall_track_id is None or hall_track_id not in source_hall._tracks:
            return {"ok": False, "reason": "source_hall_identity_unavailable"}

        inherited_state = copy.deepcopy(source)
        # A source-side Hall match is only a hypothesis in the destination ROI.
        # Confirm it in the destination crop, and require the same Hall ID.
        inherited_state.observed = False
        inherited_state.missed_frames = max(1, int(inherited_state.missed_frames))
        inherited_state.pending = None
        inherited_state.handoff_hall_track_id = int(hall_track_id)
        inherited_hall = copy.deepcopy(source_hall)
        self._sides[target_side] = inherited_state
        self._hall[target_side] = inherited_hall

        self._sides[source_side] = BoundaryState()
        self._hall[source_side].reset()
        self._reacquiring_pair = False
        self._pair_pending = None
        self._reacquisition_diagnostics = {
            side: {"attempted": False, "reason": "hall_handoff"}
            for side in ("left", "right")
        }
        return {
            "ok": True,
            "source_side": source_side,
            "target_side": target_side,
            "track_id": int(inherited_state.track_id),
            "hall_track_id": int(hall_track_id),
            "x_px": float(inherited_state.x_px),
            "lane_width_px": float(self._lane_width_px),
            "confirmation_frames_required": int(self.reacquire_frames),
        }

    def _apply(self, side, candidate):
        state = self._sides[side]
        if state.x_px is None:
            state.track_id = self._next_track_id
            self._next_track_id += 1
            state.x_px = candidate["x_px"]
            state.velocity_px = 0.0
            state.angle_deg = candidate["angle_deg"]
            state.line_global = self._stable_line_from_candidate(
                candidate, state.x_px, state.angle_deg
            )
            state.reference_y_px = float(candidate["reference_y_px"])
            state.age = 1
            state.missed_frames = 0
            state.pending = None
            state.observed = True
            return "ACQUIRED"

        if state.missed_frames > 0:
            return "PENDING"

        predicted = state.x_px + state.velocity_px
        innovation = candidate["x_px"] - predicted
        # Smooth the reference position and tangent independently. Raw
        # Hough fragments move a few pixels between frames; replacing the whole
        # line with each fragment makes the overlay and inferred counterpart
        # oscillate even when the physical lane marking is stationary.
        state.x_px = predicted + 0.35 * innovation
        state.velocity_px = 0.75 * state.velocity_px + 0.25 * innovation
        angle_delta = candidate["angle_deg"] - state.angle_deg
        state.angle_deg += 0.25 * angle_delta
        state.line_global = self._stable_line_from_candidate(
            candidate, state.x_px, state.angle_deg
        )
        state.reference_y_px = float(candidate["reference_y_px"])
        state.age += 1
        state.missed_frames = 0
        state.pending = None
        state.observed = True
        return "TRACKING"

    def _confirm_reacquisition(self, side, candidate, expected_x, pair_tolerance):
        state = self._sides[side]
        pending = state.pending
        consistency_tolerance = max(pair_tolerance * 0.55, 2.0)
        if pending is None:
            state.pending = {
                "x_px": candidate["x_px"],
                "angle_deg": candidate["angle_deg"],
                "expected_x": expected_x,
                "hits": 1,
                "missed_frames": 0,
            }
            pending = state.pending
        else:
            expected_shift = expected_x - pending["expected_x"]
            predicted_pending_x = pending["x_px"] + expected_shift
            position_ok = (
                abs(candidate["x_px"] - predicted_pending_x)
                <= consistency_tolerance
            )
            angle_ok = (
                self._angle_delta(candidate["angle_deg"], pending["angle_deg"])
                <= 18.0
            )
            if position_ok and angle_ok:
                pending["hits"] += 1
                pending["x_px"] = candidate["x_px"]
                pending["angle_deg"] = candidate["angle_deg"]
                pending["expected_x"] = expected_x
                pending["missed_frames"] = 0
            else:
                state.pending = {
                    "x_px": candidate["x_px"],
                    "angle_deg": candidate["angle_deg"],
                    "expected_x": expected_x,
                    "hits": 1,
                    "missed_frames": 0,
                }
                pending = state.pending

        if pending["hits"] < self.reacquire_frames:
            return False

        # Keep the identity while a known side is coasting. Allocate a new ID
        # only when this side has never had a confirmed track.
        if state.track_id is None:
            state.track_id = self._next_track_id
            self._next_track_id += 1
        state.x_px = candidate["x_px"]
        state.velocity_px = 0.0
        state.angle_deg = candidate["angle_deg"]
        state.line_global = self._stable_line_from_candidate(
            candidate, state.x_px, state.angle_deg
        )
        state.reference_y_px = float(candidate["reference_y_px"])
        state.age = 1
        state.missed_frames = 0
        state.pending = None
        state.observed = True
        return True

    def _miss(self, side, preserve_pending=False):
        state = self._sides[side]
        state.observed = False
        state.missed_frames += 1
        state.age += 1
        state.velocity_px *= 0.86
        if state.pending is not None:
            # For a never-confirmed track, keep the hypothesis only when this
            # ROI still produced a candidate in the current frame. A blank ROI
            # must break the consecutive-hit startup confirmation.
            if state.track_id is None and not preserve_pending:
                state.pending = None
            else:
                state.pending["missed_frames"] = (
                    int(state.pending.get("missed_frames", 0)) + 1
                )
                if state.pending["missed_frames"] > max(1, self.reacquire_frames):
                    state.pending = None

    def _mark_observed(self, side, candidate):
        status = self._apply(side, candidate)
        return status != "PENDING"

    def _accept_pair(self, left, right, frame_width):
        left_state = self._sides["left"]
        right_state = self._sides["right"]
        prior = self._lane_width_px
        tolerance = max(
            frame_width * 0.045,
            min(frame_width * 0.12, (prior or (right["x_px"] - left["x_px"])) * 0.18),
        )
        left_ok = self._mark_observed("left", left)
        right_ok = self._mark_observed("right", right)
        expected_left = right["x_px"] - (prior or (right["x_px"] - left["x_px"]))
        expected_right = left["x_px"] + (prior or (right["x_px"] - left["x_px"]))
        if not left_ok:
            self._confirm_reacquisition("left", left, expected_left, tolerance)
        if not right_ok:
            self._confirm_reacquisition("right", right, expected_right, tolerance)
        left_visible = left_state.observed
        right_visible = right_state.observed
        return left_visible, right_visible

    def _attempt_side_reacquisition(self, side, ranked, frame_width,
                                    confirm_new_track=False):
        """Update one ROI using only candidates and history from that ROI."""
        state = self._sides[side]
        diagnostics = {
            "attempted": bool(ranked),
            "route": "independent_roi",
            "candidate_count": len(ranked),
            "missed_frames": int(state.missed_frames),
            "pending_hits": int(state.pending["hits"]) if state.pending else 0,
        }
        self._reacquisition_diagnostics[side] = diagnostics
        if not ranked:
            diagnostics["reason"] = "no_ranked_local_candidate"
            return False

        candidate = ranked[0][1]
        diagnostics["selected_candidate"] = {
            "index": int(candidate["index"]),
            "x_px": float(candidate["x_px"]),
            "angle_deg": float(candidate["angle_deg"]),
            "quality": float(candidate["quality"]),
        }

        if state.x_px is None:
            if confirm_new_track:
                confirmed = self._confirm_reacquisition(
                    side, candidate, candidate["x_px"],
                    max(frame_width * 0.03, 2.0),
                )
            else:
                confirmed = self._mark_observed(side, candidate)
            diagnostics["reason"] = (
                "new_track_confirmed" if confirmed
                else "new_track_pending_confirmation"
            )
        elif state.missed_frames > 0:
            # The prediction and confirmation are based on this side's own
            # last confirmed position and velocity, not the other ROI's lane
            # width or line angle.
            expected_x = float(state.x_px + state.velocity_px)
            missed = max(1, int(state.missed_frames))
            max_local_shift = frame_width * (
                0.085 if self._geometry_mode == "bev" else 0.10
            )
            local_shift = abs(float(candidate["x_px"]) - expected_x)
            if local_shift > max_local_shift:
                diagnostics.update({
                    "reason": "candidate_exceeds_local_track_displacement",
                    "expected_x_px": expected_x,
                    "local_displacement_px": float(local_shift),
                    "max_local_displacement_px": float(max_local_shift),
                })
                return False
            tolerance = min(
                frame_width * 0.08,
                max(frame_width * 0.03, frame_width * (0.035 + 0.004 * missed)),
            )
            diagnostics.update({
                "expected_x_px": expected_x,
                "confirmation_tolerance_px": float(tolerance),
            })
            confirmed = self._confirm_reacquisition(
                side, candidate, expected_x, tolerance
            )
            diagnostics["reason"] = (
                "independent_track_reacquired"
                if confirmed else "independent_track_pending_confirmation"
            )
        else:
            confirmed = self._mark_observed(side, candidate)
            diagnostics["reason"] = "tracked" if confirmed else "pending"
        diagnostics["pending_hits"] = (
            int(state.pending["hits"]) if state.pending else 0
        )
        return bool(confirmed)

    def update(
        self,
        left_lines,
        right_lines,
        frame_shape,
        left_roi,
        right_roi,
        reference_center_x=None,
        left_preferred_index=None,
        right_preferred_index=None,
        geometry_mode=None,
        left_prediction_valid=True,
        right_prediction_valid=True,
        enable_full_pair_reacquisition=False,
        max_inferred_frames=None,
        coast_frames=0,
    ):
        """Update the joint lane model using two full-frame ROI definitions."""
        if geometry_mode is not None:
            self.set_geometry_mode(geometry_mode)
        elif self._geometry_mode is None:
            self.set_geometry_mode("perspective")
        frame_height, frame_width = map(int, frame_shape[:2])
        frame_width = max(1, frame_width)
        frame_height = max(1, frame_height)
        left_box = self._roi_tuple(left_roi)
        right_box = self._roi_tuple(right_roi)
        y_ref = self._reference_row(left_box, right_box)
        # Handoff ROIs may use different vertical bounds from the normal lane
        # ROIs. Keep each boundary's x/velocity reference at the current shared
        # look-ahead row so a valid transferred line is not rejected simply
        # because the active ROI changed the projection row.
        for state in self._sides.values():
            if (
                state.track_id is None
                or state.x_px is None
                or state.line_global is None
            ):
                continue
            projected_x = self._line_x_at(state.line_global, y_ref)
            if projected_x is not None and math.isfinite(float(projected_x)):
                state.x_px = float(projected_x)
                state.reference_y_px = float(y_ref)
        if (
            enable_full_pair_reacquisition
            and self._lane_width_px is not None
            and all(
                state.track_id is not None
                and state.missed_frames > self.max_missed_frames
                for state in self._sides.values()
            )
            and not self._reacquiring_pair
        ):
            self._reacquiring_pair = True
            self._pair_pending = None
        if self._reacquiring_pair and self._lane_width_px is not None:
            # Both old boundaries have expired. Do not keep gating new lines
            # against their stale IDs, width, tangent, or lane-centre velocity.
            self._clear_lane_model()

        reference_x = (
            float(reference_center_x)
            if reference_center_x is not None
            else frame_width * 0.5
        )

        self._reacquisition_diagnostics = {
            side: {"attempted": False, "reason": "not_needed_this_frame"}
            for side in ("left", "right")
        }
        self._frame_index += 1
        left_candidates = self._candidates(
            left_lines, left_box, frame_width, y_ref, left_preferred_index
        )
        right_candidates = self._candidates(
            right_lines, right_box, frame_width, y_ref, right_preferred_index
        )
        left_hall, left_hall_selected = self._hall_update(
            "left", left_candidates, left_preferred_index, frame_shape
        )
        right_hall, right_hall_selected = self._hall_update(
            "right", right_candidates, right_preferred_index, frame_shape
        )
        left_hall["raw_hough_count"] = 0 if left_lines is None else len(left_lines)
        right_hall["raw_hough_count"] = 0 if right_lines is None else len(right_lines)
        left_hall["candidate_count"] = len(left_candidates)
        right_hall["candidate_count"] = len(right_candidates)
        left_ranked = self._ranked(
            "left", left_candidates, left_preferred_index,
            left_hall_selected, frame_width,
        )
        right_ranked = self._ranked(
            "right", right_candidates, right_preferred_index,
            right_hall_selected, frame_width,
        )
        if (
            not left_ranked and left_candidates
            and self._sides["left"].missed_frames > 0
        ):
            left_ranked = self._reacquisition_ranked(
                "left", left_candidates, left_hall_selected, frame_width
            )
        if (
            not right_ranked and right_candidates
            and self._sides["right"].missed_frames > 0
        ):
            right_ranked = self._reacquisition_ranked(
                "right", right_candidates, right_hall_selected, frame_width
            )

        handoff_hall_blocked = {}
        for side, hall_result, hall_selected_index in (
            ("left", left_hall, left_hall_selected),
            ("right", right_hall, right_hall_selected),
        ):
            state = self._sides[side]
            expected_hall_id = state.handoff_hall_track_id
            if expected_hall_id is None:
                continue
            ranked_candidates = left_ranked if side == "left" else right_ranked
            lane_selected_hall_candidate = bool(
                ranked_candidates
                and ranked_candidates[0][1]["index"] == hall_selected_index
            )
            identity_matched = (
                hall_result.get("selected_track_id") == expected_hall_id
                and hall_selected_index is not None
                and lane_selected_hall_candidate
            )
            if not identity_matched:
                if side == "left":
                    left_ranked = []
                else:
                    right_ranked = []
                handoff_hall_blocked[side] = {
                    "attempted": True,
                    "route": "hall_handoff",
                    "reason": "transferred_hall_identity_not_matched",
                    "expected_hall_track_id": int(expected_hall_id),
                    "selected_hall_track_id": hall_result.get("selected_track_id"),
                    "selected_candidate_index": hall_selected_index,
                }

        left_hall["ranked_count"] = len(left_ranked)
        right_hall["ranked_count"] = len(right_ranked)
        left_hall["temporal_rejected_count"] = max(
            0, len(left_candidates) - len(left_ranked)
        )
        right_hall["temporal_rejected_count"] = max(
            0, len(right_candidates) - len(right_ranked)
        )

        left_observed = False
        right_observed = False
        inferred_side = None
        reacquired = False
        rejected_left = len(left_candidates)
        rejected_right = len(right_candidates)

        if self._reacquiring_pair:
            # When both tracks are gone, the search ROIs temporarily overlap
            # the full lane band. At that point left/right identities must be
            # assigned as a pair because both inputs contain the same scene.
            pair = self._initial_pair(
                left_ranked, right_ranked, frame_width, reference_x
            )
            if pair is not None and self._confirm_pair_reacquisition(
                pair, frame_width
            ):
                _score, left, right, _width = pair
                left_observed, right_observed = self._accept_pair(
                    left, right, frame_width
                )
                self._reacquiring_pair = False
                self._pair_pending = None
                reacquired = True
                rejected_left = max(0, len(left_candidates) - 1)
                rejected_right = max(0, len(right_candidates) - 1)
                for side, candidate, observed, count in (
                    ("left", left, left_observed, len(left_candidates)),
                    ("right", right, right_observed, len(right_candidates)),
                ):
                    state = self._sides[side]
                    self._reacquisition_diagnostics[side] = {
                        "attempted": True,
                        "route": "full_pair_reacquisition",
                        "reason": (
                            "confirmed_by_full_pair"
                            if observed else "full_pair_pending_confirmation"
                        ),
                        "candidate_count": int(count),
                        "selected_candidate": {
                            "index": int(candidate["index"]),
                            "x_px": float(candidate["x_px"]),
                            "angle_deg": float(candidate["angle_deg"]),
                            "quality": float(candidate["quality"]),
                        },
                        "pending_hits": (
                            int(state.pending["hits"]) if state.pending else 0
                        ),
                    }
            else:
                if pair is None:
                    self._pair_pending = None
                for side in ("left", "right"):
                    self._reacquisition_diagnostics[side] = {
                        "attempted": True,
                        "route": "full_pair_reacquisition",
                        "reason": "no_geometrically_valid_pair",
                    }
        else:
            # The two crops are tracked independently. Finding one boundary
            # does not trigger a search for a similarly angled/offset segment
            # in the other crop; each side must produce its own Hough candidate
            # and pass only its own temporal identity checks.
            before_left_missed = self._sides["left"].missed_frames
            before_right_missed = self._sides["right"].missed_frames
            left_observed = self._attempt_side_reacquisition(
                "left", left_ranked, frame_width,
                confirm_new_track=bool(enable_full_pair_reacquisition),
            )
            right_observed = self._attempt_side_reacquisition(
                "right", right_ranked, frame_width,
                confirm_new_track=bool(enable_full_pair_reacquisition),
            )
            reacquired = (
                (before_left_missed > 0 and left_observed)
                or (before_right_missed > 0 and right_observed)
            )
            rejected_left = max(0, len(left_candidates) - (1 if left_observed else 0))
            rejected_right = max(0, len(right_candidates) - (1 if right_observed else 0))

        # Preserve the specific Hall mismatch reason after the helper records
        # its generic "no ranked candidate" diagnostic.
        for side, details in handoff_hall_blocked.items():
            self._reacquisition_diagnostics[side] = details

        for side, observed, ranked in (
            ("left", left_observed, left_ranked),
            ("right", right_observed, right_ranked),
        ):
            if not observed:
                self._miss(side, preserve_pending=bool(ranked))
        if left_observed:
            self._sides["left"].observed = True
            self._sides["left"].handoff_hall_track_id = None
        if right_observed:
            self._sides["right"].observed = True
            self._sides["right"].handoff_hall_track_id = None

        pair_geometry_valid = False
        pair_geometry_anchor_side = None
        measured_pair_width = None
        if left_observed and right_observed:
            left_state = self._sides["left"]
            right_state = self._sides["right"]
            left_geometry = {
                "x_px": float(left_state.x_px),
                "angle_deg": float(left_state.angle_deg),
                "line_global": left_state.line_global,
            }
            right_geometry = {
                "x_px": float(right_state.x_px),
                "angle_deg": float(right_state.angle_deg),
                "line_global": right_state.line_global,
            }
            pair_geometry_valid, measured_pair_width = self._pair_is_plausible(
                left_geometry, right_geometry, frame_width,
                prior_width=None, reference_center_x=reference_x,
            )
            left_x = left_state.x_px
            right_x = right_state.x_px
            measured_width = (
                float(measured_pair_width)
                if measured_pair_width is not None
                else float(right_x - left_x)
            )
            if pair_geometry_valid and measured_width > frame_width * 0.12:
                if self._lane_width_px is None:
                    self._lane_width_px = measured_width
                elif reacquired:
                    previous_width = self._lane_width_px
                    width_change = abs(measured_width - previous_width)
                    if width_change > max(frame_width * 0.035, previous_width * 0.12):
                        # The missing side has just passed independent
                        # geometric + temporal confirmation. Retire its stale
                        # perspective profile and blend strongly enough that
                        # the same valid pair is accepted on the next frame.
                        self._lane_width_px = (
                            0.45 * previous_width + 0.55 * measured_width
                        )
                        self._lane_width_profile = None
                    else:
                        self._lane_width_px = (
                            0.75 * previous_width + 0.25 * measured_width
                        )
                else:
                    self._lane_width_px = (
                        0.88 * self._lane_width_px + 0.12 * measured_width
                    )
            lane_type = "both"
            inferred_side = None
            if pair_geometry_valid:
                lane_center_x = (left_x + right_x) * 0.5
                state_name = "REACQUIRING" if reacquired else "TRACKING"
                perception_valid = True
                quality = 0.88
                speed_factor = 1.0
            elif self._lane_width_px is not None:
                # Both ROIs did detect a local line, but their combination
                # fails the active projection's lane geometry. Keep both
                # observations visible while steering from the last trusted
                # lane-width model and the more temporally stable anchor.
                pair_geometry_anchor_side = (
                    "left" if self._sides["left"].age >= self._sides["right"].age
                    else "right"
                )
                anchor = self._sides[pair_geometry_anchor_side]
                width_here = self._width_at(y_ref, frame_height)
                if width_here is not None:
                    lane_center_x = (
                        anchor.x_px + width_here * 0.5
                        if pair_geometry_anchor_side == "left"
                        else anchor.x_px - width_here * 0.5
                    )
                    state_name = "PAIR_GEOMETRY_REJECTED"
                    perception_valid = True
                    quality = 0.42
                    speed_factor = 0.40
                else:
                    lane_center_x = None
                    state_name = "PAIR_GEOMETRY_REJECTED"
                    perception_valid = False
                    quality = 0.0
                    speed_factor = 0.0
            else:
                lane_center_x = None
                state_name = "PAIR_GEOMETRY_REJECTED"
                perception_valid = False
                quality = 0.0
                speed_factor = 0.0
            previous_center = self._last_lane_center_px
            if lane_center_x is not None and previous_center is not None:
                self._last_lane_center_velocity_px = (
                    0.70 * self._last_lane_center_velocity_px
                    + 0.30 * (lane_center_x - previous_center)
                )
            if lane_center_x is not None:
                self._last_lane_center_px = lane_center_x
            if pair_geometry_valid:
                self._learn_width_profile(frame_height, y_ref)
        elif (
            self._lane_width_px is not None
            and self._width_at(y_ref, frame_height) is not None
            and (left_observed or right_observed)
        ):
            if left_observed:
                visible_x = self._sides["left"].x_px
                inferred_right_x = visible_x + self._width_at(y_ref, frame_height)
                lane_center_x = 0.5 * (visible_x + inferred_right_x)
                lane_type = "only_left"
                inferred_side = "right"
                state_name = (
                    "REACQUIRING_RIGHT"
                    if self._sides["right"].pending else "SINGLE_SIDE_LEFT"
                )
            else:
                visible_x = self._sides["right"].x_px
                inferred_left_x = visible_x - self._width_at(y_ref, frame_height)
                lane_center_x = 0.5 * (inferred_left_x + visible_x)
                lane_type = "only_right"
                inferred_side = "left"
                state_name = (
                    "REACQUIRING_LEFT"
                    if self._sides["left"].pending else "SINGLE_SIDE_RIGHT"
                )
            perception_valid = True
            quality = 0.58
            speed_factor = 0.55
            if self._last_lane_center_px is not None:
                self._last_lane_center_velocity_px = (
                    0.75 * self._last_lane_center_velocity_px
                    + 0.25 * (lane_center_x - self._last_lane_center_px)
                )
            self._last_lane_center_px = lane_center_x
        else:
            max_missed = max(
                self._sides["left"].missed_frames,
                self._sides["right"].missed_frames,
            )
            if (
                self._last_lane_center_px is not None
                and max_missed <= self.max_missed_frames
            ):
                lane_center_x = (
                    self._last_lane_center_px + self._last_lane_center_velocity_px
                )
                self._last_lane_center_px = lane_center_x
                self._last_lane_center_velocity_px *= 0.65
                state_name = "COASTING"
                lane_type = "none"
                perception_valid = True
                quality = max(
                    0.10,
                    0.35 * (1.0 - max_missed / (self.max_missed_frames + 1)),
                )
                speed_factor = 0.25
            else:
                lane_center_x = None
                state_name = (
                    "REACQUIRING_PAIR" if self._reacquiring_pair
                    else "LOST" if self._lane_width_px is not None
                    else "ACQUIRING_PAIR"
                )
                lane_type = "none"
                perception_valid = False
                quality = 0.0
                speed_factor = 0.0

        # An anchor can remain observable after its opposite-side inference has
        # expired. Do not keep publishing the stale inferred coordinate as if
        # it were still a valid boundary.
        if lane_type not in ("only_left", "only_right"):
            inferred_side = None

        reference_x = (
            float(reference_center_x)
            if reference_center_x is not None
            else frame_width * 0.5
        )
        lane_error_px = (
            float(lane_center_x - reference_x)
            if lane_center_x is not None else None
        )
        visible_state = (
            self._sides["left"] if left_observed
            else self._sides["right"] if right_observed
            else None
        )
        if visible_state is not None and visible_state.line_global is not None:
            x1, y1, x2, y2 = visible_state.line_global
            fallback_angle = math.degrees(math.atan2(x2 - x1, y2 - y1))
        else:
            fallback_angle = 0.0
        left_inferred_x = None
        right_inferred_x = None
        width_at_reference = self._width_at(y_ref, frame_height)
        if inferred_side == "left" and right_observed and width_at_reference is not None:
            left_inferred_x = self._sides["right"].x_px - width_at_reference
        elif inferred_side == "right" and left_observed and width_at_reference is not None:
            right_inferred_x = self._sides["left"].x_px + width_at_reference
        elif state_name == "COASTING" and lane_center_x is not None and self._lane_width_px is not None:
            left_inferred_x = lane_center_x - self._lane_width_px * 0.5
            right_inferred_x = lane_center_x + self._lane_width_px * 0.5

        center_points = []
        steering_center_x = lane_center_x
        if lane_center_x is not None:
            for y in (y_ref - 0.10 * frame_height, y_ref, y_ref + 0.10 * frame_height):
                y = min(frame_height - 1.0, max(0.0, y))
                use_left = left_observed and (
                    pair_geometry_valid or not right_observed
                    or pair_geometry_anchor_side == "left"
                )
                use_right = right_observed and (
                    pair_geometry_valid or not left_observed
                    or pair_geometry_anchor_side == "right"
                )
                lx = (
                    self._line_x_at(self._sides["left"].line_global, y)
                    if use_left else None
                )
                rx = (
                    self._line_x_at(self._sides["right"].line_global, y)
                    if use_right else None
                )
                width_here = self._width_at(y, frame_height)
                if lx is not None and rx is not None:
                    center_x = (lx + rx) * 0.5
                elif width_here is not None and lx is not None:
                    center_x = lx + width_here * 0.5
                elif width_here is not None and rx is not None:
                    center_x = rx - width_here * 0.5
                else:
                    continue
                center_points.append([float(center_x), float(y)])
            if len(center_points) >= 3:
                # Weight the nearest look-ahead most heavily, while retaining
                # curvature information from the farther samples.
                steering_center_x = (0.2 * center_points[0][0]
                                      + 0.5 * center_points[1][0]
                                      + 0.3 * center_points[-1][0])
            elif center_points:
                steering_center_x = sum(point[0] for point in center_points) / len(center_points)

        left_payload = self._side_payload(
            "left", left_box, y_ref, left_observed,
            left_inferred_x, fallback_angle, left_hall,
            anchor_side="right" if inferred_side == "left" and right_observed else None,
            frame_height=frame_height,
            coast_frames=coast_frames,
        )
        right_payload = self._side_payload(
            "right", right_box, y_ref, right_observed,
            right_inferred_x, fallback_angle, right_hall,
            anchor_side="left" if inferred_side == "right" and left_observed else None,
            frame_height=frame_height,
            coast_frames=coast_frames,
        )
        hall_satisfied = bool(
            left_hall.get("hall_satisfied", True)
            and right_hall.get("hall_satisfied", True)
        )
        hall_deficiency = (
            int(left_hall.get("hall_deficiency", 0))
            + int(right_hall.get("hall_deficiency", 0))
        )
        return {
            "enabled": True,
            "state": state_name,
            "lane_type": lane_type,
            "perception_valid": bool(perception_valid),
            "perception_quality": float(quality),
            "speed_factor": float(speed_factor),
            "lane_center_px": float(lane_center_x) if lane_center_x is not None else None,
            "steering_center_px": float(steering_center_x) if steering_center_x is not None else None,
            "center_points": center_points,
            "lane_error_px": lane_error_px,
            "reference_center_x": float(reference_x),
            "y_ref_px": float(y_ref),
            "lane_width_px": float(self._lane_width_px) if self._lane_width_px is not None else None,
            "geometry_mode": self._geometry_mode,
            "pair_geometry_valid": bool(pair_geometry_valid),
            "lane_width_model": (
                "constant_bev" if self._geometry_mode == "bev"
                else "perspective_profile"
            ),
            "lane_width_profile": [
                [float(y), float(width)]
                for y, width in sorted((self._lane_width_profile or {}).items())
            ],
            "inferred_side": inferred_side,
            "anchor_side": (
                "left" if lane_type == "only_left"
                else "right" if lane_type == "only_right"
                else None
            ),
            "inferred_age_frames": (
                int(self._sides["right"].missed_frames)
                if lane_type == "only_left"
                else int(self._sides["left"].missed_frames)
                if lane_type == "only_right" else 0
            ),
            "reacquire_frames": int(self.reacquire_frames),
            "pair_reacquire_required": bool(self._reacquiring_pair),
            "pair_pending_hits": (
                int(self._pair_pending["hits"]) if self._pair_pending else 0
            ),
            "pair_pending_required": int(self.reacquire_frames),
            "hall_satisfied": hall_satisfied,
            "hall_applicable": bool(
                left_hall.get("hall_applicable", False)
                or right_hall.get("hall_applicable", False)
            ),
            "hall_deficiency": int(hall_deficiency),
            "left": left_payload,
            "right": right_payload,
            "candidate_count": {
                "left": len(left_candidates),
                "right": len(right_candidates),
            },
            "rejected_count": {
                "left": int(rejected_left),
                "right": int(rejected_right),
            },
            "matched_tracks": {
                "left": int(left_hall.get("matched_tracks", 0)),
                "right": int(right_hall.get("matched_tracks", 0)),
            },
        }
