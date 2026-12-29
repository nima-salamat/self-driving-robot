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
    SUPPORTED_FEATURE_VERSIONS,
    extract_features,
    load_model_metadata,
    model_feature_version,
)
from train_sign_detector.labels import SIGN_LABELS, SIGN_NAMES
from train_sign_detector.open_set import classify_with_envelope, load_calibration
from traffic_sign_detector.area_filter import bounding_box_area
from traffic_sign_detector.temporal_tracker import TemporalSignTracker


logger = logging.getLogger(__name__)


class TrafficSignDetector:
    """Colour-proposal + HOG/HSV classifier for the project's six sign labels."""

    def __init__(self, model_path=None, *, temporal_tracking_enabled=False):
        if not isinstance(temporal_tracking_enabled, bool):
            raise ValueError("temporal_tracking_enabled must be a boolean")
        self.temporal_tracking_enabled = temporal_tracking_enabled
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
        self.model_load_error = None
        self.rejection_calibration = None
        self.rejection_enabled = False
        self.rejection_status = "legacy model: open-set rejection unavailable"
        self.hide_rejected_debug = False
        # Temporal confirmation is opt-in. The tracker object is not even
        # allocated on the default SVM path.
        self._temporal_tracker = (
            TemporalSignTracker() if temporal_tracking_enabled else None
        )

        candidate_paths = [self.model_file]
        if model_path is None:
            # Some older project installs still keep the Random Trees model at
            # the repository root. Try it when the packaged asset is absent or
            # unreadable, not only when the first path does not exist.
            legacy_path = Path(BASE_DIR) / "rf_model.xml"
            if legacy_path.resolve() != self.model_file.resolve():
                candidate_paths.append(legacy_path)

        load_errors = []
        for candidate_path in candidate_paths:
            if not candidate_path.is_file():
                load_errors.append(f"Model file not found: {candidate_path}")
                continue

            metadata_path = candidate_path.with_suffix(
                candidate_path.suffix + ".metadata.json"
            )
            metadata = load_model_metadata(candidate_path)
            if metadata_path.exists() and metadata is None:
                load_errors.append(
                    f"Model metadata is unreadable: {metadata_path}"
                )
                continue

            loaded = None
            loaded_type = None
            # The historical asset is named svm_model.xml but its OpenCV root
            # node is opencv_ml_rtrees. Read the XML family marker before loading
            # so OpenCV never silently interprets it as an empty SVM object.
            try:
                with candidate_path.open(
                    "r",
                    encoding="utf-8",
                    errors="ignore",
                ) as model_stream:
                    model_header = model_stream.read(8192)
            except OSError:
                model_header = ""
            if "opencv_ml_rtrees" in model_header:
                loaders = (
                    ("rtrees", cv2.ml.RTrees_load),
                    ("svm", cv2.ml.SVM_load),
                )
            elif "opencv_ml_svm" in model_header:
                loaders = (
                    ("svm", cv2.ml.SVM_load),
                    ("rtrees", cv2.ml.RTrees_load),
                )
            else:
                loaders = (
                    ("svm", cv2.ml.SVM_load),
                    ("rtrees", cv2.ml.RTrees_load),
                )

            for model_type, loader in loaders:
                try:
                    candidate = loader(str(candidate_path))
                    if candidate is None:
                        load_errors.append(
                            f"{model_type.upper()} loader returned no model for {candidate_path}"
                        )
                        continue
                    empty = getattr(candidate, "empty", None)
                    if callable(empty) and empty():
                        load_errors.append(
                            f"{model_type.upper()} loader returned an empty model for {candidate_path}"
                        )
                        continue
                    is_trained = getattr(candidate, "isTrained", None)
                    if callable(is_trained) and not is_trained():
                        load_errors.append(
                            f"{model_type.upper()} model is not trained: {candidate_path}"
                        )
                        continue
                    loaded = candidate
                    loaded_type = model_type
                    break
                except Exception as exc:
                    load_errors.append(
                        f"{model_type.upper()} could not load {candidate_path}: {exc}"
                    )

            if loaded is None:
                continue

            if metadata is not None:
                try:
                    mapping = {
                        int(key): value
                        for key, value in metadata.get("class_mapping", {}).items()
                    }
                except (AttributeError, TypeError, ValueError):
                    mapping = {}
                valid = (
                    metadata.get("model_type") == loaded_type
                    and mapping == SIGN_LABELS
                    and metadata.get("feature_version", LEGACY_FEATURE_VERSION)
                    in SUPPORTED_FEATURE_VERSIONS
                )
                if not valid:
                    load_errors.append(
                        "Model metadata does not match its type, class labels or "
                        f"supported feature contract: {metadata_path}"
                    )
                    continue
                feature_version = model_feature_version(candidate_path)
            else:
                # The checked-in Random Trees model predates feature metadata
                # and was trained with the original 580-value feature vector.
                feature_version = LEGACY_FEATURE_VERSION

            self.model_file = candidate_path
            self.model = loaded
            self.model_type = loaded_type
            self.feature_version = feature_version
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
                "Loaded traffic-sign %s model from %s using feature contract %s (%s)",
                self.model_type,
                self.model_file,
                self.feature_version,
                self.rejection_status,
            )
            break

        if self.model is None:
            self.model_load_error = " | ".join(load_errors) or (
                "No traffic-sign model was found in the configured locations."
            )
            logger.warning(
                "Traffic-sign model unavailable or incompatible: %s",
                self.model_load_error,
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

    @staticmethod
    def _stop_visual_evidence(crop):
        """Require a genuinely red, approximately octagonal sign face for STOP."""
        rejected = {
            "accepted": False,
            "reason": "invalid_crop",
            "red_fraction": 0.0,
            "vertices": 0,
            "aspect_ratio": None,
            "solidity": 0.0,
            "extent": 0.0,
        }
        if (
            crop is None
            or getattr(crop, "size", 0) == 0
            or getattr(crop, "ndim", 0) != 3
            or crop.shape[2] != 3
        ):
            return rejected

        height, width = crop.shape[:2]
        if min(height, width) < 14:
            return {**rejected, "reason": "crop_too_small"}

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        hue = hsv[:, :, 0]
        saturation = hsv[:, :, 1]
        value = hsv[:, :, 2]
        red_mask = (
            (((hue <= 9) | (hue >= 171)) & (saturation >= 65) & (value >= 35))
            .astype(np.uint8) * 255
        )
        red_fraction = float(cv2.countNonZero(red_mask) / float(width * height))
        if red_fraction < 0.18:
            return {
                **rejected,
                "reason": "insufficient_red_evidence",
                "red_fraction": red_fraction,
            }

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        red_mask = cv2.morphologyEx(
            red_mask, cv2.MORPH_CLOSE, kernel, iterations=1
        )
        contours, _ = cv2.findContours(
            red_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        if not contours:
            return {
                **rejected,
                "reason": "no_red_shape",
                "red_fraction": red_fraction,
            }

        contour = max(contours, key=cv2.contourArea)
        contour_area = float(cv2.contourArea(contour))
        x, y, box_width, box_height = cv2.boundingRect(contour)
        if box_width < 14 or box_height < 14 or contour_area <= 0.0:
            return {
                **rejected,
                "reason": "red_shape_too_small",
                "red_fraction": red_fraction,
            }

        aspect_ratio = box_width / float(box_height)
        hull_area = float(cv2.contourArea(cv2.convexHull(contour)))
        solidity = (
            min(1.0, contour_area / hull_area) if hull_area > 0.0 else 0.0
        )
        extent = contour_area / float(box_width * box_height)
        perimeter = float(cv2.arcLength(contour, True))
        approximation = cv2.approxPolyDP(
            contour, max(1.0, 0.02 * perimeter), True
        )
        vertices = int(len(approximation))

        accepted = (
            0.70 <= aspect_ratio <= 1.40
            and 6 <= vertices <= 10
            and solidity >= 0.78
            and extent >= 0.58
        )
        return {
            "accepted": bool(accepted),
            "reason": "octagonal_red_face" if accepted else "non_octagonal_red_shape",
            "red_fraction": red_fraction,
            "vertices": vertices,
            "aspect_ratio": float(aspect_ratio),
            "solidity": float(solidity),
            "extent": float(extent),
        }

    def get_roi(self, frame):
        """Keep almost the full vertical field so near signs are not clipped."""
        height, _width = frame.shape[:2]
        top = int(height * 0.02)
        bottom = max(top + 1, int(height * 0.98))
        return top, bottom

    def apply_clahe(self, image):
        lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
        luminance, a_channel, b_channel = cv2.split(lab)
        enhanced = self.clahe.apply(luminance)
        return cv2.cvtColor(
            cv2.merge((enhanced, a_channel, b_channel)),
            cv2.COLOR_LAB2BGR,
        )

    def extract_color_proposal_masks(self, image):
        """Return independent red/blue masks for high-recall proposal generation.

        Keep colour channels separate: a red and a blue object that touch in the
        image must not become one connected component before classification.
        Small morphology kernels avoid bridging nearby objects as aggressively
        as the previous 7x7 close operation.
        """
        enhanced = self.apply_clahe(image)
        hsv = cv2.cvtColor(enhanced, cv2.COLOR_BGR2HSV)

        red_low = cv2.inRange(
            hsv, np.array([0, 45, 28]), np.array([12, 255, 255])
        )
        red_high = cv2.inRange(
            hsv, np.array([168, 45, 28]), np.array([180, 255, 255])
        )
        red = cv2.bitwise_or(red_low, red_high)
        blue = cv2.inRange(
            hsv, np.array([92, 45, 28]), np.array([145, 255, 255])
        )

        open_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        masks = {}
        for name, colour_mask in (("red", red), ("blue", blue)):
            cleaned = cv2.morphologyEx(
                colour_mask, cv2.MORPH_OPEN, open_kernel, iterations=1
            )
            cleaned = cv2.morphologyEx(
                cleaned, cv2.MORPH_CLOSE, close_kernel, iterations=1
            )
            masks[name] = cleaned
        return masks

    def extract_color_and_edge_mask(self, image):
        """Return the union mask for legacy callers and the debug view."""
        masks = self.extract_color_proposal_masks(image)
        combined = np.zeros(image.shape[:2], dtype=np.uint8)
        for colour_mask in masks.values():
            combined = cv2.bitwise_or(combined, colour_mask)
        return combined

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

    @staticmethod
    def _fully_contains_box(container, contained):
        """Return true only when a larger ERROR window encloses the full sign box."""
        try:
            outer_left, outer_top, outer_right, outer_bottom = (
                float(value) for value in container
            )
            inner_left, inner_top, inner_right, inner_bottom = (
                float(value) for value in contained
            )
        except (TypeError, ValueError, OverflowError):
            return False

        values = (
            outer_left, outer_top, outer_right, outer_bottom,
            inner_left, inner_top, inner_right, inner_bottom,
        )
        if not all(np.isfinite(value) for value in values):
            return False
        outer_width = outer_right - outer_left
        outer_height = outer_bottom - outer_top
        inner_width = inner_right - inner_left
        inner_height = inner_bottom - inner_top
        if min(outer_width, outer_height, inner_width, inner_height) <= 0:
            return False

        fully_enclosed = (
            outer_left <= inner_left
            and outer_top <= inner_top
            and outer_right >= inner_right
            and outer_bottom >= inner_bottom
        )
        # An identical window is not a "sign inside ERROR" relationship. The
        # ERROR region must strictly contain a smaller inner proposal.
        return fully_enclosed and (
            outer_width * outer_height > inner_width * inner_height
        )

    @staticmethod
    def _suppress_signs_inside_error_boxes(
        candidates,
        candidate_diagnostics,
        accepted_proposals,
    ):
        """Remove accepted signs fully enclosed by a larger ERROR proposal."""
        error_boxes = [
            (index, candidate["bounds"])
            for index, (candidate, diagnostic) in enumerate(
                zip(candidates, candidate_diagnostics)
            )
            if diagnostic.get("predicted_label") == 0
        ]
        if not error_boxes or not accepted_proposals:
            return accepted_proposals, 0

        retained = []
        suppressed_count = 0
        for proposal in accepted_proposals:
            containing_error = next(
                (
                    (error_index, error_bounds)
                    for error_index, error_bounds in error_boxes
                    if error_index != proposal["diagnostic_index"]
                    and TrafficSignDetector._fully_contains_box(
                        error_bounds,
                        proposal["bounds"],
                    )
                ),
                None,
            )
            if containing_error is None:
                retained.append(proposal)
                continue

            error_index, _error_bounds = containing_error
            diagnostic = candidate_diagnostics[proposal["diagnostic_index"]]
            diagnostic.update({
                "accepted": False,
                "suppressed_by_error_container": True,
                "error_container_index": int(error_index),
                "rejection_reason": "contained_by_error_candidate",
                "temporal_status": "suppressed_by_error_container",
            })
            suppressed_count += 1

        return retained, suppressed_count

    def find_sign_candidates(self, image, original_image, mask, offset_y=0):
        """Generate bounded multi-source ROIs without pre-classification NMS.

        Colour connected components provide inexpensive proposals. A Canny
        contour pass supplies an independent edge-based fallback when a large
        coloured component contains more than one visible object or a sign
        boundary is enclosed by another region. Overlapping proposals are kept
        for classification; only nearly identical windows are deduplicated.
        """
        if isinstance(mask, dict):
            colour_masks = [
                (str(name), value)
                for name, value in mask.items()
                if value is not None
            ]
        elif isinstance(mask, (tuple, list)):
            colour_masks = [
                (f"mask-{index}", value)
                for index, value in enumerate(mask)
                if value is not None
            ]
        elif mask is not None:
            colour_masks = [("colour", mask)]
        else:
            return []

        image_height, image_width = image.shape[:2]
        image_area = max(1, image_height * image_width)
        # Tiny proposals are mostly texture fragments. They cannot carry enough
        # shape information for a safe sign decision and become misleading when
        # enlarged by the feature extractor.
        minimum_area = max(120, int(image_area * 0.00010))
        minimum_dimension = max(
            18, int(min(image_height, image_width) * 0.025)
        )
        maximum_box_area = int(image_area * 0.98)

        union_mask = np.zeros((image_height, image_width), dtype=np.uint8)
        valid_masks = []
        for name, colour_mask in colour_masks:
            array = np.asarray(colour_mask, dtype=np.uint8)
            if array.shape[:2] != (image_height, image_width):
                continue
            valid_masks.append((name, array))
            union_mask = cv2.bitwise_or(union_mask, array)
        if not valid_masks:
            return []

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (3, 3), 0)
        edge_mask = cv2.Canny(blurred, 45, 130)
        edge_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        edge_mask = cv2.morphologyEx(
            edge_mask, cv2.MORPH_CLOSE, edge_kernel, iterations=1
        )

        candidates = []

        def add_contours(contours, source):
            for contour in contours:
                x, y, width, height = cv2.boundingRect(contour)
                if (
                    width < minimum_dimension
                    or height < minimum_dimension
                ):
                    continue
                box_area = int(width * height)
                if box_area < minimum_area or box_area > maximum_box_area:
                    continue

                aspect_ratio = width / float(height)
                # A permissive geometry gate preserves rotated and partially
                # occluded signs; the classifier performs semantic rejection.
                if aspect_ratio < 0.38 or aspect_ratio > 2.50:
                    continue

                contour_area = max(0.0, float(cv2.contourArea(contour)))
                if source != "edge" and contour_area < minimum_area:
                    continue

                colour_roi = union_mask[y:y + height, x:x + width]
                edge_roi = edge_mask[y:y + height, x:x + width]
                colour_fraction = float(
                    cv2.countNonZero(colour_roi) / float(box_area)
                )
                edge_density = float(
                    cv2.countNonZero(edge_roi) / float(box_area)
                )
                if colour_fraction < 0.035:
                    continue
                if source == "edge" and edge_density < 0.015:
                    continue

                hull_area = float(cv2.contourArea(cv2.convexHull(contour)))
                solidity = (
                    min(1.0, contour_area / hull_area)
                    if hull_area > 0.0 else 0.0
                )
                fill_ratio = min(1.0, contour_area / float(box_area))

                # Rank by object-like geometry and local colour/edge evidence,
                # not by raw area. A large background blob must not consume the
                # proposal budget before a smaller STOP sign is considered.
                shape_score = float(
                    np.exp(-abs(np.log(max(aspect_ratio, 1e-6))))
                )
                colour_score = min(1.0, colour_fraction / 0.20)
                edge_score = min(1.0, edge_density / 0.12)
                compactness_score = (
                    solidity if source != "edge" else 0.65
                )
                proposal_score = (
                    0.28 * shape_score
                    + 0.38 * colour_score
                    + 0.22 * edge_score
                    + 0.12 * compactness_score
                )

                pad_x = max(2, int(round(width * 0.08)))
                pad_y = max(2, int(round(height * 0.08)))
                left = max(0, x - pad_x)
                top = max(0, y - pad_y)
                right = min(image_width, x + width + pad_x)
                bottom = min(image_height, y + height + pad_y)

                real_top = max(0, top + int(offset_y))
                real_bottom = min(
                    original_image.shape[0], bottom + int(offset_y)
                )
                real_left = max(0, left)
                real_right = min(original_image.shape[1], right)
                if real_right <= real_left or real_bottom <= real_top:
                    continue

                coordinate = (
                    (real_left, real_top),
                    (real_right, real_bottom),
                )
                crop = original_image[
                    real_top:real_bottom, real_left:real_right
                ]
                if crop.size == 0:
                    continue

                candidates.append({
                    "bounds": (
                        real_left, real_top, real_right, real_bottom
                    ),
                    "coordinate": coordinate,
                    "crop": crop.copy(),
                    "area": (
                        float(box_area)
                        if source == "edge" else float(contour_area)
                    ),
                    "aspect_ratio": float(aspect_ratio),
                    "solidity": float(solidity),
                    "fill_ratio": float(fill_ratio),
                    "proposal_source": source,
                    "proposal_score": float(proposal_score),
                    "color_fraction": colour_fraction,
                    "edge_density": edge_density,
                })

        # Independent colour proposals; RETR_LIST retains nested contours.
        for name, colour_mask in valid_masks:
            contours, _ = cv2.findContours(
                colour_mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
            )
            add_contours(contours, f"color:{name}")

        # Edge-derived proposals can expose a sign boundary inside a merged
        # colour component. They are capped below to keep Pi inference bounded.
        edge_contours, _ = cv2.findContours(
            edge_mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
        )
        add_contours(edge_contours, "edge")

        candidates.sort(
            key=lambda item: (
                item["proposal_score"],
                item["color_fraction"],
                item["edge_density"],
                item["area"],
            ),
            reverse=True,
        )

        selected = []
        selected_ids = set()
        selected_keys = set()
        source_counts = {"color": 0, "edge": 0}

        def exact_duplicate(candidate):
            # Only discard a repeated window produced twice by the same
            # proposal family. Any geometrically overlapping distinct window
            # must reach the classifier before suppression is considered.
            return (
                candidate["proposal_source"],
                candidate["bounds"],
            ) in selected_keys

        # Reserve part of the bounded budget for the independent edge path.
        for candidate in candidates:
            family = (
                "edge"
                if candidate["proposal_source"] == "edge"
                else "color"
            )
            limit = 20 if family == "edge" else 36
            if source_counts[family] >= limit:
                continue
            if exact_duplicate(candidate):
                continue
            selected.append(candidate)
            selected_ids.add(id(candidate))
            selected_keys.add((
                candidate["proposal_source"], candidate["bounds"]
            ))
            source_counts[family] += 1
            if len(selected) >= 48:
                return selected

        # Use spare capacity when one proposal family has too few candidates.
        for candidate in candidates:
            if len(selected) >= 48:
                break
            if id(candidate) in selected_ids or exact_duplicate(candidate):
                continue
            selected.append(candidate)
            selected_ids.add(id(candidate))
            selected_keys.add((
                candidate["proposal_source"], candidate["bounds"]
            ))
        return selected

    def _deduplicate_accepted_candidates(
        self, proposals, candidate_diagnostics
    ):
        """Suppress only near-identical, same-class accepted proposals.

        Rejected/background candidates never participate in this step and
        therefore cannot suppress a STOP box. Different accepted classes are
        also preserved even when their boxes overlap.
        """
        def rank(item):
            ratio = item.get("distance_ratio")
            score = float(item.get("proposal_score", 0.0) or 0.0)
            if ratio is not None and np.isfinite(ratio):
                return (0, float(ratio), -score, item["diagnostic_index"])
            return (1, -score, 0.0, item["diagnostic_index"])

        selected = []
        for proposal in sorted(proposals, key=rank):
            duplicate = next(
                (
                    previous
                    for previous in selected
                    if previous["sign_type"] == proposal["sign_type"]
                    and self._intersection_over_union(
                        previous["bounds"], proposal["bounds"]
                    ) >= 0.88
                ),
                None,
            )
            if duplicate is None:
                selected.append(proposal)
                continue

            diagnostic = candidate_diagnostics[
                proposal["diagnostic_index"]
            ]
            diagnostic["duplicate_suppressed"] = True
            diagnostic["duplicate_of_index"] = duplicate["diagnostic_index"]
            diagnostic["temporal_status"] = "duplicate"

        return sorted(
            selected, key=lambda item: item["diagnostic_index"]
        )

    def find_robust_signs(self, image, original_image, mask, offset_y):
        """Compatibility helper returning the highest-ranked proposal, if any."""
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

    def set_temporal_tracking_enabled(self, enabled):
        """Enable or bypass multi-frame confirmation without changing classification."""
        if not isinstance(enabled, bool):
            raise ValueError("Temporal tracking setting must be a boolean.")
        previous = bool(getattr(self, "temporal_tracking_enabled", False))
        self.temporal_tracking_enabled = enabled
        if previous != enabled:
            self.reset_temporal_tracking()
            if enabled:
                if getattr(self, "_temporal_tracker", None) is None:
                    self._temporal_tracker = TemporalSignTracker()
            else:
                self._temporal_tracker = None
        return self.temporal_tracking_enabled

    def process_frame(
        self,
        original_image,
        debug_frame=None,
        confidence_threshold=None,
        target_sign_types=None,
        svm_rejection_threshold=None,
    ):
        """Classify proposals, reject novelties, and optionally confirm tracks.

        SVM decision values are not calibrated probabilities. When enabled,
        temporal tracking uses accepted boxes and a bounded 2-of-3 observation
        window. Disabling it returns accepted detections immediately per frame.
        """
        self.count += 1
        tracking_enabled = bool(
            getattr(self, "temporal_tracking_enabled", False)
        )
        tracker = getattr(self, "_temporal_tracker", None)
        if tracking_enabled and tracker is None:
            tracker = TemporalSignTracker()
            self._temporal_tracker = tracker

        empty_result = {
            "coordinate": None, "binary_mask": None, "sign_type": -1,
            "confidence": None, "text": "", "detections": [],
            "primary_detection": None,
            "candidate_count": 0, "rejected_count": 0, "suppressed_count": 0,
            "duplicate_count": 0, "pending_count": 0,
            "candidate_diagnostics": [],
            "rejection_enabled": bool(getattr(self, "rejection_enabled", False)),
            "temporal_tracking_enabled": tracking_enabled, "temporal_pending_stop": False,
            "active_track_count": (
                tracker.active_track_count if tracking_enabled and tracker is not None else 0
            ),
            "model_type": getattr(self, "model_type", None), "debug_frame": debug_frame,
        }
        if (
            original_image is None
            or getattr(original_image, "size", 0) == 0
            or getattr(original_image, "ndim", 0) != 3
            or original_image.shape[2] != 3
        ):
            if tracking_enabled and tracker is not None:
                tracker.update([])
            return empty_result

        top_y, bottom_y = self.get_roi(original_image)
        roi_frame = original_image[top_y:bottom_y, :]
        if roi_frame.size == 0:
            if tracking_enabled and tracker is not None:
                tracker.update([])
            return empty_result

        proposal_masks = self.extract_color_proposal_masks(roi_frame)
        binary_mask = np.zeros(roi_frame.shape[:2], dtype=np.uint8)
        for colour_mask in proposal_masks.values():
            binary_mask = cv2.bitwise_or(binary_mask, colour_mask)
        candidates = self.find_sign_candidates(
            roi_frame, original_image, proposal_masks, top_y
        )
        allowed = None if target_sign_types is None else {int(value) for value in target_sign_types}

        candidate_diagnostics, accepted_proposals = [], []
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

            stop_evidence = (
                self._stop_visual_evidence(candidate["crop"])
                if raw_label == 1 else None
            )

            if getattr(self, "rejection_enabled", False) and features is not None:
                decision = classify_with_envelope(
                    features,
                    raw_label,
                    self.rejection_calibration,
                    threshold_multiplier=(
                        1.0 if svm_rejection_threshold is None
                        else svm_rejection_threshold
                    ),
                )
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
            elif raw_label == 1 and not stop_evidence["accepted"]:
                # A closed-set SVM label alone must never turn a brown/white
                # object or a texture fragment into a STOP event.
                accepted, reason = False, "stop_visual_evidence_failed"

            diagnostic = {
                "index": int(index), "coordinate": candidate["coordinate"],
                "predicted_label": int(raw_label), "predicted_text": predicted_text,
                # accepted is the open-set decision; detections are temporally gated.
                "accepted": accepted, "open_set_accepted": accepted,
                "temporal_confirmed": False, "temporal_status": "not_tracked",
                "temporal_hits": 0, "track_id": None, "rejection_reason": reason,
                "duplicate_suppressed": False, "duplicate_of_index": None,
                "proposal_source": candidate.get("proposal_source", "legacy"),
                "proposal_score": float(candidate.get("proposal_score", 0.0)),
                "color_fraction": float(candidate.get("color_fraction", 0.0)),
                "edge_density": float(candidate.get("edge_density", 0.0)),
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
                "stop_visual_evidence": stop_evidence,
            }
            candidate_diagnostics.append(diagnostic)
            if accepted:
                accepted_proposals.append({
                    "coordinate": candidate["coordinate"],
                    "bounds": candidate["bounds"],
                    "sign_type": raw_label,
                    "diagnostic_index": index,
                    "distance_ratio": decision["distance_ratio"],
                    "proposal_score": candidate.get("proposal_score", 0.0),
                })
            elif raw_label == 1:
                unconfirmed_stop_candidate = True

        accepted_proposals, error_contained_count = (
            self._suppress_signs_inside_error_boxes(
                candidates,
                candidate_diagnostics,
                accepted_proposals,
            )
        )
        tracking_inputs = self._deduplicate_accepted_candidates(
            accepted_proposals, candidate_diagnostics
        )
        detections, pending_count = [], 0
        confirmed_stop = False
        if tracking_enabled:
            track_results = tracker.update(tracking_inputs)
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
                box_area = bounding_box_area(item["coordinate"]) or 0.0
                detections.append({
                    "coordinate": item["coordinate"], "sign_type": item["sign_type"],
                    "text": diagnostic["predicted_text"],
                    # "area" is the user-visible detection-box area. Keep the
                    # proposal contour's area separately for diagnostics only.
                    "area": float(box_area),
                    "bbox_area": float(box_area),
                    "proposal_area": float(diagnostic["area"]),
                    "novelty_ratio": diagnostic["distance_ratio"],
                    "track_id": state["track_id"], "temporal_hits": state["hits"],
                })
                if item["sign_type"] == 1:
                    confirmed_stop = True
        else:
            # Diagnostic suppression is spatial only; no object history, track
            # matching, hit counting or multi-frame confirmation is performed.
            for item in tracking_inputs:
                diagnostic = candidate_diagnostics[item["diagnostic_index"]]
                diagnostic.update({
                    "track_id": None,
                    "temporal_hits": 0,
                    "temporal_confirmed": False,
                    "temporal_status": "disabled",
                })
                box_area = bounding_box_area(item["coordinate"]) or 0.0
                detections.append({
                    "coordinate": item["coordinate"], "sign_type": item["sign_type"],
                    "text": diagnostic["predicted_text"],
                    "area": float(box_area),
                    "bbox_area": float(box_area),
                    "proposal_area": float(diagnostic["area"]),
                    "novelty_ratio": diagnostic["distance_ratio"],
                    "track_id": None, "temporal_hits": 0,
                })
                if item["sign_type"] == 1:
                    confirmed_stop = True

        temporal_pending_stop = (
            unconfirmed_stop_candidate and not confirmed_stop
            if tracking_enabled else False
        )

        if debug_frame is not None:
            for candidate, diagnostic in zip(candidates, candidate_diagnostics):
                open_set_accepted = bool(diagnostic["open_set_accepted"])
                temporal_confirmed = bool(diagnostic["temporal_confirmed"])
                error_suppressed = bool(
                    diagnostic.get("suppressed_by_error_container", False)
                )
                if (
                    (not open_set_accepted or error_suppressed)
                    and bool(getattr(self, "hide_rejected_debug", False))
                ):
                    continue
                first, second = candidate["coordinate"]
                if error_suppressed:
                    color, detail = (180, 180, 180), (
                        "SUPPRESSED INSIDE ERROR #"
                        + str(diagnostic.get("error_container_index"))
                    )
                elif diagnostic.get("duplicate_suppressed"):
                    color, detail = (180, 180, 180), "DUPLICATE"
                elif temporal_confirmed or (
                    not tracking_enabled and open_set_accepted
                ):
                    suffix = "" if temporal_confirmed else " (TRACKING OFF)"
                    color, detail = (0, 210, 0), f"ACCEPT {diagnostic['predicted_text']}{suffix}"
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
        # Multiple accepted windows may describe the same or different signs.
        # The public one-sign answer is always the largest actual bounding box,
        # never the largest contour proposal (those areas are not comparable
        # across colour and edge proposal sources).
        primary = (
            max(detections, key=lambda item: item["bbox_area"])
            if detections else None
        )
        return {
            "coordinate": primary["coordinate"] if primary else None,
            "binary_mask": full_mask,
            "sign_type": primary["sign_type"] if primary else -1,
            "confidence": None,
            "text": primary["text"] if primary else "",
            "detections": detections,
            "primary_detection": dict(primary) if primary else None,
            "candidate_count": len(candidates),
            "rejected_count": sum(1 for item in candidate_diagnostics if not item["open_set_accepted"]),
            "suppressed_count": int(error_contained_count),
            "duplicate_count": sum(
                1 for item in candidate_diagnostics
                if item.get("duplicate_suppressed")
            ),
            "pending_count": pending_count,
            "candidate_diagnostics": candidate_diagnostics,
            "rejection_enabled": bool(getattr(self, "rejection_enabled", False)),
            "temporal_tracking_enabled": tracking_enabled,
            "temporal_pending_stop": temporal_pending_stop,
            "active_track_count": (
                tracker.active_track_count if tracking_enabled and tracker is not None else 0
            ),
            "model_type": getattr(self, "model_type", None),
            "debug_frame": debug_frame,
        }
