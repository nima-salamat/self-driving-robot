"""Explicit schemas for message contracts used by the robot middleware."""
from .detectors import (
    AprilTagObservation, ImageDetectionRequest, ObjectDetectionObservation,
    SignDetectionCommand, SignDetectionObservation, TrafficLightObservation,
)
from .image import ImageFrame
from .hardware import ArduinoTelemetry
from .perception import LanePerception
from .state import OdometrySnapshot, SafetyStatus


_SCHEMA_DEFINITIONS = (
    ("hardware.arduino_telemetry", ArduinoTelemetry, ("header", "received_at_ns", "line", "parsed_status"), "monotonic timestamps in ns; ultrasonic distances in cm; encoder counts in pulses; servo is a firmware command", "serial status has no common sensor frame; individual sensor frames are unspecified"),
    ("state.odometry", OdometrySnapshot, ("header", "valid", "reason", "trajectory_available", "signed_pulses", "travel_cm", "signed_distance_cm", "x_cm", "y_cm", "heading_rad", "sample_age_s", "sample_timestamp_ns"), "distance in cm; heading in radians; sample age in seconds; encoder counts in pulses; sample timestamp in monotonic ns", "origin-relative estimated pose; not ground-truth localization"),
    ("safety.status", SafetyStatus, ("header", "arduino_enabled", "arduino_connected", "actuator_ready", "firmware_faults", "motion_inhibited", "inhibit_reason", "stop_acknowledged", "connection_generation"), "monotonic header timestamp; connection generation is a serial-session counter", "not spatial data"),
    ("sensor.image_frame", ImageFrame, ("header", "width", "height", "channels", "encoding", "data"), "pixels; width and height in px", "camera_optical_frame image pixels"),
    ("perception.lane", LanePerception, ("header", "steering_angle", "error", "lane_type", "perception_valid", "crosswalk", "kp", "details"), "steering_angle in servo degrees; error in image pixels", "camera_optical_frame image geometry"),
    ("detector.image_request", ImageDetectionRequest, ("header", "detector", "frame"), "image pixels", "camera_optical_frame"),
    ("detector.apriltag_observation", AprilTagObservation, ("header", "tag_count", "tags", "largest_tag", "coordinate"), "image pixels", "camera_optical_frame"),
    ("detector.traffic_light_observation", TrafficLightObservation, ("header", "color", "detections", "roi"), "image pixels", "camera_optical_frame"),
    ("detector.object_observation", ObjectDetectionObservation, ("header", "detected", "orange_percent", "component"), "orange_percent in percent; geometry in image pixels", "camera_optical_frame"),
    ("detector.sign_command", SignDetectionCommand, ("header", "operation", "confidence_threshold", "target_sign_types", "frame_captured_at", "max_age_s"), "timestamps in seconds", "camera_optical_frame"),
    ("detector.sign_observation", SignDetectionObservation, ("header", "request_id", "result", "submitted_at", "completed_at", "frame_captured_at"), "timestamps in seconds", "camera_optical_frame"),
)


def schema_options(message_type):
    """Return explicit endpoint schema identity for a registered message type."""
    for name, candidate, _fields, _units, _frame in _SCHEMA_DEFINITIONS:
        if candidate is message_type:
            return {"schema_name": name, "schema_version": "1.0"}
    raise LookupError(f"No middleware schema registered for {message_type.__name__}")


def register_message_schemas(registry):
    """Register the implemented application messages with their versioned contracts."""
    registered = []
    for name, message_type, fields, units, frame_semantics in _SCHEMA_DEFINITIONS:
        registered.append(registry.register(
            name, "1.0", message_type, fields=fields, units=units,
            frame_semantics=frame_semantics,
        ))
    return tuple(registered)


def create_schema_publisher(node, topic, message_type, **kwargs):
    return node.create_publisher(
        topic, message_type, **kwargs, **schema_options(message_type)
    )


def create_schema_subscription(node, topic, message_type, callback, **kwargs):
    return node.create_subscription(
        topic, message_type, callback, **kwargs, **schema_options(message_type)
    )
