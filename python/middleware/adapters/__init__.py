"""Adapters that bridge existing robot hardware pipelines into middleware."""
from .camera import CameraFramePublisher, CameraPublishReceipt
from .camera_node import CameraNode
from .arduino_telemetry import ArduinoTelemetryNode
from .runtime_state import RuntimeStateSnapshotNode
from .perception import LanePerceptionNode, PhysicalPerceptionPipeline
from .detectors import (
    AprilTagDetectionClient, AprilTagDetectionNode, ObjectDetectionClient,
    ObjectDetectionNode, SignDetectionClient, SignDetectionNode,
    TrafficLightDetectionClient, TrafficLightDetectionNode,
)

__all__ = ["ArduinoTelemetryNode", "RuntimeStateSnapshotNode", "CameraFramePublisher", "CameraNode", "CameraPublishReceipt", "LanePerceptionNode", "PhysicalPerceptionPipeline", "AprilTagDetectionClient", "AprilTagDetectionNode", "ObjectDetectionClient", "ObjectDetectionNode", "SignDetectionClient", "SignDetectionNode", "TrafficLightDetectionClient", "TrafficLightDetectionNode"]
