"""Controller motion methods backed by the sole Arduino connection owner."""
import time


class ControllerActuationMixin:
    @property
    def current_speed(self):
        """Backward-compatible alias; physical controller state is stored as PWM."""
        return getattr(self, "current_pwm", 0)

    @current_speed.setter
    def current_speed(self, value):
        self.current_pwm = value

    def servo(self, angle: int):
        self._sync_connection_state()
        if self.motion_inhibited or self._motion_release_required:
            return False
        if angle < self.min_servo_angle:
            angle = self.min_servo_angle
        elif angle > self.max_servo_angle:
            angle = self.max_servo_angle

        self._last_command_deferred = False
        return self._send_command(f"servo {angle}", expected_ack="SERVO_APPLIED")

    def pwm(self, pwm: int):
        self._last_command_deferred = False
        self._sync_connection_state()
        sync_reverse_braking = getattr(self, "sync_reverse_braking", None)
        if callable(sync_reverse_braking) and not sync_reverse_braking():
            self.current_pwm = 0
            self._last_motor_command_at = None
            return False
        sync_front_guard = getattr(self, "sync_front_sensor_guard", None)
        if callable(sync_front_guard) and not sync_front_guard():
            self.current_pwm = 0
            self._last_motor_command_at = None
            return False
        if self.motion_inhibited or self._motion_release_required:
            return False
        if pwm > 255:
            pwm = 255
        elif pwm < -255:
            pwm = -255

        if pwm == 0:
            now = time.monotonic()
            refresh_interval = max(
                0.0,
                float(getattr(self.config, "MOTOR_COMMAND_REFRESH_INTERVAL", 0.0)),
            )
            if (
                self.current_pwm == 0
                and self._last_motor_command_at is not None
                and now - self._last_motor_command_at < refresh_interval
            ):
                return True
            command = "pwm 0"
            success = self._send_command(command, expected_ack="PWM_APPLIED")
            acknowledgement = getattr(
                self.connection, "last_confirmed_acknowledgement", None
            )
            if (
                not success
                and isinstance(acknowledgement, dict)
                and acknowledgement.get("command") == command
                and acknowledgement.get("status") == "BUSY_SEQUENCE"
            ):
                self._last_command_deferred = True
                return True
            self.current_pwm = 0
            self._last_motor_command_at = time.monotonic() if success else None
            self.last_motor_interlock = None
            self._last_motor_interlock_attempt_at = None
            return success

        now = time.monotonic()
        if pwm > 0 and getattr(self, "last_motor_interlock", None) == "front_sensor":
            retry_interval = max(
                0.05,
                float(getattr(self.config, "MOTOR_FRONT_SENSOR_RETRY_INTERVAL", 0.25)),
            )
            last_attempt = getattr(self, "_last_motor_interlock_attempt_at", None)
            if last_attempt is not None and now - last_attempt < retry_interval:
                return False

        if pwm != 0 and not self.without_arduino and not self.connection.connected:
            self.connection.send_command("stop\n")
            self.current_pwm = 0
            self._last_motor_command_at = None
            self.last_motor_interlock = None
            self._last_motor_interlock_attempt_at = None
            return False

        refresh_interval = max(
            0.0,
            float(getattr(self.config, "MOTOR_COMMAND_REFRESH_INTERVAL", 0.0)),
        )
        if (
            self.current_pwm == pwm
            and self._last_motor_command_at is not None
            and now - self._last_motor_command_at < refresh_interval
        ):
            return True

        command = f"pwm {pwm}"
        success = self._send_command(command, expected_ack="PWM_APPLIED")
        acknowledgement = getattr(
            self.connection, "last_confirmed_acknowledgement", None
        )
        is_sequence_busy = (
            not success
            and isinstance(acknowledgement, dict)
            and acknowledgement.get("command") == command
            and acknowledgement.get("status") == "BUSY_SEQUENCE"
        )
        if is_sequence_busy:
            self._last_command_deferred = True
            return True

        is_front_sensor_block = (
            not success
            and pwm > 0
            and isinstance(acknowledgement, dict)
            and acknowledgement.get("command") == command
            and acknowledgement.get("status") == "FRONT_SENSOR_BLOCKED"
        )

        if success:
            self.current_pwm = pwm
            self._last_motor_command_at = time.monotonic()
            self.last_motor_interlock = None
            self._last_motor_interlock_attempt_at = None
        elif is_front_sensor_block:
            # The MCU did receive and reject this exact command for a known
            # sensor interlock. Keep the robot stopped, but don't turn this
            # expected safety hold into a permanent host actuator fault.
            self.current_pwm = 0
            self._last_motor_command_at = None
            self.last_motor_interlock = "front_sensor"
            self._last_motor_interlock_attempt_at = now
        else:
            # Transport errors and all other firmware rejections remain hard
            # actuator failures and are handled by the mode's fail-safe path.
            self.current_pwm = 0
            self._last_motor_command_at = None
            self.last_motor_interlock = None
            self._last_motor_interlock_attempt_at = None
        return success

    def motor(self, speed: int):
        """Legacy Python API alias; new code should call pwm()."""
        return self.pwm(speed)

    def set_pwm(self, pwm: int):
        return self.pwm(pwm)

    def set_speed(self, speed: int):
        """Legacy Python API alias; new code should call set_pwm()."""
        return self.set_pwm(speed)

    def forward(self, pwm: int = None):
        if pwm is None:
            pwm = self.current_pwm if self.current_pwm > 0 else 150
        return self.pwm(abs(pwm))

    def backward(self, pwm: int = None):
        if pwm is None:
            pwm = self.current_pwm if self.current_pwm < 0 else -150
        return self.pwm(-abs(pwm))

    def stop(self, reason=None):
        """Stop the robot and optionally record whether firmware confirmed it."""
        self._sync_connection_state()
        sync_reverse_braking = getattr(self, "sync_reverse_braking", None)
        if callable(sync_reverse_braking) and not sync_reverse_braking():
            return False
        self.current_pwm = 0
        self._motion_release_required = True
        self.last_angle = None
        self.current_angle = None
        self._last_motor_command_at = None
        self.last_motor_interlock = None
        self._last_motor_interlock_attempt_at = None
        self.pid.reset()
        if not self.without_arduino:
            invalidate_stop_ack = getattr(
                self.connection, "invalidate_stop_acknowledgement", None
            )
            if callable(invalidate_stop_ack):
                invalidate_stop_ack()
        confirmed = self._send_command("stop", expected_ack="STOPPED")
        if reason is not None:
            self.record_event(
                "stop" if confirmed else "stop_unconfirmed",
                {"reason": str(reason), "firmware_acknowledged": bool(confirmed)},
            )
        return confirmed

    def set_angle(self, angle: int):
        self._sync_connection_state()
        if self.motion_inhibited or self._motion_release_required:
            return False
        angle = max(self.min_servo_angle, min(self.max_servo_angle, angle))
        if self.last_angle == angle:
            return True

        success = self.servo(angle)
        acknowledgement = getattr(
            self.connection, "last_confirmed_acknowledgement", None
        )
        if (
            not success
            and isinstance(acknowledgement, dict)
            and acknowledgement.get("command") == f"servo {angle}"
            and acknowledgement.get("status") == "BUSY_SEQUENCE"
        ):
            self._last_command_deferred = True
            return True
        if success:
            self.last_angle = angle
            self.current_angle = angle
        else:
            self.last_angle = None
            self.current_angle = None
        return success

    def forward_pulse(self, s, event="forward_pulse", metadata=None):
        self._sync_connection_state()
        if self.motion_inhibited or self._motion_release_required:
            return False
        return self._send_command(
            s,
            event=event,
            record_motion=True,
            metadata=metadata,
            expected_ack="PULSE_ACCEPTED",
        )

    def backward_pulse(self, s, event="backward_pulse", metadata=None):
        self._sync_connection_state()
        if self.motion_inhibited or self._motion_release_required:
            return False
        return self._send_command(
            s,
            event=event,
            record_motion=True,
            metadata=metadata,
            expected_ack="PULSE_ACCEPTED",
        )

    def read(self):
        """
            read data from arduino . . .
        """
        command = self.connection.read_command().strip()
        if not command:
            return {}

        commands = command.split()
        return self.parse_status_line(command) or {}
