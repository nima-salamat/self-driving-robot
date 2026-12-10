"""PID steering updates and steering-specific output policy."""


class ControllerSteeringMixin:
    def update_kp(self, kp):
        self.pid.kp = kp

    def calculate_angle_by_error(self, error):
        if self.servo_direction == "rtl":
            steering_angle = self.servo_center - self.pid.update(error)
        else: # ltr
            steering_angle = self.servo_center + self.pid.update(error)

        steering_angle = int(max(self.min_servo_angle, min(self.max_servo_angle, steering_angle)))
        return steering_angle

    def set_angle_by_error(self, error, lane_type):
        self._sync_connection_state()
        if self.motion_inhibited:
            return False
        if lane_type == "none":
            # A short dropout needs no new servo write. Hold only a steering
            # value previously acknowledged by the firmware.
            self.pid.reset()
            return self.last_angle is not None
        return self.set_angle(self.calculate_angle_by_error(error))
