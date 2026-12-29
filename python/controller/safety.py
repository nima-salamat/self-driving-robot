"""Host-side motion inhibition and firmware-acknowledged release rules."""
import logging
import time

logger = logging.getLogger(__name__)



class ControllerSafetyMixin:

    def set_motion_safety_context(self, context):
        """Attach the timestamped perception observation governing the next actuation.

        The timestamp is the camera-frame timestamp carried through the lane
        perception message, not a fresh timestamp manufactured by the controller.
        Passing None clears the context for non-perception/manual control paths.
        """
        if context is None:
            self._motion_safety_context = None
            return True
        if not isinstance(context, dict):
            self._motion_safety_context = {"invalid": True}
            return False

        timestamp_ns = context.get("timestamp_ns")
        sequence = context.get("sequence")
        source_node = context.get("source_node")
        source_epoch = context.get("source_epoch")
        valid = (
            isinstance(timestamp_ns, int)
            and not isinstance(timestamp_ns, bool)
            and timestamp_ns >= 0
            and isinstance(sequence, int)
            and not isinstance(sequence, bool)
            and sequence >= 0
            and isinstance(source_node, str)
            and bool(source_node)
            and len(source_node) <= 256
            and isinstance(source_epoch, str)
            and bool(source_epoch)
            and len(source_epoch) <= 128
        )
        frame_key = None
        raw_frame_key = context.get("frame_key")
        if raw_frame_key is not None:
            try:
                from middleware import FrameKey
                if isinstance(raw_frame_key, FrameKey):
                    frame_key = raw_frame_key
                elif isinstance(raw_frame_key, dict):
                    frame_key = FrameKey(
                        run_id=raw_frame_key.get("run_id"),
                        source_epoch=raw_frame_key.get("source_epoch"),
                        sequence=raw_frame_key.get("sequence"),
                    )
                else:
                    raise TypeError("frame_key must be a FrameKey or mapping")
            except (TypeError, ValueError):
                self._motion_safety_context = {"invalid": True}
                return False
            if frame_key.sequence != sequence:
                self._motion_safety_context = {"invalid": True}
                return False

        if not valid:
            self._motion_safety_context = {"invalid": True}
            return False

        self._motion_safety_context = {
            "timestamp_ns": timestamp_ns,
            "sequence": sequence,
            "source_node": source_node,
            "source_epoch": source_epoch,
            "frame_key": frame_key.as_dict() if frame_key is not None else None,
        }
        return True

    def _record_middleware_actuator_trace(
        self,
        expected_ack,
        *,
        outcome,
        validation=None,
        reason=None,
        duration_ns=None,
        acknowledgement_status=None,
        command=None,
    ):
        """Record the result of an actuator boundary without altering it.

        Only frame-associated commands are linked to a camera FrameKey. Raw
        serial command text is never added to diagnostics; only command kind,
        bounded numeric targets, validation and ACK outcome are retained.
        """
        safety_context = getattr(self, "_motion_safety_context", None)
        frame_key = (
            safety_context.get("frame_key")
            if isinstance(safety_context, dict) else None
        )
        if not isinstance(frame_key, dict):
            return False
        runtime_context = getattr(self.config, "middleware_context", None)
        trace = getattr(runtime_context, "trace", None)
        record = getattr(trace, "record", None)
        if not callable(record):
            return False

        kind_by_ack = {
            "SERVO_APPLIED": "steering",
            "PWM_APPLIED": "speed",
            "PULSE_ACCEPTED": "pulse",
        }
        kind = kind_by_ack.get(expected_ack)
        if kind is None:
            return False
        details = {
            "kind": kind,
            "frame_role": "lane_freshness_guard",
            "controller_sequence": getattr(self, "command_sequence", None),
            "source_sequence": safety_context.get("sequence"),
            "source_timestamp_ns": safety_context.get("timestamp_ns"),
            "validation": validation,
            "firmware_acknowledged": outcome == "acknowledged",
        }
        if reason:
            details["reason"] = str(reason)[:120]
        if acknowledgement_status:
            details["ack_status"] = str(acknowledgement_status)[:64]
        if isinstance(command, str):
            fields = command.split()
            if kind in {"steering", "speed"} and len(fields) == 2:
                try:
                    details["target"] = int(fields[1])
                except (TypeError, ValueError, OverflowError):
                    pass
            elif kind == "pulse" and fields and len(fields) % 4 == 0:
                details["segment_count"] = len(fields) // 4
        trace_clock = getattr(trace, "clock", None)
        now_ns = (
            trace_clock.now_ns()
            if callable(getattr(trace_clock, "now_ns", None))
            else time.monotonic_ns()
        )
        try:
            return bool(record(
                "actuator_command",
                frame_key=frame_key,
                stage=kind,
                timestamp_ns=now_ns,
                duration_ns=duration_ns,
                outcome=outcome,
                details=details,
            ))
        except Exception:
            # Diagnostics must not become a dependency of motor/steering I/O.
            logger.debug("Could not record frame-associated actuator trace", exc_info=True)
            return False

    def _authorize_actuator_command(self, command, expected_ack):
        """Apply the middleware safety validator at the final host actuation boundary.

        Emergency STOP and zero-PWM requests deliberately bypass this ordinary
        motion gate. The MCU watchdog, interlocks and correlated STOP protocol
        remain authoritative and are never replaced by this host-side check.
        """
        from middleware import (
            CommandSafetyState,
            MessageHeader,
            MotionCommand,
            MotionCommandLimits,
            MotionCommandValidator,
        )
        from utils.json_config import validate_pulse_sequence

        command = str(command).strip()
        requests = []
        if expected_ack == "PWM_APPLIED":
            fields = command.split()
            if len(fields) != 2 or fields[0].lower() != "pwm":
                return self._record_motion_validation_rejection("malformed_pwm_command")
            try:
                pwm = int(fields[1])
            except (TypeError, ValueError, OverflowError):
                return self._record_motion_validation_rejection("malformed_pwm_command")
            if pwm == 0:
                return True
            steering = getattr(self, "current_angle", None)
            if steering is None:
                steering = getattr(self, "servo_center", 95)
            requests.append((
                steering,
                abs(pwm),
                "forward" if pwm > 0 else "reverse",
            ))
        elif expected_ack == "SERVO_APPLIED":
            fields = command.split()
            if len(fields) != 2 or fields[0].lower() != "servo":
                return self._record_motion_validation_rejection("malformed_servo_command")
            try:
                steering = int(fields[1])
                speed = abs(float(getattr(self, "current_pwm", 0)))
            except (TypeError, ValueError, OverflowError):
                return self._record_motion_validation_rejection("malformed_servo_command")
            requests.append((steering, speed, "steering"))
        elif expected_ack == "PULSE_ACCEPTED":
            try:
                sequence = validate_pulse_sequence("motion_command", command)
            except ValueError:
                return self._record_motion_validation_rejection("malformed_pulse_sequence")
            parts = sequence.split()
            for offset in range(0, len(parts), 4):
                direction, raw_pwm, _raw_pulses, raw_servo = parts[offset:offset + 4]
                requests.append((
                    int(raw_servo),
                    int(raw_pwm),
                    "forward" if direction == "f" else "reverse",
                ))
        else:
            return True

        if not requests:
            return True

        try:
            without_arduino = getattr(self, "without_arduino", False) is True
            mode = "simulation" if without_arduino else "physical"
            connection = getattr(self, "connection", None)
            generation = getattr(connection, "connection_generation", None)
            now_ns = time.monotonic_ns()

            safety_context = getattr(self, "_motion_safety_context", None)
            if safety_context is None:
                # Compatibility path for explicitly non-perception/manual
                # controller use. Physical City/Race middleware always supplies
                # the source timestamp and epoch from its accepted lane frame.
                source = "robot_controller"
                epoch = f"controller-{id(self):x}-generation-{generation!r}"
                source_timestamp_ns = now_ns
                source_frame_id = ""
            else:
                if (
                    not isinstance(safety_context, dict)
                    or safety_context.get("invalid") is True
                ):
                    return self._record_motion_validation_rejection(
                        "invalid_motion_safety_context"
                    )
                source = safety_context["source_node"]
                epoch = safety_context["source_epoch"]
                source_timestamp_ns = safety_context["timestamp_ns"]
                source_frame_id = str(safety_context["sequence"])

            validator = getattr(self, "_motion_command_validator", None)
            validator_source = getattr(self, "_motion_validation_source", None)
            if validator is None or validator_source != source:
                # A lane frame is accepted by the perception pipeline and
                # physical lane policy for up to 250 ms. Keep actuator freshness
                # on the same monotonic budget instead of rejecting otherwise
                # accepted frames after an unrelated 100 ms cutoff.
                validity_ns = int(getattr(
                    self.config, "MIDDLEWARE_MOTION_VALIDITY_NS", 250_000_000
                ))
                source_age_ns = int(getattr(
                    self.config, "MIDDLEWARE_MOTION_SOURCE_MAX_AGE_NS", 250_000_000
                ))
                limits = MotionCommandLimits(
                    steering_min=float(self.min_servo_angle),
                    steering_max=float(self.max_servo_angle),
                    target_speed_min=0.0,
                    target_speed_max=255.0,
                    brake_min=0.0,
                    brake_max=1.0,
                    stop_target_speed=0.0,
                    minimum_stop_brake=1.0,
                    max_validity_ns=validity_ns,
                    max_source_age_ns=source_age_ns,
                    max_safety_state_age_ns=100_000_000,
                )
                validator = MotionCommandValidator(
                    limits,
                    allowed_sources=(source,),
                    mode=mode,
                )
                self._motion_command_validator = validator
                self._motion_validation_source = source
                self._motion_validation_epoch = None
                self._motion_validation_sequence = 0

            if getattr(self, "_motion_validation_epoch", None) != epoch:
                validator.register_source_epoch(source, epoch)
                self._motion_validation_epoch = epoch
                self._motion_validation_sequence = 0

            validity_ns = validator.limits.max_validity_ns
            faults_reader = getattr(self, "firmware_safety_faults", None)
            firmware_faults = tuple(faults_reader()) if callable(faults_reader) else ()
            ready = (
                True
                if without_arduino
                else bool(
                    connection is not None
                    and getattr(connection, "connected", False) is True
                    and getattr(connection, "last_stop_acknowledged", False) is True
                )
            )
            state = CommandSafetyState(
                mode=mode,
                timestamp_ns=now_ns,
                valid_until_ns=now_ns + validity_ns,
                armed=(
                    not bool(getattr(self, "motion_inhibited", True))
                    and not bool(getattr(self, "_motion_release_required", True))
                ),
                motion_inhibited=bool(getattr(self, "motion_inhibited", True)),
                emergency_stop_latched=bool(firmware_faults),
                actuator_ready=ready,
            )

            for steering, target_speed, direction in requests:
                self._motion_validation_sequence += 1
                header = MessageHeader(
                    timestamp_ns=source_timestamp_ns,
                    sequence=self._motion_validation_sequence,
                    frame_id=source_frame_id,
                    source_node=source,
                    source_epoch=epoch,
                    valid=True,
                )
                motion = MotionCommand(
                    header=header,
                    steering=float(steering),
                    target_speed=float(target_speed),
                    brake=0.0,
                    reason=f"{expected_ack.lower()}:{direction}",
                    valid_until_ns=source_timestamp_ns + validity_ns,
                    is_stop=False,
                )
                result = validator.validate(motion, state, now_ns=now_ns)
                self.last_motion_validation = result
                if not result.accepted:
                    logger.warning(
                        "Middleware rejected actuator command (%s): %s "
                        "(armed=%s, host_motion_inhibited=%s, release_required=%s, "
                        "emergency_stop_latched=%s, actuator_ready=%s, "
                        "motion_inhibit_reason=%s, firmware_faults=%s, "
                        "connection_generation=%s)",
                        expected_ack,
                        result.reason,
                        state.armed,
                        state.motion_inhibited,
                        bool(getattr(self, "_motion_release_required", True)),
                        state.emergency_stop_latched,
                        state.actuator_ready,
                        getattr(self, "motion_inhibit_reason", None),
                        list(firmware_faults)[:8],
                        generation,
                    )
                    return False

            return True
        except Exception as exc:
            self.last_motion_validation = {
                "accepted": False,
                "reason": f"middleware_validator_error:{type(exc).__name__}",
            }
            logger.exception(
                "Middleware motion validation failed closed before actuator write"
            )
            return False

    def _record_motion_validation_rejection(self, reason):
        try:
            from middleware import CommandValidationResult
            self.last_motion_validation = CommandValidationResult(
                False, str(reason), False, None
            )
        except Exception:
            self.last_motion_validation = {
                "accepted": False,
                "reason": str(reason),
            }
        return False

    def set_motion_inhibited(self, inhibited, reason=None):
        """Latch actuator commands off until an explicit successful release."""
        inhibited = bool(inhibited)
        reason = str(reason or "traffic_stop")

        if inhibited:
            # Publish the gate first so concurrent actuator calls fail closed
            # before any bookkeeping or PID cleanup runs.
            was_inhibited = self.motion_inhibited
            self.motion_inhibited = True
            self._motion_release_required = True
            self.motion_inhibit_reason = reason
            if not was_inhibited:
                self.current_pwm = 0
                self._last_motor_command_at = None
                self.pid.reset()
            return True

        if not inhibited and not self.without_arduino:
            faults_reader = getattr(self, "firmware_safety_faults", None)
            if callable(faults_reader):
                try:
                    firmware_faults = tuple(faults_reader())
                except Exception:
                    logger.exception(
                        "Could not read firmware safety faults before motion release"
                    )
                    return False
                if firmware_faults:
                    logger.warning(
                        "Motion release blocked by latched firmware safety faults: %s",
                        ", ".join(str(item) for item in firmware_faults[:8]),
                    )
                    return False

        if not self.motion_inhibited and not self._motion_release_required:
            return True

        # A release is required after every STOP or serial reconnect, even when
        # the Python inhibit flag was already cleared. The same serial generation
        # must first have acknowledged STOP before it can acknowledge release.
        if not self.without_arduino:
            if not bool(getattr(self.connection, "last_stop_acknowledged", False)):
                return False
            if not self._send_command(
                "motion enable",
                event="motion_inhibit_released",
                metadata={"reason": reason},
                allow_while_inhibited=True,
                expected_ack="MOTION_RELEASED",
            ):
                return False
            if not bool(getattr(self.connection, "last_stop_acknowledged", False)):
                return False

        self.motion_inhibited = False
        self._motion_release_required = False
        self.motion_inhibit_reason = None
        self.current_pwm = 0
        self._last_motor_command_at = None
        self.pid.reset()
        return True

    def release_motion(self):
        self._sync_connection_state()
        if not self.without_arduino:
            faults_reader = getattr(self, "firmware_safety_faults", None)
            if callable(faults_reader):
                try:
                    firmware_faults = tuple(faults_reader())
                except Exception:
                    logger.exception(
                        "Could not read firmware safety faults before release_motion"
                    )
                    return False
                if firmware_faults:
                    logger.warning(
                        "release_motion blocked by latched firmware safety faults: %s",
                        ", ".join(str(item) for item in firmware_faults[:8]),
                    )
                    return False
        if self.motion_inhibited:
            return False
        if not self._motion_release_required:
            return True
        if self.without_arduino:
            self._motion_release_required = False
            return True
        if not bool(getattr(self.connection, "last_stop_acknowledged", False)):
            return False
        if not self._send_command("motion enable", expected_ack="MOTION_RELEASED"):
            return False
        if not bool(getattr(self.connection, "last_stop_acknowledged", False)):
            return False
        self._motion_release_required = False
        return True
