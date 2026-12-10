"""Controller motion methods backed by the sole Arduino connection owner."""
import time


class ControllerActuationMixin:
    def servo(self, angle: int):
        self._sync_connection_state()
        if self.motion_inhibited or self._motion_release_required:
            return False
        if angle < self.min_servo_angle:
            angle = self.min_servo_angle
        elif angle > self.max_servo_angle:
            angle = self.max_servo_angle

        return self._send_command(f"servo {angle}", expected_ack="SERVO_APPLIED")

    def motor(self, speed: int):
        if self.motion_inhibited:
            return False
        self._sync_connection_state()
        if self.motion_inhibited or self._motion_release_required:
            return False
        if speed > 255:
            speed = 255
        elif speed < -255:
            speed = -255

        if speed == 0:
            return self.stop()

        if speed != 0 and not self.without_arduino and not self.connection.connected:
            self.connection.send_command("stop\n")
            self.current_speed = 0
            self._last_motor_command_at = None
            return False

        now = time.monotonic()
        refresh_interval = max(
            0.0,
            float(getattr(self.config, "MOTOR_COMMAND_REFRESH_INTERVAL", 0.1)),
        )
        if (
            self.current_speed == speed
            and self._last_motor_command_at is not None
            and now - self._last_motor_command_at < refresh_interval
        ):
            return True

        success = self._send_command(f"motor {speed}", expected_ack="MOTOR_APPLIED")
        if success:
            self.current_speed = speed
            self._last_motor_command_at = time.monotonic()
        else:
            # Do not cache a command as applied when the serial transport failed.
            self.current_speed = 0
            self._last_motor_command_at = None
        return success

    def stop(self, reason=None):
        """Stop the robot and optionally record whether firmware confirmed it."""
        self.current_speed = 0
        self._motion_release_required = True
        self.last_angle = None
        self.current_angle = None
        self._last_motor_command_at = None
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
        if success:
            self.last_angle = angle
            self.current_angle = angle
        else:
            self.last_angle = None
            self.current_angle = None
        return success

    def set_speed(self, speed: int):
        return self.motor(speed)

    def forward(self, speed: int = None):
        if speed is None:
            speed = self.current_speed if self.current_speed > 0 else 150
        return self.motor(abs(speed))

    def backward(self, speed: int = None):
        if speed is None:
            speed = self.current_speed if self.current_speed < 0 else -150
        return self.motor(-abs(speed))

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
