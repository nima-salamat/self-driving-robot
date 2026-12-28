import logging
import time
from arduino.arduino_connection import ArduinoConnection
from controller.pid_controller import PIDController
from controller.motion_history import MotionHistory
from utils.json_config import validate_pulse_sequence

from .actuation import ControllerActuationMixin
from .protocol import ControllerProtocolMixin
from .safety import ControllerSafetyMixin
from .steering import ControllerSteeringMixin

logger = logging.getLogger(__name__)


class RobotController(
    ControllerActuationMixin, ControllerSafetyMixin,
    ControllerSteeringMixin, ControllerProtocolMixin,
):
    def __init__(self, config=None):
        if config is None:
            raise ValueError("Config must be provided during the first initialization of RobotController.")
            
        self.config = config
        self.motion_inhibited = False
        self.motion_inhibit_reason = None
        self._motion_release_required = True

        mode = getattr(self.config, 'MODE', 'unknown')
        print(f"Mode: {mode}")
        
        kp = getattr(self.config, 'KP', 1.0)
        ki = getattr(self.config, 'KI', 0.0)
        kd = getattr(self.config, 'KD', 0.0)
        kt = getattr(self.config, 'KT', 0.0)
        output_limits = getattr(self.config, 'OUTPUT_LIMITS', (-255, 255))
        
        self.min_servo_angle = getattr(self.config, 'MIN_SERVO_ANGLE', 0)
        self.max_servo_angle = getattr(self.config, 'MAX_SERVO_ANGLE', 180)
        self.servo_center = getattr(self.config, 'SERVO_CENTER', 95)
        self.servo_direction = getattr(self.config, 'SERVO_DIRECTION', 'ltr')

        self.without_arduino = bool(getattr(self.config, "WITHOUT_ARDUINO", False))
        self.connection = ArduinoConnection(
            port=getattr(self.config, "SERIAL_PORT", "/dev/ttyUSB0"),
            baudrate=getattr(self.config, "BAUD_RATE", 115200),
            timeout=getattr(self.config, "SERIAL_TIMEOUT", 0.1),
            max_retries=getattr(self.config, "SERIAL_MAX_RETRIES", 3),
            reboot_wait=getattr(self.config, "SERIAL_REBOOT_WAIT", 2.0),
            reconnect_interval=getattr(self.config, "SERIAL_RECONNECT_INTERVAL", 0.5),
            reconnect_timeout=getattr(self.config, "SERIAL_RECONNECT_TIMEOUT", 0.5),
            command_write_timeout=getattr(self.config, "SERIAL_COMMAND_WRITE_TIMEOUT", 0.1),
            telemetry_enabled=True,
            telemetry_buffer_size=getattr(self.config, "SERIAL_TELEMETRY_BUFFER_SIZE", 100),
            heartbeat_interval=getattr(self.config, "HOST_HEARTBEAT_INTERVAL", 0.1),
            servo_center=int(getattr(self.config, "SERVO_CENTER", 95)),
            enabled=not self.without_arduino,
            automatic_commands_enabled=bool(
                getattr(self.config, "SEND_AUTOMATIC_ARDUINO_COMMANDS", True)
            ),
        )
        # Publish ownership immediately so the mode's construction-failure
        # cleanup can close the serial worker even if a later handshake/PID
        # initialization raises before this constructor finishes.
        setattr(self.config, "robot_controller", self)
        setattr(self.config, "arduino_connection", self.connection)
        self.connection.set_print_telemetry(
            bool(getattr(self.config, "READ_ARDUINO_OUTPUT", False))
        )
        self._connection_startup_deadline = None
        if not self.without_arduino:
            startup_wait = max(
                0.0, float(getattr(self.config, "SERIAL_STARTUP_WAIT", 8.0))
            )
            self._connection_startup_deadline = time.monotonic() + startup_wait
            if startup_wait and not self.connection.wait_until_connected(startup_wait):
                diagnostic_reader = getattr(
                    self.connection, "connection_diagnostics", None
                )
                diagnostics = (
                    diagnostic_reader() if callable(diagnostic_reader) else {
                        "port": getattr(self.config, "SERIAL_PORT", "/dev/ttyUSB0"),
                        "baudrate": getattr(self.config, "BAUD_RATE", 115200),
                        "state": getattr(self.connection, "state", "unknown"),
                        "last_error": getattr(self.connection, "last_error", None),
                    }
                )
                print(
                    "[Arduino] Startup connection was not established within "
                    f"{startup_wait:.1f}s: {diagnostics}",
                    flush=True,
                )
        self.current_angle = self.servo_center
        self.current_pwm = 0
        self.current_rpm = None
        self.encoder_pulses_per_revolution = None
        self.last_motor_interlock = None
        self._last_motor_interlock_attempt_at = None
        self._last_command_deferred = False
        # Refresh steady motor commands because firmware may discard input during pulse motion.
        self._last_motor_command_at = None
        self.pid = PIDController(
            kp,
            ki,
            kd,
            kt,
            output_limits=output_limits,
            min_dt=getattr(self.config, "PID_MIN_DT", 0.001),
            max_dt=getattr(self.config, "PID_MAX_DT", 0.2),
            derivative_filter=getattr(self.config, "PID_DERIVATIVE_FILTER", 0.25),
        )
        
        setattr(self.config, "robot_controller", self)
        setattr(self.config, "arduino_connection", self.connection)

        self.last_angle = None
        self.current_angle = self.servo_center
        self._last_connection_state = bool(self.connection.connected)
        self._last_connection_generation = getattr(self.connection, "connection_generation", None)
        self._has_connected = self._last_connection_state
        self.command_sequence = 0
        self._encoder_telemetry_ready = False
        self._adaptive_mode_ready = False
        self._telemetry_parse_failures = 0
        self.last_command = None
        self.motion_history = MotionHistory(
            max_pulses=getattr(self.config, "MOTION_HISTORY_MAX_PULSES", 200),
            max_events=getattr(self.config, "MOTION_HISTORY_MAX_EVENTS", 128),
        )
        setattr(self.config, "motion_history", self.motion_history)
        self._front_sensor_guard_sync = None
        self._reverse_braking_sync = None
        if self.connection.connected and not self.sync_front_sensor_guard(force=True):
            logger.error(
                "Arduino did not acknowledge the active front-sensor guard setting; "
                "forward motion will remain unavailable until it is synchronized."
            )
        if self.connection.connected and not self.sync_reverse_braking(force=True):
            logger.error(
                "Arduino did not acknowledge the reverse-braking setting; "
                "motor commands will remain unavailable until it is synchronized."
            )

    def sync_front_sensor_guard(self, force=False):
        """Synchronize the active mode's front-sensor policy with the MCU."""
        if self.without_arduino:
            return True
        connection = self.connection
        if not bool(getattr(connection, "connected", False)):
            return True

        mode = str(getattr(self.config, "MODE", "city")).lower()
        setting = (
            "CITY_FRONT_SENSOR_GUARD_ENABLED"
            if mode == "city"
            else "RACE_FRONT_SENSOR_GUARD_ENABLED"
        )
        # City may not have a usable front sensor; Race historically defaulted
        # to a guarded firmware configuration.
        enabled = bool(getattr(self.config, setting, mode != "city"))
        generation = getattr(connection, "connection_generation", None)
        signature = (generation, enabled)
        if not force and getattr(self, "_front_sensor_guard_sync", None) == signature:
            return True

        sender = getattr(connection, "configure_front_sensor_guard", None)
        if not callable(sender):
            logger.error("Arduino transport does not support front-sensor guard configuration.")
            return False
        if not sender(enabled):
            logger.error(
                "Arduino did not acknowledge front-sensor guard setting (%s).",
                "enabled" if enabled else "disabled",
            )
            return False

        self._front_sensor_guard_sync = signature
        if not enabled and getattr(self, "last_motor_interlock", None) == "front_sensor":
            self.last_motor_interlock = None
            self._last_motor_interlock_attempt_at = None
        return True

    def sync_reverse_braking(self, force=False):
        """Synchronize the persisted mode setting with the current MCU session."""
        if self.without_arduino:
            return not bool(getattr(self.config, "REVERSE_BRAKING_ENABLED", False))
        connection = self.connection
        if not bool(getattr(connection, "connected", False)):
            return True

        enabled = bool(getattr(self.config, "REVERSE_BRAKING_ENABLED", False))
        generation = getattr(connection, "connection_generation", None)
        signature = (generation, enabled)
        if not force and getattr(self, "_reverse_braking_sync", None) == signature:
            return True

        sender = getattr(connection, "configure_reverse_braking", None)
        if not callable(sender):
            logger.error("Arduino transport does not support reverse-braking configuration.")
            return False
        if not sender(enabled):
            logger.error(
                "Arduino did not acknowledge reverse braking (%s).",
                "enabled" if enabled else "disabled",
            )
            return False

        self._reverse_braking_sync = signature
        return True

    def encoder_telemetry(self, limit=5):
        """Return newest parsed ODOM1/ODOM2 status records and receive timestamps."""
        records = self.connection.telemetry_records(limit=limit)
        parsed = []
        for record in records:
            sample = self.parse_status_line(record["line"])
            if sample is not None:
                sample["received_at"] = record["received_at"]
                parsed.append(sample)
        return parsed

    def read_rpm(self):
        """Query the Arduino's current signed wheel-RPM estimate; never commands motion."""
        if self.without_arduino or not bool(getattr(self.connection, "connected", False)):
            return None

        started = time.monotonic()
        if not self._send_command("rpm", expected_ack="RPM_REPORTED"):
            return None

        for record in reversed(self.connection.telemetry_records()):
            try:
                received_at = float(record.get("received_at", 0.0))
            except (TypeError, ValueError, OverflowError):
                continue
            if received_at < started:
                break
            reading = self.parse_rpm_line(record.get("line", ""))
            if reading is None:
                continue
            self.current_rpm = reading["rpm"]
            self.encoder_pulses_per_revolution = reading["pulses_per_revolution"]
            return self.current_rpm
        return None

    def get_rpm(self):
        """Alias for read_rpm()."""
        return self.read_rpm()

    def firmware_safety_faults(self):
        snapshot = getattr(self.connection, "firmware_faults_snapshot", None)
        return snapshot() if callable(snapshot) else []

    def recover_firmware_safety_latches(self, *, operator_confirmed=False):
        """Clear only known firmware latches after explicit operator approval.

        This does not release host motion. The normal mode-owned MOTION_RELEASED
        handshake must still succeed before City or Race can command movement.
        """
        connection = self.connection
        if (
            operator_confirmed is not True
            or self.without_arduino
            or not bool(getattr(connection, "connected", False))
            or not self.motion_inhibited
            or not self._motion_release_required
            or self.current_pwm != 0
        ):
            return {"success": False, "reset": [], "remaining": self.firmware_safety_faults()}

        sender = getattr(connection, "send_safety_recovery_command", None)
        if not callable(sender):
            return {"success": False, "reset": [], "remaining": self.firmware_safety_faults()}

        # Firmware reset guards are dependent: restore front range first,
        # release an adaptive obstacle latch next, clear watchdog only after
        # that release, and clear pulse-progress last.
        order = (
            ("front_sensor", "front sensor reset"),
            ("adaptive_emergency", "lane adaptive release"),
            ("host_watchdog", "watchdog reset"),
            ("pulse", "pulse fault reset"),
        )
        reset = []
        for fault, command in order:
            if fault not in self.firmware_safety_faults():
                continue
            if not sender(command):
                return {
                    "success": False,
                    "reset": reset,
                    "remaining": self.firmware_safety_faults(),
                }
            reset.append(fault)

        remaining = self.firmware_safety_faults()
        if "direct_motor_start" in remaining:
            # Firmware intentionally clears this latch only through MOTION
            # ENABLE. Send that correlated release while the Python gate stays
            # inhibited; the mode-owned release still happens later, after the
            # operator confirms recovery and the mode is resumed.
            if not self._send_command(
                "motion enable",
                allow_while_inhibited=True,
                expected_ack="MOTION_RELEASED",
            ):
                return {
                    "success": False,
                    "reset": reset,
                    "remaining": self.firmware_safety_faults(),
                }
            # The ACK is emitted immediately before the separate
            # "MOTION ENABLED" telemetry line that clears the host-side fault
            # snapshot. Wait briefly for that line; do not report a false
            # recovery just because the command ACK arrived first.
            deadline = time.monotonic() + 0.5
            remaining = self.firmware_safety_faults()
            while "direct_motor_start" in remaining and time.monotonic() < deadline:
                time.sleep(0.01)
                remaining = self.firmware_safety_faults()
            if "direct_motor_start" in remaining:
                return {
                    "success": False,
                    "reset": reset,
                    "remaining": remaining,
                }
            reset.append("direct_motor_start")

        remaining = self.firmware_safety_faults()
        return {"success": not remaining, "reset": reset, "remaining": remaining}

    def request_encoder_telemetry(self, timeout=2.0):
        if self.without_arduino or not self.connection.connected:
            return False
        started = time.monotonic()
        self._encoder_telemetry_ready = False
        if not self._send_command("encoder telemetry on"):
            return False
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if any(record["received_at"] >= started and
                   "ENCODER TELEMETRY ODOM2 ON" in record["line"]
                   for record in self.connection.telemetry_records()):
                self._encoder_telemetry_ready = True
                return True
            time.sleep(0.01)
        return False

    def request_adaptive_lane_mode(self, emergency_distance_cm, timeout=2.0):
        if self.without_arduino or not self.connection.connected:
            return False
        threshold = int(round(float(emergency_distance_cm)))
        if not 1 <= threshold <= 34:
            return False
        started = time.monotonic()
        self._adaptive_mode_ready = False
        if not self._send_command(f"lane adaptive {threshold}"):
            return False
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            lines = [record["line"] for record in self.connection.telemetry_records()
                     if record["received_at"] >= started]
            if any("LANE ADAPTIVE REJECTED" in line for line in lines):
                return False
            if any("LANE ADAPTIVE ACK" in line for line in lines):
                self._adaptive_mode_ready = True
                return True
            time.sleep(0.01)
        return False

    def adaptive_emergency_release(self, timeout=2.0):
        if not self._send_command("lane adaptive release"):
            return False
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            lines = self.connection.telemetry_snapshot()
            if any("LANE ADAPTIVE RELEASE REJECTED" in line for line in lines):
                return False
            if any("LANE ADAPTIVE RELEASE ACK" in line for line in lines):
                return True
            time.sleep(0.01)
        return False

    def record_event(self, event, metadata=None):
        self.motion_history.record_event(event, metadata=metadata)

    def configure_lane_sequences(
        self,
        left_sequence: str,
        right_sequence: str,
        *,
        persist: bool = False,
        command_delay_s: float = 0.4,
    ) -> bool:
        """Apply validated lane sequences and require firmware acknowledgement before lane auto."""
        if self.without_arduino:
            return False

        startup_deadline = getattr(self, "_connection_startup_deadline", None)
        if isinstance(startup_deadline, (int, float)):
            wait_s = max(0.0, float(startup_deadline) - time.monotonic())
        else:
            wait_s = max(
                0.0,
                float(getattr(self.config, "SERIAL_STARTUP_WAIT", 8.0)),
            )
        if not self.connection.connected and (
            wait_s <= 0 or not self.connection.wait_until_connected(wait_s)
        ):
            diagnostic_reader = getattr(
                self.connection, "connection_diagnostics", None
            )
            diagnostics = (
                diagnostic_reader() if callable(diagnostic_reader) else {
                    "state": getattr(self.connection, "state", "unknown"),
                    "last_error": getattr(self.connection, "last_error", None),
                    "port": getattr(self.config, "SERIAL_PORT", "/dev/ttyUSB0"),
                    "baudrate": getattr(self.config, "BAUD_RATE", 115200),
                }
            )
            logger.error(
                "Cannot configure City lane sequences because the Arduino "
                "transport is not connected. No lane command was sent. "
                "Connection diagnostics: %s",
                diagnostics,
            )
            return False

        if not bool(getattr(self.connection, "automatic_commands_enabled", True)):
            safety_sender = getattr(self.connection, "send_lane_manual_safety", None)
            if not callable(safety_sender) or not safety_sender():
                logger.error(
                    "Automatic Arduino commands are disabled and firmware did not "
                    "acknowledge lane-manual safety mode."
                )
                return False
            logger.info(
                "Automatic Arduino commands are disabled; firmware lane automation "
                "is held in manual mode and configured routes are not applied."
            )
            return True

        try:
            left_sequence = validate_pulse_sequence("left_sequence", left_sequence)
            right_sequence = validate_pulse_sequence("right_sequence", right_sequence)
        except ValueError as exc:
            logger.error("Refusing invalid Arduino lane sequences: %s", exc)
            return False

        commands = [
            ("lane manual", "LANE_MANUAL", None, None),
            (
                f"set left {left_sequence}",
                "LEFT_CONFIG_UPDATED",
                "hardcode_lane_change_configured",
                {"side": "left"},
            ),
            (
                f"set right {right_sequence}",
                "RIGHT_CONFIG_UPDATED",
                "hardcode_lane_change_configured",
                {"side": "right"},
            ),
        ]
        if persist:
            commands.append(("save", "LANE_CONFIG_SAVED", "hardcode_lane_change_saved", None))
        commands.append(("lane auto", "LANE_AUTO", None, None))

        for command, expected_ack, event, metadata in commands:
            if not self._send_command(
                command,
                event=event,
                metadata=metadata,
                expected_ack=expected_ack,
            ):
                logger.error(
                    "Arduino did not acknowledge lane configuration command %r; "
                    "automatic lane changing remains disabled.",
                    command,
                )
                return False
            if command_delay_s > 0:
                time.sleep(command_delay_s)

        return True

    def _send_command(
        self,
        cmd: str,
        *,
        event=None,
        record_motion=False,
        metadata=None,
        allow_while_inhibited=False,
        expected_ack=None,
    ):
        command = cmd.strip()
        if (
            self.motion_inhibited
            and command.lower() != "stop"
            and not allow_while_inhibited
        ):
            # Record the local rejection, but do not touch the serial transport.
            now = time.monotonic()
            self.command_sequence += 1
            self.last_command = {
                "sequence": self.command_sequence,
                "command": command,
                "success": False,
                "blocked": True,
                "blocked_reason": self.motion_inhibit_reason,
                "generated_at": now,
                "transmitted_at": None,
                "latency_ms": 0.0,
            }
            if expected_ack in {"PWM_APPLIED", "SERVO_APPLIED", "PULSE_ACCEPTED"}:
                self._record_middleware_actuator_trace(
                    expected_ack,
                    outcome="rejected",
                    validation="blocked",
                    reason=self.motion_inhibit_reason or "motion_inhibited",
                    command=command,
                )
            return False

        if expected_ack in {"PWM_APPLIED", "SERVO_APPLIED", "PULSE_ACCEPTED"}:
            authorize = getattr(self, "_authorize_actuator_command", None)
            if not callable(authorize) or not authorize(command, expected_ack):
                validation = getattr(self, "last_motion_validation", None)
                reason = getattr(validation, "reason", None)
                if reason is None and isinstance(validation, dict):
                    reason = validation.get("reason")
                reason = reason or "middleware_validator_unavailable"
                now = time.monotonic()
                self.command_sequence += 1
                self.last_command = {
                    "sequence": self.command_sequence,
                    "command": command,
                    "success": False,
                    "blocked": True,
                    "blocked_reason": reason,
                    "generated_at": now,
                    "transmitted_at": None,
                    "latency_ms": 0.0,
                }
                self._record_middleware_actuator_trace(
                    expected_ack,
                    outcome="rejected",
                    validation="rejected",
                    reason=reason,
                    command=command,
                )
                return False

        if self.without_arduino:
            # --without-arduino is a deliberate virtual-actuator mode. Keep
            # controller state and safety validation active, but never send
            # bytes to the disabled serial transport or claim a firmware ACK.
            started = time.monotonic()
            virtual_acknowledgements = {
                "STOPPED",
                "MOTION_RELEASED",
                "SERVO_APPLIED",
                "PWM_APPLIED",
                "PULSE_ACCEPTED",
            }
            success = expected_ack in virtual_acknowledgements
            finished = time.monotonic()
            self.command_sequence += 1
            self.last_command = {
                "sequence": self.command_sequence,
                "command": command,
                "success": bool(success),
                "firmware_acknowledged": None,
                "simulated": bool(success),
                "execution_mode": "virtual",
                "blocked_reason": (
                    None if success else "arduino_unavailable"
                ),
                "generated_at": started,
                "transmitted_at": None,
                "latency_ms": 0.0,
            }
            if expected_ack in {"PWM_APPLIED", "SERVO_APPLIED", "PULSE_ACCEPTED"}:
                validation = getattr(self, "last_motion_validation", None)
                validation_reason = getattr(validation, "reason", None)
                if validation_reason is None and isinstance(validation, dict):
                    validation_reason = validation.get("reason")
                self._record_middleware_actuator_trace(
                    expected_ack,
                    outcome="simulated" if success else "unavailable",
                    validation="accepted" if success else "rejected",
                    reason=validation_reason,
                    duration_ns=0,
                    command=command,
                )
            if success and event is not None:
                self.motion_history.record_event(
                    event,
                    metadata={
                        "command": command,
                        "simulated": True,
                        **dict(metadata or {}),
                    },
                )
            if success and record_motion:
                self.motion_history.record_pulse_command(
                    command,
                    event=event or "pulse_command",
                    metadata={**dict(metadata or {}), "simulated": True},
                )
            return bool(success)

        started = time.monotonic()
        if expected_ack is not None:
            sender = getattr(self.connection, "send_confirmed_command", None)
            success = bool(sender(command, expected_ack)) if callable(sender) else False
        else:
            success = self.connection.send_command(command + "\n")
        finished = time.monotonic()

        metrics = getattr(self.config, "runtime_metrics", None)
        if metrics is not None:
            metrics.record_serial((finished - started) * 1000.0, success)

        self.command_sequence += 1
        self.last_command = {
            "sequence": self.command_sequence,
            "command": command,
            "success": bool(success),
            "firmware_acknowledged": bool(success) if expected_ack is not None else None,
            "generated_at": started,
            "transmitted_at": finished if success else None,
            "latency_ms": (finished - started) * 1000.0,
        }
        if expected_ack in {"PWM_APPLIED", "SERVO_APPLIED", "PULSE_ACCEPTED"}:
            acknowledgement = getattr(
                self.connection, "last_confirmed_acknowledgement", None
            )
            acknowledgement_status = (
                acknowledgement.get("status")
                if isinstance(acknowledgement, dict) else None
            )
            validation = getattr(self, "last_motion_validation", None)
            validation_reason = getattr(validation, "reason", None)
            if validation_reason is None and isinstance(validation, dict):
                validation_reason = validation.get("reason")
            if validation is None:
                validation_accepted = True
            elif isinstance(validation, dict):
                validation_accepted = validation.get("accepted") is True
            else:
                validation_accepted = getattr(validation, "accepted", False) is True
            self._record_middleware_actuator_trace(
                expected_ack,
                outcome="acknowledged" if success else "unacknowledged",
                validation="accepted" if validation_accepted else "rejected",
                reason=validation_reason,
                duration_ns=int((finished - started) * 1_000_000_000),
                acknowledgement_status=acknowledgement_status,
                command=command,
            )

        if success and event is not None:
            self.motion_history.record_event(
                event,
                metadata={
                    "command": command,
                    **dict(metadata or {}),
                },
            )

        if success and record_motion:
            self.motion_history.record_pulse_command(
                command,
                event=event or "pulse_command",
                metadata=metadata,
            )

        return success

    def _sync_connection_state(self):
        connected = bool(self.connection.connected)
        generation = getattr(self.connection, "connection_generation", None)
        generation_changed = generation != self._last_connection_generation
        if connected != self._last_connection_state or generation_changed:
            odometry = getattr(self.config, "encoder_odometry", None)
            if odometry is not None:
                odometry.mark_discontinuity(
                    "serial reconnect/loss; physical motion during outage is unknown"
                )
            self.last_angle = None
            self._motion_release_required = True
            self.current_angle = None
            self.current_pwm = 0
            self._last_motor_command_at = None
            self.pid.reset()
            self._last_connection_state = connected
            self._last_connection_generation = generation
            if connected and self._has_connected:
                self._connection_reestablished = True
                self.motion_inhibited = True
                self.motion_inhibit_reason = "serial_reconnect"
                self.config.RUN_LVL = "STOP"
            self._has_connected = self._has_connected or connected

            if not connected or generation_changed:
                self._adaptive_mode_ready = False
                self._encoder_telemetry_ready = False
            if connected:
                if not self.sync_front_sensor_guard(force=True):
                    raise RuntimeError("Front-sensor guard was not acknowledged after serial reconnect")
                if not self.sync_reverse_braking(force=True):
                    logger.error(
                        "Reverse-braking setting was not acknowledged after serial reconnect; "
                        "nonzero actuation remains blocked until synchronization succeeds."
                    )
        if connected and getattr(self.config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False) and not getattr(self, "_adaptive_mode_ready", False):
            self._adaptive_mode_ready = self.request_adaptive_lane_mode(
                getattr(self.config, "OBSTACLE_STOP_DISTANCE_CM", 4.0)
            )
            if self._adaptive_mode_ready:
                self.config.adaptive_reconnected = True
        encoder_telemetry_required = (
            getattr(self.config, "ENCODER_MAP_ENABLED", False)
            or getattr(self.config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False)
            or getattr(self.config, "LANE_LOSS_PULSE_RECOVERY_ENABLED", False)
        )
        if connected and encoder_telemetry_required and not getattr(self, "_encoder_telemetry_ready", False):
            self._encoder_telemetry_ready = self.request_encoder_telemetry()
        if connected and encoder_telemetry_required and not self._encoder_telemetry_ready:
            raise RuntimeError("Encoder telemetry ODOM1 was not acknowledged after serial reconnect")
        if connected and getattr(self.config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False) and not self._adaptive_mode_ready:
            raise RuntimeError("Adaptive lane mode was not acknowledged after serial reconnect")

    def hardware_ready(self):
        """Return whether the current MCU session completed every required safety handshake."""
        if self.without_arduino:
            return True

        connection = getattr(self, "connection", None)
        if connection is None or not bool(getattr(connection, "connected", False)):
            return False
        if not bool(getattr(connection, "enabled", True)):
            return False

        generation = getattr(connection, "connection_generation", None)
        mode = str(getattr(self.config, "MODE", "city")).lower()
        front_guard_key = (
            "CITY_FRONT_SENSOR_GUARD_ENABLED"
            if mode == "city"
            else "RACE_FRONT_SENSOR_GUARD_ENABLED"
        )
        expected_front_guard = (
            generation,
            bool(getattr(self.config, front_guard_key, mode != "city")),
        )
        expected_reverse_braking = (
            generation,
            bool(getattr(self.config, "REVERSE_BRAKING_ENABLED", False)),
        )
        if getattr(self, "_front_sensor_guard_sync", None) != expected_front_guard:
            return False
        if getattr(self, "_reverse_braking_sync", None) != expected_reverse_braking:
            return False
        if not bool(getattr(connection, "last_stop_acknowledged", False)):
            return False

        try:
            if self.firmware_safety_faults():
                return False
        except Exception:
            return False

        encoder_required = (
            bool(getattr(self.config, "ENCODER_MAP_ENABLED", False))
            or bool(getattr(self.config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False))
            or bool(getattr(self.config, "LANE_LOSS_PULSE_RECOVERY_ENABLED", False))
        )
        if encoder_required and not bool(getattr(self, "_encoder_telemetry_ready", False)):
            return False
        if (
            bool(getattr(self.config, "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED", False))
            and not bool(getattr(self, "_adaptive_mode_ready", False))
        ):
            return False
        return True

    def signal_left(self):
        self._send_command("left")

    def signal_right(self):
        self._send_command("right")
