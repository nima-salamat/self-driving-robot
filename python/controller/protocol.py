"""Parsing contracts for status, encoder, pulse-route, and RPM telemetry from the MCU."""

import math


class ControllerProtocolMixin:
    @staticmethod
    def parse_rpm_line(line):
        fields = str(line).split()
        if len(fields) != 4 or fields[0] != "RPM" or fields[2] != "PPR":
            return None
        try:
            rpm = float(fields[1])
            pulses_per_revolution = int(fields[3])
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(rpm) or pulses_per_revolution <= 0:
            return None
        return {
            "rpm": rpm,
            "pulses_per_revolution": pulses_per_revolution,
        }


    @staticmethod
    def parse_status_line(line):
        fields = str(line).split()
        # Older firmware reports six or seven fields. In those versions the
        # final field only indicates pulse ownership; it cannot distinguish a
        # hardcode route from an autonomous single-step pulse maneuver.
        if len(fields) == 6:
            try:
                pulse_owned = fields[5] == "1"
                return {
                    "lane": fields[0],
                    "motor_status": fields[1],
                    "right_ultrasonic_dist": float(fields[2]),
                    "left_ultrasonic_dist": float(fields[3]),
                    "side_ultrasonic_dist": None,
                    "arduino_fps": int(fields[4]),
                    "doing_hardcode": pulse_owned,
                    "pulse_motion_owned": pulse_owned,
                    "extended": False,
                }
            except (ValueError, OverflowError):
                return None
        if len(fields) < 7:
            return None

        try:
            pulse_owned = fields[6] == "1"
            base = {
                "lane": fields[0],
                "motor_status": fields[1],
                "right_ultrasonic_dist": float(fields[2]),
                "left_ultrasonic_dist": float(fields[3]),
                "side_ultrasonic_dist": float(fields[4]),
                "arduino_fps": int(fields[5]),
                # ODOM2 overwrites this with the exact queued hardcode state.
                "doing_hardcode": pulse_owned,
                "pulse_motion_owned": pulse_owned,
            }
        except (ValueError, OverflowError):
            return None

        if len(fields) == 7:
            base["extended"] = False
            return base

        if fields[7] == "ODOM1":
            # Backward-compatible ODOM1: cumulative signed pulses, raw segment
            # counter, servo command, epoch, then front/side sensor metadata.
            if len(fields) != 18:
                return None
            try:
                base.update({
                    "extended": True,
                    "telemetry_version": 1,
                    "signed_pulses": int(fields[8]),
                    "raw_count": int(fields[9]),
                    "servo": int(fields[10]),
                    "epoch": int(fields[11]),
                    "front_valid": fields[12] == "1",
                    "front_sequence": int(fields[13]),
                    "front_age_ms": int(fields[14]),
                    "side_valid": fields[15] == "1",
                    "side_sequence": int(fields[16]),
                    "side_age_ms": int(fields[17]),
                    "valid": True,
                })
            except (ValueError, OverflowError):
                return None
            return base

        if fields[7] != "ODOM2" or len(fields) != 26:
            return None

        # ODOM2 keeps every ODOM1 field in the same position, then appends:
        # sequence id, state (0 idle/1 active/2 complete/3 aborted), total
        # steps, completed steps, current one-based step, queued steps,
        # active-step pulse target, and active-step pulse progress.
        try:
            sequence_id = int(fields[18])
            sequence_state = int(fields[19])
            total_steps = int(fields[20])
            completed_steps = int(fields[21])
            current_step = int(fields[22])
            queued_steps = int(fields[23])
            step_target = int(fields[24])
            step_progress = int(fields[25])
            if (
                sequence_id < 0
                or sequence_state not in (0, 1, 2, 3)
                or min(total_steps, completed_steps, current_step, queued_steps,
                       step_target, step_progress) < 0
                or completed_steps > total_steps
                or current_step > total_steps
                or queued_steps > 16
                or step_progress > step_target
            ):
                return None
            base.update({
                "extended": True,
                "telemetry_version": 2,
                "signed_pulses": int(fields[8]),
                "raw_count": int(fields[9]),
                "servo": int(fields[10]),
                "epoch": int(fields[11]),
                "front_valid": fields[12] == "1",
                "front_sequence": int(fields[13]),
                "front_age_ms": int(fields[14]),
                "side_valid": fields[15] == "1",
                "side_sequence": int(fields[16]),
                "side_age_ms": int(fields[17]),
                "sequence_id": sequence_id,
                "sequence_state": sequence_state,
                "hardcode_sequence_active": sequence_state == 1,
                "hardcode_total_steps": total_steps,
                "hardcode_completed_steps": completed_steps,
                "hardcode_current_step": current_step,
                "hardcode_queued_steps": queued_steps,
                "hardcode_remaining_steps": max(0, total_steps - completed_steps),
                "active_step_target_pulses": step_target,
                "active_step_progress_pulses": step_progress,
                "active_step_remaining_pulses": max(0, step_target - step_progress),
                "doing_hardcode": sequence_state == 1,
                "valid": True,
            })
        except (ValueError, OverflowError):
            return None
        return base
