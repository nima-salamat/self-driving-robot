import json
import logging
import math
import os
from pathlib import Path

from traffic_sign_detector.area_filter import validate_sign_area_filter

logger = logging.getLogger(__name__)


RANGES = {
    "DELAY": (0.0, 1.0),
    "CONTROL_PERIOD": (0.001, 1.0),
    "SERIAL_TIMEOUT": (0.01, 5.0),
    "SERIAL_MAX_RETRIES": (1, 10),
    "SERIAL_STARTUP_WAIT": (0.0, 10.0),
    "SERIAL_REBOOT_WAIT": (0.0, 10.0),
    "SERIAL_RECONNECT_INTERVAL": (0.05, 10.0),
    "SERIAL_RECONNECT_TIMEOUT": (0.05, 5.0),
    "SERIAL_COMMAND_WRITE_TIMEOUT": (0.01, 0.2),
    "LANE_FRAME_MAX_AGE": (0.05, 1.0),
    "LANE_LOSS_MAX_SECONDS": (0.0, 1.0),
    "LANE_SINGLE_SPEED_FACTOR": (0.0, 1.0),
    "LANE_LOSS_SPEED_FACTOR": (0.0, 1.0),
    "LANE_RECOVERY_SPEED_STEP": (1, 255),
    "LANE_RESUME_FULL_FRAMES": (1, 30),
    "LANE_RESUME_SINGLE_FRAMES": (1, 30),
    "LANE_STARTUP_MIN_SPEED": (0, 160),
    "CONFIDENCE_SLOW_THRESHOLD": (0.0, 1.0),
    "CONFIDENCE_STOP_THRESHOLD": (0.0, 1.0),
    "OBSTACLE_TRIGGER_DISTANCE_CM": (0.1, 10000.0),
    "OBSTACLE_STOP_DISTANCE_CM": (0.1, 10000.0),
    "LANE_LOSS_RECOVERY_PULSES": (1, 10000),
    "LANE_LOSS_RECOVERY_SPEED": (1, 255),
    "LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S": (0.5, 20.0),
    "LANE_LOSS_RECOVERY_MAX_DURATION_S": (1.0, 120.0),
    "SERIAL_TELEMETRY_BUFFER_SIZE": (1, 1000),
    "SIGN_RESULT_MAX_AGE": (0.05, 10.0),
    "YOLO_INTRA_OP_THREADS": (1, 16),
    "STOP_COMMAND_REFRESH_INTERVAL": (0.05, 10.0),
    "KP": (-100.0, 100.0),
    "KI": (-100.0, 100.0),
    "KD": (-100.0, 100.0),
    "KT": (0.0, 10.0),
    "PID_MIN_DT": (0.0001, 1.0),
    "PID_MAX_DT": (0.001, 5.0),
    "PID_DERIVATIVE_FILTER": (0.0, 1.0),
    "CROSSWALK_VERTICAL_MIN_LINES": (0, 1000),
    "CROSSWALK_HORIZONTAL_MIN_LINES": (0, 1000),
    "CROSSWALK_CANNY_LOW_THRESHOLD": (0, 254),
    "CROSSWALK_CANNY_HIGH_THRESHOLD": (1, 255),
    "CROSSWALK_HOUGH_THRESHOLD": (1, 255),
    "CROSSWALK_HOUGH_MIN_LINE_LENGTH": (1, 500),
    "CROSSWALK_HOUGH_MAX_LINE_GAP": (0, 100),
    "CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG": (1, 44),
    "CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG": (1, 44),
    "CROSSWALK_MIN_LINE_LENGTH_RATIO": (0.01, 1.0),
    "CROSSWALK_MIN_LINE_LENGTH_PX": (1, 500),
    "CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO": (0.0, 1.0),
    "CROSSWALK_THRESHOLD": (0, 255),
    "BLSF_RANDOM_SEED": (0, 1000000),
    "BLSF_MIN_SEGMENT_LENGTH": (1.0, 500.0),
    "BLSF_ANGLE_LIMIT_DEG": (1.0, 89.0),
    "BLSF_STRAIGHT_BAND_DEG": (0.0, 30.0),
    "BLSF_MIN_ANGLE_VOTE": (0.0, 100000.0),
    "BLSF_MEDIAN_KERNEL": (3, 31),
    "BLSF_LOCAL_THRESHOLD": (0, 255),
    "BLSF_NUM_WINDOWS": (3, 40),
    "BLSF_WINDOW_WIDTH_FACTOR": (0.05, 1.0),
    "BLSF_RANSAC_ITERATIONS": (1, 1000),
    "BLSF_RANSAC_INLIER_THRESHOLD": (0.1, 100.0),
    "BLSF_MIN_FIT_POINTS": (3, 10000),
    "BLSF_DEFAULT_LANE_WIDTH": (0.05, 1.0),
    "BLSF_FALLBACK_HALF_LANE_WIDTH": (0.05, 0.5),
    "BLSF_STEERING_KP": (0.0, 5.0),
    "BLSF_STEERING_SMOOTHING": (0.0, 1.0),
    "BLSF_NO_LANE_STEERING": (0, 180),
    "MIN_SERVO_ANGLE": (0.0, 180.0),
    "MAX_SERVO_ANGLE": (0.0, 180.0),
    "SERVO_CENTER": (0.0, 180.0),
    "CAM_WIDTH": (32, 4096),
    "CAM_HEIGHT": (32, 4096),
    "resize_width": (32, 4096),
    "resize_height": (32, 4096),
    "SPEED": (-255, 255),
    "HARDCODE_SPEED": (0, 255),
    "MIN_FREE_DISK_MB": (0, 1024 * 1024),
    "STREAM_PORT": (1, 65535),
    "USBCAM_ADDR": (0, 64),
    "CAMERA_FPS": (1.0, 120.0),
    "TL_MIN_SATURATION": (0,255), "TL_MIN_VALUE": (0,255), "TL_MIN_CONTOUR_AREA": (0.0,1000000.0), "TL_MIN_ACTIVE_BRIGHTNESS": (0,255),
    "TL_CONFIRMATION_WINDOW": (1,100), "TL_CONFIRMATION_GREEN_REQUIRED": (1,100),
    "LANE_THRESHOLD": (0, 255),
    "HOUGH_THRESHOLD": (1, 255),
    "HOUGH_MIN_LINE_LENGTH": (1, 500),
    "HOUGH_MAX_LINE_GAP": (0, 100),
    "HOUGH_BLUR_KERNEL": (1, 15),
    "HALL_LINE_TRACKING_MAX_MISSED": (1, 12),
    "HALL_LINE_TRACKING_REACQUIRE_FRAMES": (1, 10),
}

