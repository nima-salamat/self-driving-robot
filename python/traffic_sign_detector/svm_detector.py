from __future__ import annotations

import logging
import os
from pathlib import Path

import cv2
import numpy as np

try:
    from base_config import BASE_DIR
except ImportError:
    BASE_DIR = Path(__file__).resolve().parents[1]

from train_sign_detector.classification import (
    LEGACY_FEATURE_VERSION,
    extract_features,
    load_model_metadata,
    model_feature_version,
)
from train_sign_detector.labels import SIGN_LABELS, SIGN_NAMES


logger = logging.getLogger(__name__)


class TrafficSignDetector:
    """Colour-proposal + HOG/HSV classifier for the project's six sign labels."""

    def __init__(self, model_path=None):
        self.SIGNS = list(SIGN_NAMES)
        self.count = 0
        self.clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))

        self.model_file = (
            Path(BASE_DIR) / "assets" / "svm_model.xml"
            if model_path is None else Path(model_path)
        )
        self.model = None
        self.model_type = None
        self.feature_version = LEGACY_FEATURE_VERSION

        if self.model_file.exists():
            try:
                self.model = cv2.ml.SVM_load(str(self.model_file))
                self.model_type = "svm"
            except Exception:
                try:
                    self.model = cv2.ml.RTrees_load(str(self.model_file))
                    self.model_type = "rtrees"
                except Exception as exc:
                    logger.warning(
                        "Could not load traffic-sign model %s: %s",
                        self.model_file,
                        exc,
                    )
        else:
            legacy_path = Path(BASE_DIR) / "rf_model.xml"
            if legacy_path.exists():
                try:
                    self.model = cv2.ml.RTrees_load(str(legacy_path))
                    self.model_file = legacy_path
                    self.model_type = "rtrees"
                except Exception as exc:
                    logger.warning("Could not load legacy traffic-sign model: %s", exc)

        if self.model is not None:
            metadata = load_model_metadata(self.model_file)
            metadata_path = self.model_file.with_suffix(
                self.model_file.suffix + ".metadata.json"
            )
            if metadata_path.exists() and metadata is None:
                logger.error(
                    "Rejecting traffic-sign model with unreadable metadata: %s",
                    metadata_path,
                )
                self.model = None
            elif metadata is not None:
                try:
                    mapping = {
                        int(key): value
                        for key, value in metadata.get("class_mapping", {}).items()
                    }
                except (AttributeError, TypeError, ValueError):
                    mapping = {}
                expected_type = metadata.get("model_type")
                valid = (
                    expected_type == self.model_type
                    and mapping == SIGN_LABELS
                    and metadata.get("feature_version", LEGACY_FEATURE_VERSION)
                    in {
                        LEGACY_FEATURE_VERSION,
                        "hs-hist-hog-clahe-v2",
                    }
                )
                if not valid:
                    logger.error(
                        "Rejecting traffic-sign model with incompatible metadata: %s",
                        self.model_file,
                    )
                    self.model = None
                else:
                    self.feature_version = model_feature_version(self.model_file)
            else:
                # The checked-in Random Trees model predates feature metadata and
                # was trained with the original 580-value feature vector.
                self.feature_version = LEGACY_FEATURE_VERSION

        if self.model is None:
            logger.warning(
                "Traffic-sign model unavailable or incompatible: %s",
                self.model_file,
            )
        else:
            logger.info(
                "Loaded traffic-sign %s model using feature contract %s",
                self.model_type,
                self.feature_version,
            )

    def extract_features(self, image):
        return extract_features(image, self.feature_version)

    def get_label(self, image):
        if self.model is None or image is None or getattr(image, "size", 0) == 0:
            return 0
        try:
            features = self.extract_features(image)
            _, result = self.model.predict(
                np.asarray([features], dtype=np.float32)
            )
            label = int(result[0][0])
            return label if label in SIGN_LABELS else 0
        except Exception:
            logger.exception("Traffic-sign prediction failed")
            return 0

    def get_roi(self, frame):
        height, _width = frame.shape[:2]
        return int(height * 0.10), max(int(height * 0.10) + 1, int(height * 0.80))

    def apply_clahe(self, image):
        lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
        luminance, a_channel, b_channel = cv2.split(lab)
        enhanced = self.clahe.apply(luminance)
        return cv2.cvtColor(
            cv2.merge((enhanced, a_channel, b_channel)),
            cv2.COLOR_LAB2BGR,
        )

    def extract_color_and_edge_mask(self, image):
        """Create filled colour regions for candidate extraction.

        The previous edge-intersection mask retained only thin Canny contours.
        Its contour area was therefore not a stable estimate of sign size.
        """
        enhanced = self.apply_clahe(image)
        hsv = cv2.cvtColor(enhanced, cv2.COLOR_BGR2HSV)

        red_low = cv2.inRange(
            hsv, np.array([0, 45, 28]), np.array([12, 255, 255])
        )
        red_high = cv2.inRange(
            hsv, np.array([168, 45, 28]), np.array([180, 255, 255])
        )
        blue = cv2.inRange(
            hsv, np.array([92, 45, 28]), np.array([145, 255, 255])
        )
        colour_mask = cv2.bitwise_or(cv2.bitwise_or(red_low, red_high), blue)

        close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
        open_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        colour_mask = cv2.morphologyEx(
            colour_mask, cv2.MORPH_CLOSE, close_kernel, iterations=1
        )
        colour_mask = cv2.morphologyEx(
            colour_mask, cv2.MORPH_OPEN, open_kernel, iterations=1
        )
        return colour_mask

    @staticmethod
    def _intersection_over_union(first, second):
        ax1, ay1, ax2, ay2 = first
        bx1, by1, bx2, by2 = second
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        intersection = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        if not intersection:
            return 0.0
        first_area = max(0, ax2 - ax1) * max(0, ay2 - ay1)
        second_area = max(0, bx2 - bx1) * max(0, by2 - by1)
        union = first_area + second_area - intersection
        return intersection / union if union else 0.0

    def find_sign_candidates(self, image, original_image, mask, offset_y=0):
        """Return multiple plausible crops instead of only the largest contour."""
        contours, _ = cv2.findContours(
            mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        image_height, image_width = image.shape[:2]
        minimum_area = max(70, int(image_height * image_width * 0.00006))
        minimum_dimension = max(10, int(min(image_height, image_width) * 0.012))
        candidates = []

        for contour in contours:
            area = float(cv2.contourArea(contour))
            if area < minimum_area:
                continue

            x, y, width, height = cv2.boundingRect(contour)
            if width < minimum_dimension or height < minimum_dimension:
                continue

            aspect_ratio = width / float(height)
            if aspect_ratio < 0.50 or aspect_ratio > 1.70:
                continue

            hull_area = float(cv2.contourArea(cv2.convexHull(contour)))
            if hull_area <= 0:
                continue
            solidity = area / hull_area
            fill_ratio = area / float(width * height)
            if solidity < 0.52 or fill_ratio < 0.18:
                continue

            pad_x = max(3, int(round(width * 0.10)))
            pad_y = max(3, int(round(height * 0.10)))
            left = max(0, x - pad_x)
            top = max(0, y - pad_y)
            right = min(image_width, x + width + pad_x)
            bottom = min(image_height, y + height + pad_y)

            real_top = max(0, top + int(offset_y))
            real_bottom = min(original_image.shape[0], bottom + int(offset_y))
            real_left = max(0, left)
            real_right = min(original_image.shape[1], right)
            if real_right <= real_left or real_bottom <= real_top:
                continue

            coordinate = (real_left, real_top, real_right, real_bottom)
            crop = original_image[real_top:real_bottom, real_left:real_right]
            if crop.size == 0:
                continue

            if any(
                self._intersection_over_union(coordinate, previous["bounds"]) > 0.68
                for previous in candidates
            ):
                continue
            candidates.append({
                "bounds": coordinate,
                "coordinate": [(real_left, real_top), (real_right, real_bottom)],
                "crop": crop.copy(),
                "area": area,
            })

        candidates.sort(key=lambda item: item["area"], reverse=True)
        return candidates[:30]

    def find_robust_signs(self, image, original_image, mask, offset_y):
        """Compatibility helper returning the largest proposal, if any."""
        candidates = self.find_sign_candidates(
            image, original_image, mask, offset_y
        )
        if not candidates:
            return None, None
        return candidates[0]["crop"], candidates[0]["coordinate"]

    def process_frame(
        self,
        original_image,
        debug_frame=None,
        confidence_threshold=None,
        target_sign_types=None,
    ):
        """Classify every plausible proposal and expose all accepted detections.

        OpenCV multi-class SVM decision values are not calibrated probabilities;
        confidence_threshold is accepted for adapter compatibility but is not
        falsely presented as a probability cutoff.
        """
        self.count += 1
        empty_result = {
            "coordinate": None,
            "binary_mask": None,
            "sign_type": -1,
            "confidence": None,
            "text": "",
            "detections": [],
            "candidate_count": 0,
            "model_type": self.model_type,
            "debug_frame": debug_frame,
        }
        if (
            original_image is None
            or getattr(original_image, "size", 0) == 0
            or getattr(original_image, "ndim", 0) != 3
            or original_image.shape[2] != 3
        ):
            return empty_result

        top_y, bottom_y = self.get_roi(original_image)
        roi_frame = original_image[top_y:bottom_y, :]
        if roi_frame.size == 0:
            return empty_result

        binary_mask = self.extract_color_and_edge_mask(roi_frame)
        candidates = self.find_sign_candidates(
            roi_frame, original_image, binary_mask, top_y
        )
        allowed = (
            None if target_sign_types is None
            else {int(value) for value in target_sign_types}
        )

        detections = []
        for candidate in candidates:
            sign_type = self.get_label(candidate["crop"])
            if sign_type <= 0 or sign_type not in SIGN_LABELS:
                continue
            if allowed is not None and sign_type not in allowed:
                continue
            detections.append({
                "coordinate": candidate["coordinate"],
                "sign_type": sign_type,
                "text": SIGN_LABELS[sign_type],
                "area": candidate["area"],
            })

        full_mask = np.zeros(original_image.shape[:2], dtype=np.uint8)
        full_mask[top_y:bottom_y, :] = binary_mask

        primary = max(detections, key=lambda item: item["area"]) if detections else None
        if debug_frame is not None:
            for detection in detections:
                first, second = detection["coordinate"]
                cv2.rectangle(debug_frame, first, second, (0, 255, 0), 2)
                cv2.putText(
                    debug_frame,
                    detection["text"],
                    (first[0], max(15, first[1] - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (0, 255, 0),
                    2,
                    cv2.LINE_AA,
                )

        return {
            "coordinate": primary["coordinate"] if primary else None,
            "binary_mask": full_mask,
            "sign_type": primary["sign_type"] if primary else -1,
            "confidence": None,
            "text": primary["text"] if primary else "",
            "detections": detections,
            "candidate_count": len(candidates),
            "model_type": self.model_type,
            "debug_frame": debug_frame,
        }
