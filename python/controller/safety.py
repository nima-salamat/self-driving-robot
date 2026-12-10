"""Host-side motion inhibition and firmware-acknowledged release rules."""


class ControllerSafetyMixin:
    def set_motion_inhibited(self, inhibited, reason=None):
        """Latch actuator commands off until an explicit successful release."""
        inhibited = bool(inhibited)
        reason = str(reason or "traffic_stop")

        if inhibited:
            self._motion_release_required = True
            if not self.motion_inhibited:
                self.current_speed = 0
                self._last_motor_command_at = None
                self.pid.reset()
            self.motion_inhibited = True
            self.motion_inhibit_reason = reason
            return True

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
        self.current_speed = 0
        self._last_motor_command_at = None
        self.pid.reset()
        return True

    def release_motion(self):
        self._sync_connection_state()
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