BOOL_KEYS = {
    "WITHOUT_ARDUINO", "READ_ARDUINO_OUTPUT", "USE_PID", "AUTO_UPDATE_KP",
    "OLD_METHOD", "HOUGH_MORPH_CLOSE", "CW_OLD_METHOD",
    "USE_BEV", "DETECT_OBJECT", "STREAM", "DEBUG", "SHOW_FPS",
    "WITH_SIGN", "WITH_APRILTAG", "USE_SIGN", "RECORD_VIDEO", "TAKE_PICTURE",
    "STREAM_ALLOW_CONTROL", "PERFORMANCE", "CAMERA_FALLBACK_TO_OPENCV", "APPLY_CAMERA_CALIBRATION",
    "SEND_TRAFFIC_STOP_COMMAND", "TRAFFIC_LIGHTS_ENABLED", "TRAFFIC_LIGHT_WAIT_BEFORE_CHECK",
    "HALL_LINE_TRACKING_ENABLED", "CITY_CONTINUE_ON_LANE_LOSS",
    "LANE_LOSS_PULSE_RECOVERY_ENABLED", "CITY_FRONT_SENSOR_GUARD_ENABLED",
    "CITY_LANE_SAFETY_STOP_ENABLED", "RACE_LANE_SAFETY_STOP_ENABLED",
    "RACE_FRONT_SENSOR_GUARD_ENABLED", "CONFIDENCE_AWARE_ENABLED",
    "ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED",
    "CW_TRAPEZOID_MODE", "ST_TRAPEZOID_MODE", "OBJ_TRAPEZOID_MODE",
    "REVERSE_BRAKING_ENABLED", "SEND_AUTOMATIC_ARDUINO_COMMANDS",
    "ENCODER_MAP_ENABLED", "CHANGE_WITH_JSON", "RACE_START_ON_STOP_SIGN",
    "ROI_RESIZABLE", "SVM_TEMPORAL_TRACKING_ENABLED", "USE_ML_LANE_DETECTOR",
}

