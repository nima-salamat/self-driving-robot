"""Race start gate and motion inhibition transitions."""
import logging
import time

import modes.race.config_race as config_race
from stream import publish_debug_frame
from vision.frame_health import is_camera_frame_obscured

logger = logging.getLogger(__name__)


class RaceStartFinishMixin:
    def _set_race_inhibited(self, inhibited, reason):
        inhibit = getattr(self.control, "set_motion_inhibited", None)
        if not callable(inhibit):
            logger.error("Race start/finish requires controller motion inhibition")
            return False
        try:
            inhibited = bool(inhibited)
            without_arduino = bool(getattr(self.control, "without_arduino", False))
            has_connection_contract = hasattr(self.control, "connection")
            connection = getattr(self.control, "connection", None)
            # A real RobotController always exposes its serial connection. A
            # connectionless control adapter may still provide an authoritative
            # stop() result, but cannot claim a serial generation.
            connectionless_adapter = not has_connection_contract
            connected = (
                without_arduino
                or connectionless_adapter
                or bool(getattr(connection, "connected", False))
            )
            generation = getattr(connection, "connection_generation", None)

            # A STOP ACK is valid only for the connection generation on which
            # it was received. Reconnects invalidate the previous confirmation.
            if not inhibited:
                stop_confirmed = bool(getattr(self, "_race_stop_acknowledged", False))
                confirmed_generation = getattr(self, "_race_stop_connection_generation", None)
                generation_matches = (
                    connectionless_adapter and confirmed_generation is None
                ) or (
                    has_connection_contract and connected and confirmed_generation == generation
                )
                if not without_arduino and (
                    not stop_confirmed or not generation_matches
                ):
                    return False

            already_inhibited = bool(getattr(self.control, "motion_inhibited", False))
            prior_reason = getattr(self.control, "motion_inhibit_reason", None)
            if not inhibit(inhibited, reason=reason):
                return False

            if inhibited:
                stop_confirmed = bool(getattr(self, "_race_stop_acknowledged", False))
                confirmed_generation = getattr(self, "_race_stop_connection_generation", None)
                generation_matches = (
                    without_arduino
                    or (connectionless_adapter and confirmed_generation is None)
                    or (has_connection_contract and connected and confirmed_generation == generation)
                )
                stop_is_current = (
                    stop_confirmed
                    and generation_matches
                    and getattr(self, "_race_stop_reason", None) == reason
                )
                if not stop_is_current or not already_inhibited or prior_reason != reason:
                    if without_arduino:
                        stop_confirmed = True
                    elif connected:
                        stop_confirmed = bool(self.control.stop(reason=reason))
                    else:
                        stop_confirmed = False
                    self._race_stop_acknowledged = stop_confirmed
                    self._race_stop_connection_generation = generation if stop_confirmed else None
                    self._race_stop_reason = reason if stop_confirmed else None
                return bool(stop_confirmed)

            self._race_stop_acknowledged = False
            self._race_stop_connection_generation = None
            self._race_stop_reason = None
            return True
        except Exception:
            logger.exception("Failed to apply Race motion inhibition (%s)", reason)
            return False

    def _run_race_start_gate_cycle(self):
        stop_confirmed = self._set_race_inhibited(True, "race_start_gate")
        gate = self.race_start_gate

        # A gate may have reached its timing condition while an asynchronous
        # inference is still active. Keep motion inhibited until queued work is
        # discarded and any already-started inference has finished.
        if gate.released:
            if not stop_confirmed:
                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    True,
                    "Race start-gate STOP is not confirmed by the current firmware connection; motion remains inhibited.",
                )
                if self._wait_for_processing_slot():
                    self._run_inhibited_diagnostic_cycle(update_sign=False)
                self._pace_control_loop()
                return
            detector = getattr(self, "sign_detector", None)
            if detector is not None:
                detector.pause()
                if not detector.wait_until_idle(timeout=0.02):
                    if self._wait_for_processing_slot():
                        self._run_inhibited_diagnostic_cycle(update_sign=False)
                    return
            if self._set_race_inhibited(False, "race_start_gate_cleared"):
                self._race_start_gate_motion_released = True
                self._set_mode_runtime_fault(
                    "motion_gate_release",
                    False,
                    "Race start gate released; diagnostic-only mode ended.",
                )
                self._pace_control_loop()
                return
            self._set_mode_runtime_fault(
                "motion_gate_release",
                True,
                "Race start-gate release failed; motion remains inhibited while sensing diagnostics continue.",
            )
            if self._wait_for_processing_slot():
                self._run_inhibited_diagnostic_cycle(update_sign=False)
            self._pace_control_loop()
            return

        frame, frame_resized = self._capture_camera_frame(with_resize=True)
        valid_frame = bool(
            getattr(self.camera, "last_capture_valid", False)
            and frame is not None and frame_resized is not None
        )
        stop_seen = False
        if valid_frame and is_camera_frame_obscured(frame):
            if bool(getattr(config_race, "STREAM", False)):
                publish_debug_frame(config_race, frame_resized)
            observation_id = getattr(self, "last_sign_result_id", None)
            observation_at = getattr(self, "last_sign_observation_at", None)
            gate.observe(
                result_id=observation_id,
                stop_present=False,
                observation_at=observation_at,
                now=time.monotonic(),
                valid=False,
            )
            self._pace_control_loop()
            return
        if valid_frame:
            _, stop_seen, _, _ = self.handle_read_sign_or_tag(
                frame, None, force_check=True, phase_only="start"
            )
        observation_id = getattr(self, "last_sign_result_id", None)
        observation_at = getattr(self, "last_sign_observation_at", None)
        gate.observe(
            result_id=observation_id,
            stop_present=stop_seen,
            observation_at=observation_at,
            now=time.monotonic(),
            valid=bool(valid_frame and self.last_sign_observation_fresh),
        )
        if gate.released:
            detector = getattr(self, "sign_detector", None)
            if detector is not None:
                detector.pause()
                if not detector.wait_until_idle(timeout=0.02):
                    self._pace_control_loop()
                    return
            if self._set_race_inhibited(False, "race_start_gate_cleared"):
                self._race_start_gate_motion_released = True
        self._pace_control_loop()
