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
            # Once a steering angle has been acknowledged, a dropout needs no
            # new servo write. If no lane has ever been acquired, explicitly
            # establish the configured center before a mode that permits
            # reduced-speed no-lane driving can proceed.
            self.pid.reset()
            if self.last_angle is not None:
                return True
            fallback_angle = (
                self.current_angle
                if self.current_angle is not None
                else self.servo_center
            )
            return self.set_angle(fallback_angle)
        return self.set_angle(self.calculate_angle_by_error(error))
