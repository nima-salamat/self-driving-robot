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
from train_sign_detector.open_set import classify_with_envelope, load_calibration
from traffic_sign_detector.temporal_tracker import TemporalSignTracker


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
        self.rejection_calibration = None
        self.rejection_enabled = False
        self.rejection_status = "legacy model: open-set rejection unavailable"
        self.hide_rejected_debug = False
        self._temporal_tracker = TemporalSignTracker()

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

        metadata = None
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
            if self.model_type == "svm" and metadata is not None:
                self.rejection_calibration = load_calibration(
                    self.model_file,
                    metadata,
                )
                if self.rejection_calibration is not None:
                    self.rejection_enabled = True
                    self.rejection_status = "open-set rejection enabled"
                else:
                    self.rejection_status = (
                        "model has no valid open-set artifact; retrain to enable rejection"
                    )
                    logger.warning(
                        "Traffic-sign SVM has no valid open-set calibration: %s",
                        self.model_file,
                    )
            logger.info(
                "Loaded traffic-sign %s model using feature contract %s (%s)",
                self.model_type,
                self.feature_version,
                self.rejection_status,
            )

    def set_debug_overlay_options(self, *, hide_rejected=False):
        """Hide rejected SVM annotations only; preserve all detector decisions."""
        self.hide_rejected_debug = bool(hide_rejected)

    def extract_features(self, image):
        return extract_features(image, self.feature_version)

    def _predict_features(self, image):
        if self.model is None or image is None or getattr(image, "size", 0) == 0:
            return 0, None
        try:
            features = self.extract_features(image)
            _, result = self.model.predict(
                np.asarray([features], dtype=np.float32)
            )
            label = int(result[0][0])
            return (label if label in SIGN_LABELS else 0), features
        except Exception:
            logger.exception("Traffic-sign prediction failed")
            return 0, None

    def get_label(self, image):
        """Return the raw closed-set prediction for backwards compatibility."""
        label, _features = self._predict_features(image)
        return label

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

            candidates.append({
                "bounds": coordinate,
                "coordinate": [(real_left, real_top), (real_right, real_bottom)],
                "crop": crop.copy(),
                "area": area,
                "aspect_ratio": float(aspect_ratio),
                "solidity": float(solidity),
                "fill_ratio": float(fill_ratio),
            })

        # Apply NMS after sorting by area. Contour enumeration order is not a
        # reliable priority and must not let a small fragment suppress a sign.
        candidates.sort(key=lambda item: item["area"], reverse=True)
        selected = []
        for candidate in candidates:
            if any(
                self._intersection_over_union(
                    candidate["bounds"], previous["bounds"]
                ) > 0.68
                for previous in selected
            ):
                continue
            selected.append(candidate)
            if len(selected) >= 30:
                break
        return selected

    def find_robust_signs(self, image, original_image, mask, offset_y):
        """Compatibility helper returning the largest proposal, if any."""
        candidates = self.find_sign_candidates(
            image, original_image, mask, offset_y
        )
        if not candidates:
            return None, None
        return candidates[0]["crop"], candidates[0]["coordinate"]

    def reset_temporal_tracking(self):
        """Clear short-lived sign tracks after an explicit runtime reset."""
        tracker = getattr(self, "_temporal_tracker", None)
        if tracker is not None:
            tracker.reset()

    def process_frame(
        self,
        original_image,
        debug_frame=None,
        confidence_threshold=None,
        target_sign_types=None,
    ):
        """Classify proposals, reject novelties, then confirm persistent tracks.

        SVM decision values are not calibrated probabilities. Temporal tracking
        uses only accepted boxes and a bounded 2-of-3 observation window.
        """
        self.count += 1
        tracker = getattr(self, "_temporal_tracker", None)
        if tracker is None:
            tracker = TemporalSignTracker()
            self._temporal_tracker = tracker

        empty_result = {
            "coordinate": None, "binary_mask": None, "sign_type": -1,
            "confidence": None, "text": "", "detections": [],
            "candidate_count": 0, "rejected_count": 0, "pending_count": 0,
            "candidate_diagnostics": [],
            "rejection_enabled": bool(getattr(self, "rejection_enabled", False)),
            "temporal_tracking_enabled": True, "temporal_pending_stop": False,
            "model_type": getattr(self, "model_type", None), "debug_frame": debug_frame,
        }
        if (
            original_image is None
            or getattr(original_image, "size", 0) == 0
            or getattr(original_image, "ndim", 0) != 3
            or original_image.shape[2] != 3
        ):
            tracker.update([])
            return empty_result

        top_y, bottom_y = self.get_roi(original_image)
        roi_frame = original_image[top_y:bottom_y, :]
        if roi_frame.size == 0:
            tracker.update([])
            return empty_result

        binary_mask = self.extract_color_and_edge_mask(roi_frame)
        candidates = self.find_sign_candidates(roi_frame, original_image, binary_mask, top_y)
        allowed = None if target_sign_types is None else {int(value) for value in target_sign_types}

        candidate_diagnostics, tracking_inputs = [], []
        unconfirmed_stop_candidate = False
        for index, candidate in enumerate(candidates):
            raw_label, features = self._predict_features(candidate["crop"])
            predicted_text = SIGN_LABELS.get(raw_label, "UNKNOWN")
            crop_hsv = cv2.cvtColor(candidate["crop"], cv2.COLOR_BGR2HSV)
            hue, saturation, value = cv2.split(crop_hsv)
            red_pixels = (
                ((hue <= 12) | (hue >= 168)) & (saturation >= 45) & (value >= 28)
            )
            blue_pixels = (
                (hue >= 92) & (hue <= 145) & (saturation >= 45) & (value >= 28)
            )
            pixel_count = max(1, int(hue.size))
            red_fraction = float(np.count_nonzero(red_pixels) / pixel_count)
            blue_fraction = float(np.count_nonzero(blue_pixels) / pixel_count)
            if red_fraction >= 0.20 and red_fraction > blue_fraction * 1.25:
                dominant_color = "red"
            elif blue_fraction >= 0.20 and blue_fraction > red_fraction * 1.25:
                dominant_color = "blue"
            elif red_fraction >= 0.12 or blue_fraction >= 0.12:
                dominant_color = "mixed"
            else:
                dominant_color = "other"

            if getattr(self, "rejection_enabled", False) and features is not None:
                decision = classify_with_envelope(features, raw_label, self.rejection_calibration)
            else:
                decision = {
                    "accepted": raw_label > 0, "reason": "calibration_unavailable",
                    "nearest_label": None, "distance": None, "threshold": None,
                    "distance_ratio": None,
                }

            accepted = bool(decision["accepted"] and raw_label > 0)
            reason = decision["reason"]
            if raw_label == 0:
                accepted, reason = False, "background_class"
            elif allowed is not None and raw_label not in allowed:
                accepted, reason = False, "filtered_by_target_sign_types"

            diagnostic = {
                "index": int(index), "coordinate": candidate["coordinate"],
                "predicted_label": int(raw_label), "predicted_text": predicted_text,
                # accepted is the open-set decision; detections are temporally gated.
                "accepted": accepted, "open_set_accepted": accepted,
                "temporal_confirmed": False, "temporal_status": "not_tracked",
                "temporal_hits": 0, "track_id": None, "rejection_reason": reason,
                "nearest_label": decision["nearest_label"],
                "nearest_text": (
                    SIGN_LABELS.get(int(decision["nearest_label"]), "UNKNOWN")
                    if decision["nearest_label"] is not None else None
                ),
                "distance": decision["distance"], "threshold": decision["threshold"],
                "distance_ratio": decision["distance_ratio"],
                "area": float(candidate["area"]), "aspect_ratio": candidate["aspect_ratio"],
                "solidity": candidate["solidity"], "fill_ratio": candidate["fill_ratio"],
                "dominant_color": dominant_color, "red_fraction": red_fraction,
                "blue_fraction": blue_fraction,
                "mean_saturation": float(np.mean(saturation)),
                "mean_value": float(np.mean(value)),
            }
            candidate_diagnostics.append(diagnostic)
            if accepted:
                tracking_inputs.append({
                    "coordinate": candidate["coordinate"],
                    "sign_type": raw_label,
                    "diagnostic_index": index,
                })
            elif raw_label == 1:
                unconfirmed_stop_candidate = True

        track_results = tracker.update(tracking_inputs)
        detections, pending_count = [], 0
        confirmed_stop = False
        for item, state in zip(tracking_inputs, track_results):
            diagnostic = candidate_diagnostics[item["diagnostic_index"]]
            diagnostic.update({
                "track_id": state["track_id"], "temporal_hits": state["hits"],
                "temporal_confirmed": bool(state["confirmed"]),
                "temporal_status": state["status"],
            })
            if not state["confirmed"]:
                pending_count += 1
                if item["sign_type"] == 1:
                    unconfirmed_stop_candidate = True
                continue
            detections.append({
                "coordinate": item["coordinate"], "sign_type": item["sign_type"],
                "text": diagnostic["predicted_text"], "area": diagnostic["area"],
                "novelty_ratio": diagnostic["distance_ratio"],
                "track_id": state["track_id"], "temporal_hits": state["hits"],
            })
            if item["sign_type"] == 1:
                confirmed_stop = True

        temporal_pending_stop = unconfirmed_stop_candidate and not confirmed_stop

        if debug_frame is not None:
            for candidate, diagnostic in zip(candidates, candidate_diagnostics):
                open_set_accepted = bool(diagnostic["open_set_accepted"])
                temporal_confirmed = bool(diagnostic["temporal_confirmed"])
                if not open_set_accepted and bool(getattr(self, "hide_rejected_debug", False)):
                    continue
                first, second = candidate["coordinate"]
                if temporal_confirmed:
                    color, detail = (0, 210, 0), f"ACCEPT {diagnostic['predicted_text']}"
                elif open_set_accepted:
                    color, detail = (0, 200, 255), f"PENDING {diagnostic['predicted_text']}"
                else:
                    color, detail = (0, 165, 255), f"REJECT {diagnostic['predicted_text']}"
                ratio = diagnostic["distance_ratio"]
                if ratio is not None:
                    detail += f" {float(ratio):.2f}x"
                cv2.rectangle(debug_frame, first, second, color, 2)
                cv2.putText(
                    debug_frame, detail, (first[0], max(15, first[1] - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.48, color, 2, cv2.LINE_AA,
                )

        full_mask = np.zeros(original_image.shape[:2], dtype=np.uint8)
        full_mask[top_y:bottom_y, :] = binary_mask
        primary = max(detections, key=lambda item: item["area"]) if detections else None
        return {
            "coordinate": primary["coordinate"] if primary else None,
            "binary_mask": full_mask,
            "sign_type": primary["sign_type"] if primary else -1,
            "confidence": None,
            "text": primary["text"] if primary else "",
            "detections": detections,
            "candidate_count": len(candidates),
            "rejected_count": sum(1 for item in candidate_diagnostics if not item["open_set_accepted"]),
            "pending_count": pending_count,
            "candidate_diagnostics": candidate_diagnostics,
            "rejection_enabled": bool(getattr(self, "rejection_enabled", False)),
            "temporal_tracking_enabled": True,
            "temporal_pending_stop": temporal_pending_stop,
            "active_track_count": tracker.active_track_count,
            "model_type": getattr(self, "model_type", None),
            "debug_frame": debug_frame,
        }
