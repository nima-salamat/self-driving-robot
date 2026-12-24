"""Open-set rejection calibration for the traffic-sign SVM.

The SVM is a closed-set classifier: it always chooses one known class. This
module adds a compact class-conditional k-nearest-neighbour envelope so the
runtime can reject candidate crops that are unlike the labelled training set.
The distance ratio is a novelty diagnostic, not a probability.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import numpy as np


ALGORITHM = "class-knn-envelope-v1"
DEFAULT_NEIGHBORS = 3
MIN_DISTANCE_THRESHOLD = 0.15


def _as_feature_matrix(features):
    values = np.asarray(features, dtype=np.float32)
    if values.ndim != 2 or values.shape[0] == 0:
        raise ValueError("Open-set calibration needs a non-empty feature matrix.")
    if not np.all(np.isfinite(values)):
        raise ValueError("Open-set feature vectors must contain only finite values.")
    return np.ascontiguousarray(values)


def _distance_matrix(first, second):
    """Compute Euclidean distances without creating a 3-D difference tensor."""
    first = np.asarray(first, dtype=np.float32)
    second = np.asarray(second, dtype=np.float32)
    first_norm = np.sum(first * first, axis=1, keepdims=True)
    second_norm = np.sum(second * second, axis=1, keepdims=True).T
    squared = first_norm + second_norm - (2.0 * first @ second.T)
    np.maximum(squared, 0.0, out=squared)
    return np.sqrt(squared, out=squared)


def calibrate_class_envelopes(features, labels, neighbors=DEFAULT_NEIGHBORS):
    """Calibrate per-class distance limits using leave-one-out neighbours."""
    feature_matrix = _as_feature_matrix(features)
    class_labels = np.asarray(labels, dtype=np.int32).reshape(-1)
    if len(class_labels) != len(feature_matrix):
        raise ValueError("Feature and label counts do not match.")
    if neighbors < 1:
        raise ValueError("The neighbour count must be positive.")

    thresholds = {}
    counts = {}
    for class_id in sorted(int(value) for value in np.unique(class_labels)):
        class_features = feature_matrix[class_labels == class_id]
        if len(class_features) < 2:
            raise ValueError(
                f"Class {class_id} needs at least 2 samples for open-set calibration."
            )

        distances = _distance_matrix(class_features, class_features)
        np.fill_diagonal(distances, np.inf)
        neighbour_count = min(int(neighbors), len(class_features) - 1)
        nearest = np.partition(
            distances, neighbour_count - 1, axis=1
        )[:, :neighbour_count]
        loo_scores = np.mean(nearest, axis=1)

        median = float(np.median(loo_scores))
        mad = float(np.median(np.abs(loo_scores - median)))
        upper_quantile = float(np.percentile(loo_scores, 90))
        robust_limit = median + (3.0 * 1.4826 * mad)
        threshold = max(
            MIN_DISTANCE_THRESHOLD,
            upper_quantile * 1.5,
            robust_limit,
            median * 1.75,
        )
        thresholds[str(class_id)] = float(threshold)
        counts[str(class_id)] = int(len(class_features))

    return {
        "algorithm": ALGORITHM,
        "neighbors": int(neighbors),
        "thresholds": thresholds,
        "class_counts": counts,
    }


def classify_with_envelope(
    feature,
    predicted_label,
    calibration,
):
    """Return a reject/accept decision and transparent novelty diagnostics."""
    if not calibration or calibration.get("algorithm") != ALGORITHM:
        return {
            "accepted": True,
            "reason": "calibration_unavailable",
            "nearest_label": None,
            "distance": None,
            "threshold": None,
            "distance_ratio": None,
        }

    references = _as_feature_matrix(calibration.get("features"))
    reference_labels = np.asarray(
        calibration.get("labels"), dtype=np.int32
    ).reshape(-1)
    if len(reference_labels) != len(references):
        raise ValueError("Open-set calibration feature and label counts do not match.")
    if references.shape[1] != np.asarray(feature).size:
        raise ValueError("Open-set calibration feature dimensions do not match the model.")

    query = np.asarray(feature, dtype=np.float32).reshape(1, -1)
    if not np.all(np.isfinite(query)):
        raise ValueError("Candidate feature vector contains non-finite values.")

    classes = sorted(int(value) for value in np.unique(reference_labels))
    class_scores = {}
    neighbor_count = max(1, int(calibration.get("neighbors", DEFAULT_NEIGHBORS)))
    # Calculate each query-to-reference distance once, then partition by class.
    # This avoids repeating the same dot products for every class on the Pi.
    all_distances = _distance_matrix(query, references)[0]
    for class_id in classes:
        distances = all_distances[reference_labels == class_id]
        if len(distances) == 0:
            continue
        count = min(neighbor_count, len(distances))
        nearest = np.partition(distances, count - 1)[:count]
        class_scores[class_id] = float(np.mean(nearest))

    nearest_label = min(class_scores, key=class_scores.get)
    predicted_label = int(predicted_label)
    threshold_value = calibration.get("thresholds", {}).get(str(predicted_label))
    threshold = (
        float(threshold_value)
        if threshold_value is not None and np.isfinite(float(threshold_value))
        else None
    )
    predicted_distance = class_scores.get(predicted_label)
    ratio = (
        predicted_distance / threshold
        if predicted_distance is not None and threshold is not None and threshold > 0
        else None
    )

    if predicted_distance is None or threshold is None:
        accepted, reason = False, "class_not_calibrated"
    elif nearest_label != predicted_label:
        accepted, reason = False, "neighbour_class_disagrees"
    elif predicted_distance > threshold:
        accepted, reason = False, "outside_class_envelope"
    else:
        accepted, reason = True, "within_class_envelope"

    return {
        "accepted": bool(accepted),
        "reason": reason,
        "nearest_label": int(nearest_label),
        "distance": float(predicted_distance) if predicted_distance is not None else None,
        "threshold": threshold,
        "distance_ratio": float(ratio) if ratio is not None else None,
    }


def _calibration_fingerprint(features, labels):
    digest = hashlib.sha256()
    digest.update(np.asarray(features, dtype=np.float32).tobytes(order="C"))
    digest.update(np.asarray(labels, dtype=np.int32).tobytes(order="C"))
    return digest.hexdigest()


def save_calibration(model_file, features, labels):
    """Atomically persist numeric references; never requires pickle loading.

    The fingerprint binds the sidecar to the metadata written for this model.
    It prevents a partially completed retrain from pairing a stale threshold
    configuration with a newly replaced reference archive (or vice versa).
    """
    path = Path(str(model_file) + ".rejection.npz")
    path.parent.mkdir(parents=True, exist_ok=True)
    feature_matrix = _as_feature_matrix(features)
    class_labels = np.asarray(labels, dtype=np.int32).reshape(-1)
    if len(class_labels) != len(feature_matrix):
        raise ValueError("Open-set calibration feature and label counts do not match.")
    fingerprint = _calibration_fingerprint(feature_matrix, class_labels)

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            np.savez_compressed(
                stream,
                features=feature_matrix,
                labels=class_labels,
                fingerprint=np.asarray(fingerprint),
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise
    return path, fingerprint


def load_calibration(model_file, metadata):
    """Load a versioned rejector sidecar; legacy models remain compatible."""
    settings = metadata.get("open_set_rejection") if isinstance(metadata, dict) else None
    if not isinstance(settings, dict) or settings.get("algorithm") != ALGORITHM:
        return None

    path = Path(str(model_file) + ".rejection.npz")
    try:
        with np.load(path, allow_pickle=False) as archive:
            features = _as_feature_matrix(archive["features"])
            labels = np.asarray(archive["labels"], dtype=np.int32).reshape(-1)
            fingerprint = str(np.asarray(archive["fingerprint"]).item())
    except (OSError, ValueError, KeyError, TypeError):
        return None

    expected_fingerprint = settings.get("fingerprint")
    if (
        not isinstance(expected_fingerprint, str)
        or fingerprint != expected_fingerprint
        or fingerprint != _calibration_fingerprint(features, labels)
    ):
        return None

    try:
        expected_feature_count = int(metadata.get("feature_count", features.shape[1]))
    except (TypeError, ValueError, OverflowError):
        return None
    if expected_feature_count != features.shape[1]:
        return None

    if len(features) != len(labels):
        return None
    if not np.all(np.isin(labels, list(range(6)))):
        return None

    thresholds = settings.get("thresholds")
    if not isinstance(thresholds, dict):
        return None
    try:
        normalized_thresholds = {
            str(int(key)): float(value)
            for key, value in thresholds.items()
        }
    except (TypeError, ValueError, OverflowError):
        return None
    if any(not np.isfinite(value) or value <= 0 for value in normalized_thresholds.values()):
        return None
    if not set(str(int(value)) for value in np.unique(labels)).issubset(normalized_thresholds):
        return None

    try:
        neighbors = int(settings.get("neighbors", DEFAULT_NEIGHBORS))
    except (TypeError, ValueError, OverflowError):
        return None
    if neighbors < 1:
        return None

    return {
        "algorithm": ALGORITHM,
        "neighbors": neighbors,
        "thresholds": normalized_thresholds,
        "features": features,
        "labels": labels,
    }
