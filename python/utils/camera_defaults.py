"""Shared camera defaults for City, Race, and calibration entry points.

Keep hardware/backend defaults in a dependency-light module so importing the
camera or calibration packages never needs to import a mode runtime.
"""

import os

CAM_WIDTH = 640
CAM_HEIGHT = 480

resize_width = 380
resize_height = 230

USBCAM_ADDR = 0
CAMERA_MODE = "picam"
CAMERA_FALLBACK_TO_OPENCV = False


# OpenCV USB-camera negotiation. MJPG lowers USB bandwidth on Windows webcams;
# unsupported formats are detected and the driver-native format is retained.
CAMERA_OPENCV_BACKEND = "auto"
CAMERA_FOURCC = "MJPG" if os.name == "nt" else ""
# Avoid nested OpenCV pools alongside the lane, camera and ONNX workers.
OPENCV_NUM_THREADS = 1