INT_KEYS = {
    "LANE_RECOVERY_SPEED_STEP", "LANE_RESUME_FULL_FRAMES",
    "LANE_RESUME_SINGLE_FRAMES", "LANE_STARTUP_MIN_SPEED",
    "LANE_LOSS_RECOVERY_PULSES", "LANE_LOSS_RECOVERY_SPEED",
    "SPEED", "HARDCODE_SPEED",
    "LANE_THRESHOLD", "HOUGH_THRESHOLD", "HOUGH_MIN_LINE_LENGTH",
    "HOUGH_MAX_LINE_GAP", "HOUGH_BLUR_KERNEL",
    "CROSSWALK_VERTICAL_MIN_LINES", "CROSSWALK_HORIZONTAL_MIN_LINES",
    "CROSSWALK_CANNY_LOW_THRESHOLD", "CROSSWALK_CANNY_HIGH_THRESHOLD",
    "CROSSWALK_HOUGH_THRESHOLD", "CROSSWALK_HOUGH_MIN_LINE_LENGTH",
    "CROSSWALK_HOUGH_MAX_LINE_GAP", "CROSSWALK_MIN_LINE_LENGTH_PX", "SERVO_CENTER",
    "HALL_LINE_TRACKING_MAX_MISSED", "HALL_LINE_TRACKING_REACQUIRE_FRAMES",
    "YOLO_INTRA_OP_THREADS", "CROSSWALK_THRESHOLD",
    "READ_SIGN_THRESHOLD", "TURN_RIGHT", "TURN_LEFT", "STRAIGHT", "STOP",
    "BLSF_RANDOM_SEED", "BLSF_MEDIAN_KERNEL", "BLSF_LOCAL_THRESHOLD",
    "BLSF_NUM_WINDOWS", "BLSF_RANSAC_ITERATIONS",
    "BLSF_MIN_FIT_POINTS", "BLSF_NO_LANE_STEERING",
}

NULLABLE_POSITIVE_NUMERIC_KEYS = frozenset({
    "OBSTACLE_LANE_WIDTH_CM",
    "OBSTACLE_ROBOT_WIDTH_CM",
    "OBSTACLE_CLEARANCE_CM",
})

PULSE_SEQUENCE_KEYS = frozenset({
    "OBSTACLE_LANE_LEFT_SEQUENCE", "OBSTACLE_LANE_RIGHT_SEQUENCE",
    "CITY_CROSSWALK_TURN_RIGHT_SEQUENCE", "CITY_CROSSWALK_TURN_LEFT_SEQUENCE",
    "CITY_CROSSWALK_STRAIGHT_SEQUENCE",
})

ROI_PREFIXES = ("RL", "LL", "ML", "MR", "CW", "ST", "OBJ", "AT", "TL")
ROI_COORDINATE_KEYS = frozenset(
    f"{prefix}_{edge}_ROI"
    for prefix in ROI_PREFIXES
    for edge in ("TOP", "BOTTOM", "LEFT", "RIGHT")
)


def validate_pulse_sequence(name, value):
    """Validate direction/PWM/pulses/servo command groups sent to Arduino."""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a command sequence string")
    sequence = value.strip()
    if not sequence or not sequence.isascii() or len(sequence) > 63:
        raise ValueError(
            f"{name} must contain 1-63 ASCII characters; the Arduino EEPROM "
            "lane-sequence field stores at most 63 characters"
        )
    parts = sequence.split()
    if len(parts) % 4 != 0 or len(parts) > 64:
        raise ValueError(f"{name} must contain groups of four tokens: f|b PWM PULSES SERVO")
    for offset in range(0, len(parts), 4):
        direction, raw_pwm, raw_pulses, raw_servo = parts[offset:offset + 4]
        if direction not in {"f", "b"}:
            raise ValueError(f"{name}: direction must be f (forward) or b (reverse)")
        if not all(part.isascii() and part.isdigit() for part in (raw_pwm, raw_pulses, raw_servo)):
            raise ValueError(f"{name}: PWM, pulse count and servo angle must be non-negative integers")
        pwm, pulses, servo = int(raw_pwm), int(raw_pulses), int(raw_servo)
        if not 0 <= pwm <= 255:
            raise ValueError(f"{name}: PWM must be between 0 and 255")
        if not 1 <= pulses <= 10000:
            raise ValueError(f"{name}: pulse count must be between 1 and 10000")
        if not 0 <= servo <= 180:
            raise ValueError(f"{name}: servo angle must be between 0 and 180")
    return sequence


