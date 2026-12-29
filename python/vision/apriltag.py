import cv2
from cv2 import aruco
import logging

logger = logging.getLogger(__name__)


def roi_bounds(frame_shape, config, prefix="ST"):
    """Return a clamped (left, top, right, bottom) ROI in this frame's pixels."""
    height, width = frame_shape[:2]
    left = int(float(getattr(config, f"{prefix}_LEFT_ROI", 0.0)) * width)
    top = int(float(getattr(config, f"{prefix}_TOP_ROI", 0.0)) * height)
    right = int(float(getattr(config, f"{prefix}_RIGHT_ROI", 1.0)) * width)
    bottom = int(float(getattr(config, f"{prefix}_BOTTOM_ROI", 1.0)) * height)
    left = max(0, min(width, left))
    right = max(0, min(width, right))
    top = max(0, min(height, top))
    bottom = max(0, min(height, bottom))
    # Invalid/empty configured regions are represented as empty bounds.
    # The detector's normal empty-input path then reports no marker; a bad
    # optional ROI must not crash the City/Race control loop.
    return left, top, right, bottom


def crop_debug_frame_roi(debug_frame, source_frame, config, prefix="ST"):
    """Crop the debug canvas to match the detector's cropped source image.

    The detector draws in coordinates relative to its input image. Passing the
    full camera debug frame alongside a cropped detector input causes perfectly
    valid marker IDs to be drawn beside the wrong physical marker.
    """
    if debug_frame is None or source_frame is None:
        return None, None
    bounds = roi_bounds(debug_frame.shape, config, prefix=prefix)
    left, top, right, bottom = bounds
    return debug_frame[top:bottom, left:right].copy(), bounds


def merge_debug_frame_roi(debug_frame, roi_debug_frame, bounds):
    """Paste a detector's ROI-sized debug image back into the full debug frame."""
    if debug_frame is None or roi_debug_frame is None or bounds is None:
        return debug_frame
    left, top, right, bottom = bounds
    target = debug_frame[top:bottom, left:right]
    if target.size == 0:
        return debug_frame
    if roi_debug_frame.shape[:2] != target.shape[:2]:
        roi_debug_frame = cv2.resize(
            roi_debug_frame,
            (target.shape[1], target.shape[0]),
            interpolation=cv2.INTER_AREA,
        )
    debug_frame[top:bottom, left:right] = roi_debug_frame
    return debug_frame


def translate_apriltag_detections(detected_tags, offset_x=0, offset_y=0):
    """Translate detector-local tag geometry into full camera-frame pixels."""
    for tag in detected_tags or ():
        corners = tag.get("corners")
        if corners is None:
            continue
        corners[:, 0] += int(offset_x)
        corners[:, 1] += int(offset_y)
        min_x, max_x = corners[:, 0].min(), corners[:, 0].max()
        min_y, max_y = corners[:, 1].min(), corners[:, 1].max()
        tag["center"] = (
            float((min_x + max_x) / 2.0),
            float((min_y + max_y) / 2.0),
        )
        tag["coordinate"] = [
            (int(min_x), int(min_y)),
            (int(max_x), int(max_y)),
        ]
        tag["coordinate_space"] = "full_frame_pixels"
        tag["bbox_area"] = float(
            max(0.0, float(max_x - min_x))
            * max(0.0, float(max_y - min_y))
        )
    return detected_tags


class ApriltagDetector:
    def __init__(self, config):
        self.config = config
        
        self.aruco_dict = aruco.getPredefinedDictionary(aruco.DICT_APRILTAG_36h11)
        self.aruco_params = aruco.DetectorParameters()
        logger.info("ArUco AprilTag 36h11 dictionary initialized")

    def detect(self, frame, debug_frame):
        if frame is None or frame.size == 0:
            return [], frame, None, None

        h, w = frame.shape[:2]

        at_left_roi = getattr(self.config, 'AT_LEFT_ROI', 0.0)
        at_top_roi = getattr(self.config, 'AT_TOP_ROI', 0.0)
        at_right_roi = getattr(self.config, 'AT_RIGHT_ROI', 1.0)
        at_bottom_roi = getattr(self.config, 'AT_BOTTOM_ROI', 1.0)

        x1 = int(at_left_roi * w)
        y1 = int(at_top_roi * h)
        x2 = int(at_right_roi * w)
        y2 = int(at_bottom_roi * h)

        roi = frame[y1:y2, x1:x2]
        
        if roi.size == 0:
            return [], debug_frame, None, None

        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        _, gray_thr = cv2.threshold(gray, 220, 255, cv2.THRESH_BINARY)

        corners, ids, _ = aruco.detectMarkers(
            gray_thr,
            self.aruco_dict,
            parameters=self.aruco_params
        )

        detected_tags = []
        
        stream_mode = getattr(self.config, 'STREAM', False)
        debug_mode = getattr(self.config, 'DEBUG', False)
        show_debug = (stream_mode or debug_mode) and (debug_frame is not None)

        if ids is not None and len(corners) > 0:
            for i in range(len(corners)):
                c = corners[i][0]

                c_global = c.copy()
                c_global[:, 0] += x1
                c_global[:, 1] += y1

                min_x, max_x = c_global[:, 0].min(), c_global[:, 0].max()
                min_y, max_y = c_global[:, 1].min(), c_global[:, 1].max()

                center_x = (min_x + max_x) / 2
                center_y = (min_y + max_y) / 2

                bbox_area = max(0.0, float(max_x - min_x)) * max(
                    0.0, float(max_y - min_y)
                )
                tag = {
                    "id": int(ids[i][0]),
                    "corners": c_global,
                    "center": (center_x, center_y),
                    "coordinate": [
                        (int(min_x), int(min_y)),
                        (int(max_x), int(max_y)),
                    ],
                    "bbox_area": bbox_area,
                    "coordinate_space": "input_frame_pixels",
                }
                detected_tags.append(tag)

                if show_debug:
                    cv2.polylines(
                        debug_frame,
                        [c_global.astype(int)],
                        True,
                        (0, 255, 0),
                        2,
                    )
                    cv2.putText(
                        debug_frame,
                        f"ID:{tag['id']}",
                        (int(center_x), int(center_y)),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.5,
                        (0, 0, 255),
                        2,
                        cv2.LINE_AA,
                    )

        # The primary tag follows the same rule as sign detections: choose the
        # candidate with the largest axis-aligned bounding box, not contour
        # perimeter/shape area. The returned list still retains every marker.
        largest_tag = (
            max(detected_tags, key=lambda tag: tag["bbox_area"])
            if detected_tags else None
        )
        coor = largest_tag["coordinate"] if largest_tag is not None else None

        if show_debug:
            cv2.rectangle(debug_frame, (x1, y1), (x2, y2), (255, 0, 0), 2)

        return detected_tags, debug_frame, largest_tag, coor