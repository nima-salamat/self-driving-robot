"""Parsing contracts for status and encoder telemetry from the MCU."""


class ControllerProtocolMixin:
    @staticmethod
    def parse_status_line(line):
        fields = str(line).split()
        # The selected firmware reports seven legacy fields and may append
        # ODOM1 when encoder telemetry is explicitly enabled.
        if len(fields) == 6:
            try:
                return {
                    "lane": fields[0],
                    "motor_status": fields[1],
                    "right_ultrasonic_dist": float(fields[2]),
                    "left_ultrasonic_dist": float(fields[3]),
                    "side_ultrasonic_dist": None,
                    "arduino_fps": int(fields[4]),
                    "doing_hardcode": fields[5] == "1",
                    "extended": False,
                }
            except (ValueError, OverflowError):
                return None
        if len(fields) < 7:
            return None
        try:
            base = {
                "lane": fields[0], "motor_status": fields[1],
                "right_ultrasonic_dist": float(fields[2]),
                "left_ultrasonic_dist": float(fields[3]),
                "side_ultrasonic_dist": float(fields[4]),
                "arduino_fps": int(fields[5]),
                "doing_hardcode": fields[6] == "1",
            }
        except (ValueError, OverflowError):
            return None
        if len(fields) == 7:
            base["extended"] = False
            return base
        if len(fields) == 8 and fields[7].startswith("ODOM"):
            return None
        # ODOM1 fields: cumulative signed pulses, raw count, servo command,
        # epoch, front-valid, front-sequence, front-age-ms, rear-left-valid,
        # rear-left-sequence, rear-left-age-ms.
        if len(fields) != 18 or fields[7] != "ODOM1":
            return None
        try:
            base.update({
                "extended": True,
                "signed_pulses": int(fields[8]), "raw_count": int(fields[9]),
                "servo": int(fields[10]), "epoch": int(fields[11]),
                "front_valid": fields[12] == "1", "front_sequence": int(fields[13]),
                "front_age_ms": int(fields[14]),
                "side_valid": fields[15] == "1", "side_sequence": int(fields[16]),
                "side_age_ms": int(fields[17]),
            })
        except (ValueError, OverflowError):
            return None
        base["valid"] = True
        return base