def _validate(name, value):
    if name == "CAMERA_CONTROLS":
        allowed = {"ExposureTime", "AnalogueGain", "AeEnable", "AwbEnable"}
        if not isinstance(value, dict) or set(value) - allowed:
            raise ValueError("CAMERA_CONTROLS must contain only supported camera controls")
        normalized = {}
        for key, control in value.items():
            if key in {"AeEnable", "AwbEnable"}:
                if not isinstance(control, bool):
                    raise ValueError(f"{key} must be boolean")
                normalized[key] = control
            else:
                if isinstance(control, bool) or not isinstance(control, (int, float)) or not math.isfinite(control):
                    raise ValueError(f"{key} must be a finite number")
                normalized[key] = int(round(control)) if key == "ExposureTime" else float(control)
        if normalized.get("AeEnable") is True:
            normalized.pop("ExposureTime", None)
            normalized.pop("AnalogueGain", None)
        return normalized

    if name == "TARGET_PROCESSING_FPS":
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value <= 0):
            raise ValueError("TARGET_PROCESSING_FPS must be a positive finite number")
        return float(value)
    if name == "STREAM_JPEG_QUALITY":
        if isinstance(value, bool) or not isinstance(value, int) or not 30 <= value <= 100:
            raise ValueError("STREAM_JPEG_QUALITY must be an integer between 30 and 100")
        return value
    if name in {"CROSSWALK_SLEEP", "CROSSWALK_THRESH_SPEND"}:
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0):
            raise ValueError(f"{name} must be a finite non-negative number")
        return float(value)
    if name == "READ_SIGN_THRESHOLD":
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("READ_SIGN_THRESHOLD must be a non-negative integer")
    if name in {"TURN_RIGHT", "TURN_LEFT", "STRAIGHT", "STOP"}:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} AprilTag ID must be a non-negative integer")
    if name == "SERVO_DIRECTION":
        direction = str(value).strip().lower() if isinstance(value, str) else ""
        if direction not in {"ltr", "rtl"}:
            raise ValueError("SERVO_DIRECTION must be ltr or rtl")
        return direction
    if name == "LANE_ROI_MODE":
        geometry = str(value).strip().lower() if isinstance(value, str) else ""
        if geometry not in {"rectangle", "trapezoid"}:
            raise ValueError("LANE_ROI_MODE must be rectangle or trapezoid")
        return geometry
    if name == "RUN_LVL":
        level = str(value).strip().upper() if isinstance(value, str) else ""
        if level not in {"MOVE", "STOP"}:
            raise ValueError("RUN_LVL must be MOVE or STOP")
        return level
    if name == "CAMERA_CALIBRATION_FILE":
        from calibration.asset_store import calibration_path_from_reference
        calibration_path_from_reference(value, require_exists=False)
        return value
    if name in PULSE_SEQUENCE_KEYS:
        return validate_pulse_sequence(name, value)
    if name in {"ENCODER_PULSE_DISTANCE_CM", "ENCODER_WHEELBASE_CM"} | NULLABLE_POSITIVE_NUMERIC_KEYS:
        if value is None:
            return value
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f"{name} must be null or a positive finite number")
        return float(value)

    if name in {"ENCODER_ROAD_ANGLE_MIN_DEG", "ENCODER_ROAD_ANGLE_MAX_DEG"}:
        if value is None:
            return value
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or not -45.0 <= value <= 45.0):
            raise ValueError(f"{name} must be null or a finite angle between -45 and 45 degrees")

    if name in {
        "SIGN_AREA_FILTER_ENABLED",
        "SIGN_AREA_FILTER_TARGETS",
        "SIGN_AREA_MIN_PX2",
    }:
        return validate_sign_area_filter(name, value)

    if name in BOOL_KEYS and not isinstance(value, bool):
        raise ValueError(f"{name} must be boolean")
    if name in INT_KEYS and (not isinstance(value, int) or isinstance(value, bool)):
        raise ValueError(f"{name} must be an integer")
    if name in {"HOUGH_BLUR_KERNEL", "BLSF_MEDIAN_KERNEL"} and value % 2 == 0:
        raise ValueError(f"{name} must be an odd integer")

    if name in RANGES:
        low, high = RANGES[name]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f"{name} must be numeric")
        if not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")

    if name in ROI_COORDINATE_KEYS:
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or not 0.0 <= value <= 1.0):
            raise ValueError(f"{name} must be a finite number between 0 and 1")
        return float(value)
    if name.endswith("_WIDTH_FACTOR"):
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or not 0.0 <= value <= 1.0):
            raise ValueError(f"{name} must be a finite number between 0 and 1")
        return float(value)
    if name.startswith("BEV_SRC_"):
        if (not isinstance(value, (int, float)) or isinstance(value, bool)
                or not math.isfinite(value) or not -5.0 <= value <= 5.0):
            raise ValueError(f"{name} must be a finite number between -5 and 5")
        return float(value)
    if name in {"TL_CONFIRMATION_WINDOW","TL_CONFIRMATION_GREEN_REQUIRED"} and (not isinstance(value,int) or isinstance(value,bool)): raise ValueError(f"{name} must be an integer")
    if name in {"TL_RED_HSV_RANGES","TL_GREEN_HSV_RANGES"}:
        if not isinstance(value,(list,tuple)) or not value: raise ValueError(f"{name} must contain HSV ranges")
        for pair in value:
            if not isinstance(pair,(list,tuple)) or len(pair)!=2 or any(not isinstance(b,(list,tuple)) or len(b)!=3 or any(not isinstance(v,int) or isinstance(v,bool) or not 0<=v<=255 for v in b) for b in pair): raise ValueError(f"{name} entries must be lower/upper HSV integer triples")

    if name == "PID_MAX_DT" and value < 0.001:
        raise ValueError("PID_MAX_DT is too small")

    if name == "OUTPUT_LIMITS":
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError("OUTPUT_LIMITS must contain two numbers")
        if any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in value):
            raise ValueError("OUTPUT_LIMITS must contain numeric values")
        if value[0] >= value[1]:
            raise ValueError("OUTPUT_LIMITS minimum must be below maximum")

    if name == "BAUD_RATE":
        if not isinstance(value, int) or value <= 0:
            raise ValueError("BAUD_RATE must be a positive integer")

    if name == "SERIAL_PORT":
        if not isinstance(value, str) or not value.strip():
            raise ValueError("SERIAL_PORT must be a non-empty string")

    if name in {"OUTPUT_DIR", "STREAM_HOST"}:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")

    if name == "CAMERA_MODE" and value not in ("picam", "webcam", "opencv"):
        raise ValueError("CAMERA_MODE must be one of: picam, webcam, opencv")

    if name == "CITY_LANE_DETECTOR" and value not in ("default", "blsf-beta"):
        raise ValueError("CITY_LANE_DETECTOR must be one of: default, blsf-beta")

    if name == "SIGN_DETECTOR_METHOD":
        method = str(value).strip().lower() if isinstance(value, str) else ""
        if method not in {"svm", "yolo"}:
            raise ValueError("SIGN_DETECTOR_METHOD must be one of: svm, yolo")
        return method

    return value


