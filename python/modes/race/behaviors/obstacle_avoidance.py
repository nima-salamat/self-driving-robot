"""Race obstacle assessment and safe steering decisions."""
import logging
import math
import time

import modes.race.config_race as config_race
from controller.physical_lane_policy import stop_for_actuator_failure
from utils.roi_manager import crop_image

logger = logging.getLogger(__name__)


class RaceObstacleBehaviorMixin:
    def _latch_adaptive_obstacle_safe_stop(self, reason):
        """Latch planner uncertainty until the operator explicitly resumes."""
        reason = str(reason or "adaptive obstacle planner could not prove a safe path")
        config_race.RUN_LVL = "STOP"
        self._mcu_stop_latched = True
        self._set_mode_runtime_fault(
            "adaptive_obstacle_safe_stop",
            True,
            "Adaptive obstacle planner entered SAFE_STOP; operator acknowledgement is required. "
            + reason,
        )
        inhibit = getattr(self.control, "set_motion_inhibited", None)
        gate_ok = False
        if callable(inhibit):
            try:
                gate_ok = bool(inhibit(True, reason="adaptive_obstacle_safe_stop"))
            except Exception:
                logger.exception("Could not latch the adaptive-obstacle controller gate")
        try:
            stop_confirmed = bool(self.control.stop(reason=reason))
        except Exception:
            logger.exception("Adaptive-obstacle STOP command raised an exception")
            stop_confirmed = False
        if not gate_ok or not stop_confirmed:
            stop_for_actuator_failure(
                self, config_race, "Adaptive-obstacle SAFE_STOP"
            )
            return False
        return True

    def _lane_fraction_under_camera(self, lane_segments_px, frame_shape):
        """Estimate where the camera/vehicle center lies inside visible lane pixels."""
        if frame_shape is None:
            return None
        height, width = frame_shape[:2]
        # Race Hough segments are extracted inside the bottom 20% ROI.
        lookahead_y = min(height - 1, max(1, int(height * 0.90)))
        bounds = self.object_detector.lane_bounds_at_y(
            lane_segments_px, frame_shape, lookahead_y
        )
        if bounds is None:
            return None
        left_bound, right_bound = bounds
        span = right_bound - left_bound
        if span <= 1:
            return None
        fraction = ((width / 2.0) - left_bound) / span
        return fraction if math.isfinite(fraction) else None

    def _path_servo_for_fraction(
        self, lane_segments_px, frame_shape, target_fraction, lookahead_cm
    ):
        """Use calibrated bicycle geometry to steer toward a lane-relative target."""
        if self.odometry is None or not self.odometry.calibrated or frame_shape is None:
            return None
        current_fraction = self._lane_fraction_under_camera(lane_segments_px, frame_shape)
        if current_fraction is None or not 0.0 < float(target_fraction) < 1.0:
            return None
        wheelbase = self.odometry.wheelbase_cm
        road_min = self.odometry.road_angle_min_deg
        road_max = self.odometry.road_angle_max_deg
        if (
            wheelbase is None or wheelbase <= 0
            or road_min is None or road_max is None
            or not float(road_min) < 0 < float(road_max)
        ):
            return None
        lane_width_cm = float(config_race.OBSTACLE_LANE_WIDTH_CM)
        lateral_cm = (float(target_fraction) - current_fraction) * lane_width_cm
        lookahead = max(
            float(config_race.OBSTACLE_STOP_DISTANCE_CM) + self.obstacle_planner.clearance_cm,
            float(lookahead_cm),
            float(wheelbase) * 2.0,
        )
        wheel_angle_deg = math.degrees(math.atan2(
            2.0 * float(wheelbase) * lateral_cm,
            lookahead * lookahead + lateral_cm * lateral_cm,
        ))
        wheel_angle_deg = max(float(road_min), min(float(road_max), wheel_angle_deg))
        ratio = (wheel_angle_deg - float(road_min)) / (float(road_max) - float(road_min))
        servo = self.control.min_servo_angle + ratio * (
            self.control.max_servo_angle - self.control.min_servo_angle
        )
        return int(round(max(
            self.control.min_servo_angle,
            min(self.control.max_servo_angle, servo),
        )))

    @staticmethod
    def _trace_scalar_number(value, *, integer=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            number = float(value)
        except (OverflowError, TypeError, ValueError):
            return None
        if not math.isfinite(number):
            return None
        if integer and number.is_integer():
            return int(number)
        return number

    def _trace_adaptive_obstacle_decision(
        self,
        observation,
        decision,
        *,
        confidence,
        telemetry_record=None,
        odometry_snapshot=None,
    ):
        """Record planner evidence without changing the planner or actuator path.

        The camera FrameKey identifies the image/lane input only. Front sonar
        and encoder odometry retain their own sequence/timestamp provenance.
        """
        pipeline = getattr(self, "_perception_middleware", None)
        if pipeline is None or getattr(pipeline, "closed", True):
            return False
        trace = getattr(pipeline, "trace", None)
        record_event = getattr(trace, "record", None)
        if not callable(record_event):
            return False

        frame_key = None
        key_reader = getattr(self, "_current_camera_frame_key", None)
        if callable(key_reader):
            try:
                frame_key = key_reader()
            except Exception:
                logger.debug(
                    "Could not resolve obstacle planner camera FrameKey",
                    exc_info=True,
                )
        telemetry_record = telemetry_record if isinstance(telemetry_record, dict) else {}
        odometry_snapshot = (
            odometry_snapshot if isinstance(odometry_snapshot, dict) else {}
        )
        front_received_at = self._trace_scalar_number(
            telemetry_record.get("received_at")
        )
        front_sequence = telemetry_record.get("front_sequence")
        if isinstance(front_sequence, bool) or not isinstance(front_sequence, int):
            front_sequence = None
        odometry_timestamp_ns = odometry_snapshot.get("sample_timestamp_ns")
        if (
            isinstance(odometry_timestamp_ns, bool)
            or not isinstance(odometry_timestamp_ns, int)
            or odometry_timestamp_ns < 0
        ):
            odometry_timestamp_ns = None

        front_received_at_ns = None
        if (
            front_received_at is not None
            and abs(front_received_at) <= ((2**63 - 1) / 1_000_000_000)
        ):
            front_received_at_ns = int(round(
                front_received_at * 1_000_000_000
            ))

        details = {
            "frame_role": "planner_camera_input",
            "camera_key_available": isinstance(frame_key, dict),
            "camera_frame_token": self._trace_scalar_number(
                observation.get("frame_token"), integer=True
            ),
            "camera_fresh": observation.get("camera_fresh") is True,
            "camera_geometry_valid": observation.get("camera_geometry_valid") is True,
            "front_sensor_source": "arduino_front_ultrasonic",
            "front_sample_sequence": front_sequence,
            "front_valid": self._trace_scalar_number(observation.get("front_right_cm")) is not None,
            "front_distance_cm": self._trace_scalar_number(
                observation.get("front_right_cm")
            ),
            "front_age_s": self._trace_scalar_number(
                observation.get("front_age_s")
            ),
            "front_received_at_ns": front_received_at_ns,
            "odometry_sample_timestamp_ns": odometry_timestamp_ns,
            "odometry_sample_age_s": self._trace_scalar_number(
                odometry_snapshot.get("sample_age_s")
            ),
            "odometry_valid": odometry_snapshot.get("valid") is True,
            "odometry_travel_cm": self._trace_scalar_number(
                odometry_snapshot.get("travel_cm")
            ),
            "connection_lost": observation.get("connection_lost") is True,
            "obstacle_detected_in_lane": (
                observation.get("orange_obstacle_detected") is True
            ),
            "lane_relation": observation.get("obstacle_lane_relation"),
            "confidence": self._trace_scalar_number(confidence),
            "reason": str(decision.get("reason", ""))[:120],
            "selected_side": decision.get("selected_side"),
            "target_fraction": self._trace_scalar_number(
                decision.get("target_fraction")
            ),
            "target_speed": self._trace_scalar_number(
                decision.get("speed")
            ),
            "target_steering": self._trace_scalar_number(
                decision.get("steering")
            ),
        }
        try:
            return bool(record_event(
                "obstacle_planner_decision",
                frame_key=frame_key,
                stage="adaptive_obstacle",
                outcome=str(decision.get("state", "unknown")),
                details=details,
            ))
        except Exception:
            logger.debug(
                "Could not record adaptive obstacle planner decision",
                exc_info=True,
            )
            return False

    def _trace_adaptive_obstacle_override(self, reason, *, source):
        """Trace a mode-level fail-closed override outside planner.update()."""
        pipeline = getattr(self, "_perception_middleware", None)
        trace = getattr(pipeline, "trace", None)
        record_event = getattr(trace, "record", None)
        if pipeline is None or getattr(pipeline, "closed", True) or not callable(record_event):
            return False
        frame_key = None
        key_reader = getattr(self, "_current_camera_frame_key", None)
        if callable(key_reader):
            try:
                frame_key = key_reader()
            except Exception:
                logger.debug(
                    "Could not resolve camera context for obstacle safety override",
                    exc_info=True,
                )
        camera = getattr(self, "camera", None)
        frame_token = getattr(camera, "frame_sequence", None)
        if isinstance(frame_token, bool) or not isinstance(frame_token, int):
            frame_token = None
        details = {
            "frame_role": "mode_safety_override",
            "source": str(source)[:64],
            "reason": str(reason or "adaptive obstacle safety override")[:120],
            "camera_key_available": isinstance(frame_key, dict),
            "camera_frame_token": frame_token,
            "motion_inhibited": bool(
                getattr(getattr(self, "control", None), "motion_inhibited", False)
            ),
        }
        try:
            return bool(record_event(
                "obstacle_planner_decision",
                frame_key=frame_key,
                stage="adaptive_obstacle_override",
                outcome="SAFE_STOP",
                details=details,
            ))
        except Exception:
            logger.debug(
                "Could not record adaptive obstacle safety override",
                exc_info=True,
            )
            return False

    def _run_adaptive_obstacle_cycle(self, result, configured_speed, confidence):
        """Collect distinct camera/sensor evidence and apply one planner-owned target."""
        # ACK/status lines can interleave with ODOM1; select the newest parsed
        # extended record rather than treating a non-status line as bad sonar data.
        records = [
            sample for sample in self.control.encoder_telemetry(limit=20)
            if sample.get("extended")
        ]
        record = records[-1] if records else {}
        connection = self.control.connection
        front = record.get("right_ultrasonic_dist") if record.get("front_valid") else None
        front_age = record.get("front_age_ms", 1_000_000) / 1000.0
        if record.get("received_at") is not None:
            front_age += max(0.0, time.monotonic() - record["received_at"])

        frame = getattr(self.camera, "last_frame", None)
        now = time.monotonic()
        frame_captured_at = getattr(self.camera, "last_capture_at", None)
        camera_fresh = bool(
            getattr(self.camera, "last_capture_valid", False)
            and isinstance(frame_captured_at, (int, float))
            and not isinstance(frame_captured_at, bool)
            and math.isfinite(float(frame_captured_at))
            and 0.0 <= now - float(frame_captured_at) <= 0.25
        )
        lane_segments = list(result.get("lane_segments_px") or [])
        if frame is None:
            source_width = source_height = 1.0
        else:
            source_width = float(result.get("frame_width_px") or frame.shape[1])
            source_height = float(result.get("frame_height_px") or frame.shape[0])
            scale_x = frame.shape[1] / max(1.0, source_width)
            scale_y = frame.shape[0] / max(1.0, source_height)
            lane_segments = [
                [float(x1) * scale_x, float(y1) * scale_y,
                 float(x2) * scale_x, float(y2) * scale_y]
                for x1, y1, x2, y2 in lane_segments
            ]

        observed_boundaries = result.get("observed_lane_boundaries", 0)
        observed_pair = (
            isinstance(observed_boundaries, int)
            and not isinstance(observed_boundaries, bool)
            and observed_boundaries >= 2
        )
        lane_bounds_ok = bool(
            frame is not None and result.get("lane_type") == "both"
            and result.get("perception_valid") and observed_pair
            and self.object_detector.lane_bounds_at_y(
                lane_segments, frame.shape,
                max(1, int(frame.shape[0] * 0.90)),
            ) is not None
        )
        current_fraction = (
            self._lane_fraction_under_camera(lane_segments, frame.shape)
            if frame is not None and lane_bounds_ok else None
        )
        obstacle = None
        lane_relation = None
        relation = None
        passage_options = {}
        object_detection_ran = False
        object_detected_by_area = False
        object_percent = None
        object_provenance = None

        if frame is not None and camera_fresh:
            cropped = crop_image(
                frame, config_race.OBJ_TOP_ROI, config_race.OBJ_BOTTOM_ROI,
                config_race.OBJ_LEFT_ROI, config_race.OBJ_RIGHT_ROI,
            )
            object_detected_by_area, object_percent, obstacle = self._detect_object(cropped)
            object_detection_ran = True
            object_provenance = getattr(self, "_last_object_provenance", None)
            if obstacle is not None:
                # localize() returns ROI-local pixels. Translate to raw-frame pixels.
                obstacle["bbox_px"][0] += int(config_race.OBJ_LEFT_ROI * frame.shape[1])
                obstacle["bbox_px"][1] += int(config_race.OBJ_TOP_ROI * frame.shape[0])
                obstacle["centroid_px"][0] += int(config_race.OBJ_LEFT_ROI * frame.shape[1])
                obstacle["centroid_px"][1] += int(config_race.OBJ_TOP_ROI * frame.shape[0])
                lane_relation = self.object_detector.relates_to_lane(
                    obstacle, lane_segments, frame.shape
                )
                component_ratio = float(obstacle.get("area_px", 0.0)) / max(
                    1.0, float(frame.shape[0] * frame.shape[1])
                )
                object_confirmable = bool(
                    obstacle.get("valid") and component_ratio >= 0.002
                    and float(obstacle.get("quality", 0.0)) >= 0.10
                )
                if (
                    object_confirmable and lane_relation.get("valid")
                    and lane_relation.get("relation") == "inside_lane"
                ):
                    fraction = float(lane_relation["image_fraction_across_lane"])
                    relation = "left" if fraction < 0.40 else (
                        "right" if fraction > 0.60 else "center"
                    )
                    passage_options = self.object_detector.passage_options(
                        obstacle, lane_segments, frame.shape,
                        config_race.OBSTACLE_LANE_WIDTH_CM,
                        config_race.OBSTACLE_ROBOT_WIDTH_CM,
                        config_race.OBSTACLE_CLEARANCE_CM,
                    )
                elif lane_relation.get("valid") and lane_relation.get("relation") == "outside_lane":
                    relation = "outside_path"

        lane_servo = result.get("steering_angle", self.control.servo_center)
        snapshot = self.odometry.snapshot() if self.odometry is not None else {"valid": False}
        path_servo = {}
        lookahead_cm = (
            float(front) if isinstance(front, (int, float)) and front > 0
            else float(config_race.OBSTACLE_TRIGGER_DISTANCE_CM)
        )
        for side, option in passage_options.items():
            angle = self._path_servo_for_fraction(
                lane_segments, frame.shape, float(option["target_fraction"]), lookahead_cm
            ) if frame is not None else None
            if angle is not None:
                path_servo[side] = angle

        target_fraction = self.obstacle_planner.target_fraction
        selected_side = self.obstacle_planner.selected_side
        if target_fraction is not None and lane_bounds_ok and frame is not None:
            angle = self._path_servo_for_fraction(
                lane_segments, frame.shape, target_fraction, lookahead_cm
            )
            if selected_side and angle is not None:
                path_servo[selected_side] = angle
        if lane_bounds_ok and frame is not None:
            return_angle = self._path_servo_for_fraction(
                lane_segments, frame.shape, 0.5, lookahead_cm
            )
            if return_angle is not None:
                path_servo["return"] = return_angle

        pass_path_acquired = bool(
            current_fraction is not None and target_fraction is not None
            and abs(current_fraction - target_fraction) <= 0.10
        )
        original_lane_reacquired = bool(
            current_fraction is not None and abs(current_fraction - 0.5) <= 0.10
        )
        obstacle_area_ratio = (
            float(obstacle.get("area_px", 0.0)) / max(
                1.0, float(frame.shape[0] * frame.shape[1])
            )
            if obstacle and frame is not None else 0.0
        )
        obstacle_detected_in_lane = bool(
            obstacle and obstacle.get("valid") and frame is not None
            and obstacle_area_ratio >= 0.002
            and lane_relation and lane_relation.get("valid")
            and lane_relation.get("relation") == "inside_lane"
        )
        if object_detection_ran:
            relation_label = (
                lane_relation.get("relation")
                if isinstance(lane_relation, dict) else None
            )
            object_decision = (
                "obstacle_in_lane"
                if obstacle_detected_in_lane
                else "obstacle_outside_lane"
                if relation_label == "outside_lane"
                else "candidate_not_confirmed"
                if obstacle is not None
                else "no_obstacle_component"
            )
            self._trace_auxiliary_decision_consumed(
                "object",
                object_provenance,
                decision=object_decision,
                details={
                    "detector_detected": bool(object_detected_by_area),
                    "detector_percent": self._trace_scalar_number(object_percent),
                    "component_available": obstacle is not None,
                    "component_valid": bool(
                        obstacle.get("valid", False)
                    ) if isinstance(obstacle, dict) else False,
                    "component_quality": self._trace_scalar_number(
                        obstacle.get("quality")
                    ) if isinstance(obstacle, dict) else None,
                    "component_area_ratio": self._trace_scalar_number(
                        obstacle_area_ratio
                    ),
                    "lane_relation": relation_label,
                    "obstacle_detected_in_lane": obstacle_detected_in_lane,
                },
            )
        observation = {
            "front_right_cm": front,
            "front_age_s": front_age,
            "front_sample_sequence": record.get("front_sequence"),
            "orange_obstacle_detected": obstacle_detected_in_lane,
            "obstacle_lane_relation": relation,
            "camera_fresh": camera_fresh,
            "camera_geometry_valid": lane_bounds_ok,
            "frame_token": (
                getattr(self.camera, "frame_sequence", None)
                if camera_fresh else None
            ),
            "passage_options": passage_options,
            "path_servo": path_servo,
            "steering_calibrated": bool(self.odometry is not None and self.odometry.calibrated),
            "odometry_valid": bool(snapshot.get("valid")),
            "odometry_discontinuity": not bool(snapshot.get("valid")),
            "travel_cm": snapshot.get("travel_cm"),
            "pass_path_acquired": pass_path_acquired,
            "original_lane_reacquired": original_lane_reacquired,
            "lane_servo": lane_servo,
            "servo_center": self.control.servo_center,
            "configured_speed": configured_speed,
            "slow_speed": min(abs(configured_speed), 70),
            "connection_lost": not connection.connected,
        }
        decision = self.obstacle_planner.update(observation)
        self._trace_adaptive_obstacle_decision(
            observation,
            decision,
            confidence=confidence,
            telemetry_record=record,
            odometry_snapshot=snapshot,
        )
        config_race.obstacle_diagnostics = {
            "state": decision["state"],
            "reason": decision["reason"],
            "selected_side": decision.get("selected_side"),
            "target_fraction": decision.get("target_fraction"),
            "orange_component": obstacle,
            "front_sensor_cm": front,
            "front_sample_age_s": front_age,
            "camera_lane_relation": lane_relation,
            "passage_options": passage_options,
            "current_lane_fraction": current_fraction,
            "rear_left_sensor_used_for_forward_clearance": False,
            "odometry": snapshot,
            "confidence": confidence,
        }

        if decision["state"] == "SAFE_STOP":
            self._latch_adaptive_obstacle_safe_stop(decision["reason"])
            return
        steering = max(
            self.control.min_servo_angle,
            min(self.control.max_servo_angle, decision["steering"]),
        )
        if not self.control.set_angle(steering):
            decision = self.obstacle_planner._safe("steering target was not acknowledged")
            self._trace_adaptive_obstacle_decision(
                observation,
                decision,
                confidence=confidence,
                telemetry_record=record,
                odometry_snapshot=snapshot,
            )
            stop_for_actuator_failure(self, config_race, "Steering")
            config_race.obstacle_diagnostics.update(
                {"state": decision["state"], "reason": decision["reason"]}
            )
            return
        if not self.control.set_speed(decision["speed"]):
            stop_for_actuator_failure(self, config_race, "Motor")
            decision = self.obstacle_planner._safe("motor target was not acknowledged")
            self._trace_adaptive_obstacle_decision(
                observation,
                decision,
                confidence=confidence,
                telemetry_record=record,
                odometry_snapshot=snapshot,
            )
            config_race.obstacle_diagnostics.update(
                {"state": decision["state"], "reason": decision["reason"]}
            )
