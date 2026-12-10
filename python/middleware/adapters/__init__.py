"""Adapters that bridge existing robot hardware pipelines into middleware."""
from .camera import CameraFramePublisher, CameraPublishReceipt

__all__ = ["CameraFramePublisher", "CameraPublishReceipt"]