# Recognized settings that can be valid without having a default attribute
# on every mode/config object. Keep this list explicit so arbitrary JSON names
# are not injected into module state, while shared optional settings remain loadable.
OPTIONAL_JSON_KEYS = {
    "TARGET_PROCESSING_FPS",
    "STREAM_JPEG_QUALITY",
    "SIGN_AREA_FILTER_ENABLED",
    "SIGN_AREA_FILTER_TARGETS",
    "SIGN_AREA_MIN_PX2",
    "USE_SIGN",
    "CAMERA_CONTROLS",
} | ROI_COORDINATE_KEYS


def _load_into(config_module, filename):
    """Validate a complete mode JSON overlay before mutating live config state."""
    if not os.path.exists(filename):
        return

    with open(filename, "r", encoding="utf-8") as handle:
        configs = json.load(handle)
    if not isinstance(configs, dict):
        raise ValueError(f"{filename} must contain a JSON object")

    validated = {}
    for name, value in configs.items():
        if not hasattr(config_module, name) and name not in OPTIONAL_JSON_KEYS:
            logger.warning(
                "Ignoring unknown configuration key %r in %s",
                name,
                filename,
            )
            continue
        normalized = _validate(name, value)
        validated[name] = normalized

    def effective(name, default=None):
        return validated[name] if name in validated else getattr(config_module, name, default)

    # Check every ROI as a rectangle after applying the overlay in memory.
    # This means a bad file cannot leave the module partially modified.
    for prefix in ROI_PREFIXES:
        names = {
            edge: f"{prefix}_{edge}_ROI"
            for edge in ("TOP", "BOTTOM", "LEFT", "RIGHT")
        }
        if not any(
            name in validated or hasattr(config_module, name)
            for name in names.values()
        ):
            continue

        coordinates = {}
        for edge, name in names.items():
            default = 0.0 if edge in {"TOP", "LEFT"} else 1.0
            raw = effective(name, default)
            if (not isinstance(raw, (int, float)) or isinstance(raw, bool)
                    or not math.isfinite(raw) or not 0.0 <= raw <= 1.0):
                raise ValueError(f"{name} must be a finite number between 0 and 1")
            coordinates[edge] = float(raw)
        if not coordinates["TOP"] < coordinates["BOTTOM"]:
            raise ValueError(f"{prefix} ROI requires TOP_ROI < BOTTOM_ROI")
        if not coordinates["LEFT"] < coordinates["RIGHT"]:
            raise ValueError(f"{prefix} ROI requires LEFT_ROI < RIGHT_ROI")

    marker_keys = {"WITH_SIGN", "WITH_APRILTAG", "USE_SIGN"} & set(validated)
    marker_name = None
    if marker_keys:
        sign = bool(effective("WITH_SIGN", False))
        tag = bool(effective("WITH_APRILTAG", False))
        legacy = bool(effective("USE_SIGN", False))
        if sign and tag:
            raise ValueError("WITH_SIGN and WITH_APRILTAG cannot both be true")
        if "WITH_SIGN" not in validated and "WITH_APRILTAG" not in validated and "USE_SIGN" in validated:
            marker_name = "sign" if legacy else "none"
        elif sign:
            marker_name = "sign"
        elif tag:
            marker_name = "apriltag"
        else:
            marker_name = "none"

    # AprilTag IDs drive direction/STOP branching. Duplicated IDs make a
    # physical tag ambiguous, so reject this configuration before mutation.
    if bool(effective("WITH_APRILTAG", False)):
        tag_ids = [
            effective(name, getattr(config_module, name, None))
            for name in ("TURN_RIGHT", "TURN_LEFT", "STRAIGHT", "STOP")
        ]
        if len(set(tag_ids)) != len(tag_ids):
            raise ValueError("AprilTag route IDs (TURN_RIGHT, TURN_LEFT, STRAIGHT, STOP) must be unique")

    if effective("CROSSWALK_CANNY_LOW_THRESHOLD", 100) >= effective("CROSSWALK_CANNY_HIGH_THRESHOLD", 150):
        raise ValueError("CROSSWALK_CANNY_HIGH_THRESHOLD must be greater than CROSSWALK_CANNY_LOW_THRESHOLD")

    if effective("TL_CONFIRMATION_GREEN_REQUIRED", 8) > effective("TL_CONFIRMATION_WINDOW", 10):
        raise ValueError("TL_CONFIRMATION_GREEN_REQUIRED cannot exceed TL_CONFIRMATION_WINDOW")

    servo_min = float(effective("MIN_SERVO_ANGLE", 55))
    servo_max = float(effective("MAX_SERVO_ANGLE", 125))
    servo_center = float(effective("SERVO_CENTER", 95))
    if not servo_min < servo_max or not servo_min < servo_center < servo_max:
        raise ValueError(
            "SERVO_CENTER must be strictly between MIN_SERVO_ANGLE and MAX_SERVO_ANGLE"
        )

    pid_min_dt = effective("PID_MIN_DT", 0.001)
    pid_max_dt = effective("PID_MAX_DT", 0.2)
    if pid_max_dt < pid_min_dt:
        raise ValueError("PID_MAX_DT must be greater than or equal to PID_MIN_DT")

    confidence_slow = effective("CONFIDENCE_SLOW_THRESHOLD", 0.65)
    confidence_stop = effective("CONFIDENCE_STOP_THRESHOLD", 0.30)
    if not 0.0 <= confidence_stop < confidence_slow <= 1.0:
        raise ValueError("confidence thresholds must satisfy 0 <= stop < slow <= 1")

    # Apply only after type/range/cross-field checks succeed.
    for name, value in validated.items():
        setattr(config_module, name, value)

    if marker_name is not None:
        from stream.capabilities import set_marker_mode
        set_marker_mode(config_module, marker_name)


def load():
    import base_config
    import modes.city.config_city as config_city
    import modes.race.config_race as config_race

    mode = str(getattr(base_config, "MODE", "city")).lower()
    profile = "race" if mode in {"race", "avis-race"} else "city"
    selected = getattr(base_config, "CONFIG_MODULE", None)
    config_module = selected if selected in (config_city, config_race) else (
        config_city if profile == "city" else config_race
    )
    filename = Path(base_config.BASE_DIR) / (profile + ".json")

    if getattr(config_module, "CHANGE_WITH_JSON", False):
        _load_into(config_module, str(filename))

    logger.info("Configuration profile %s loaded for mode %s: %s", profile, mode, filename)
