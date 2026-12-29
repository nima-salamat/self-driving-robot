"""Bounded open-set rejection for the traffic-sign SVM.

New models store deterministic class prototypes instead of every training
feature. Runtime work is bounded by class count × prototypes × feature width.
The legacy k-NN artifact format remains readable until retraining.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

import numpy as np


ALGORITHM = "class-prototype-envelope-v2"
LEGACY_ALGORITHM = "class-knn-envelope-v1"
DEFAULT_NEIGHBORS = 3
MAX_PROTOTYPES_PER_CLASS = 24
KMEANS_ITERATIONS = 18
MIN_DISTANCE_THRESHOLD = 1e-6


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


def _build_class_prototypes(class_features, maximum=MAX_PROTOTYPES_PER_CLASS):
    """Build deterministic, bounded k-means prototypes during training only."""
    samples = _as_feature_matrix(class_features)
    maximum = max(1, int(maximum))
    cluster_count = min(len(samples), maximum)
    if cluster_count == len(samples):
        return samples.copy()

    mean = np.mean(samples, axis=0, dtype=np.float64).astype(np.float32)
    first = int(np.argmin(np.sum((samples - mean) ** 2, axis=1)))
    selected = [first]
    nearest_squared = np.sum((samples - samples[first]) ** 2, axis=1)
    while len(selected) < cluster_count:
        candidate = int(np.argmax(nearest_squared))
        if candidate in selected or float(nearest_squared[candidate]) <= 1e-12:
            break
        selected.append(candidate)
        distance_squared = np.sum((samples - samples[candidate]) ** 2, axis=1)
        nearest_squared = np.minimum(nearest_squared, distance_squared)

    centers = samples[np.asarray(selected, dtype=np.int64)].copy()
    for _ in range(KMEANS_ITERATIONS):
        assignments = np.argmin(_distance_matrix(samples, centers), axis=1)
        updated = centers.copy()
        for center_index in range(len(centers)):
            members = samples[assignments == center_index]
            if len(members):
                updated[center_index] = np.mean(
                    members, axis=0, dtype=np.float64
                ).astype(np.float32)
        movement = float(np.max(np.linalg.norm(updated - centers, axis=1)))
        centers = updated
        if movement <= 1e-4:
            break
    return np.ascontiguousarray(centers, dtype=np.float32)


def calibrate_class_envelopes(
    features,
    labels,
    neighbors=DEFAULT_NEIGHBORS,
    max_prototypes_per_class=MAX_PROTOTYPES_PER_CLASS,
):
    """Fit class prototypes and robust limits using original training samples."""
    feature_matrix = _as_feature_matrix(features)
    class_labels = np.asarray(labels, dtype=np.int32).reshape(-1)
    if len(class_labels) != len(feature_matrix):
        raise ValueError("Feature and label counts do not match.")
    if len(np.unique(class_labels)) < 2:
        raise ValueError("Open-set calibration requires at least two classes.")
    if int(max_prototypes_per_class) < 1:
        raise ValueError("The maximum prototype count must be positive.")

    prototype_features = []
    prototype_labels = []
    thresholds, counts, prototype_counts = {}, {}, {}
    for class_id in sorted(int(value) for value in np.unique(class_labels)):
        class_features = feature_matrix[class_labels == class_id]
        if len(class_features) < 2:
            raise ValueError(
                f"Class {class_id} needs at least 2 samples for open-set calibration."
            )
        prototypes = _build_class_prototypes(
            class_features, maximum=max_prototypes_per_class
        )
        prototype_distances = _distance_matrix(class_features, prototypes)
        # When every sample is retained as its own prototype (small classes),
        # exclude the identical sample itself, as in leave-one-out calibration.
        if len(prototypes) == len(class_features) and np.array_equal(
            prototypes, class_features
        ):
            np.fill_diagonal(prototype_distances, np.inf)
        nearest_distances = np.min(prototype_distances, axis=1)
        median = float(np.median(nearest_distances))
        mad = float(np.median(np.abs(nearest_distances - median)))
        upper_quantile = float(np.percentile(nearest_distances, 95))
        threshold = max(
            MIN_DISTANCE_THRESHOLD,
            upper_quantile * 1.25,
            median + (3.0 * 1.4826 * mad),
            median * 1.75,
        )
        thresholds[str(class_id)] = float(threshold)
        counts[str(class_id)] = int(len(class_features))
        prototype_counts[str(class_id)] = int(len(prototypes))
        prototype_features.append(prototypes)
        prototype_labels.append(np.full(len(prototypes), class_id, dtype=np.int32))

    return {
        "algorithm": ALGORITHM,
        "neighbors": 1,
        "max_prototypes_per_class": int(max_prototypes_per_class),
        "thresholds": thresholds,
        "class_counts": counts,
        "prototype_counts": prototype_counts,
        "features": np.vstack(prototype_features).astype(np.float32),
        "labels": np.concatenate(prototype_labels).astype(np.int32),
    }


def _decision_result(accepted, reason, nearest_label=None, distance=None, threshold=None):
    ratio = (
        float(distance) / float(threshold)
        if distance is not None and threshold is not None and threshold > 0
        else None
    )
    return {
        "accepted": bool(accepted),
        "reason": reason,
        "nearest_label": int(nearest_label) if nearest_label is not None else None,
        "distance": float(distance) if distance is not None else None,
        "threshold": float(threshold) if threshold is not None else None,
        "distance_ratio": ratio,
    }


def classify_with_envelope(
    feature, predicted_label, calibration, *, threshold_multiplier=1.0
):
    """Return a reject/accept decision and transparent novelty diagnostics.

    The multiplier scales the learned per-class distance envelope. Values below
    1.0 are stricter; values above 1.0 are more permissive. It is not a
    probability or confidence score.
    """
    if isinstance(threshold_multiplier, bool):
        raise ValueError("threshold_multiplier must be a positive finite number")
    try:
        threshold_multiplier = float(threshold_multiplier)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("threshold_multiplier must be a positive finite number") from None
    if not np.isfinite(threshold_multiplier) or threshold_multiplier <= 0:
        raise ValueError("threshold_multiplier must be a positive finite number")
    if not calibration:
        return _decision_result(True, "calibration_unavailable")
    algorithm = calibration.get("algorithm")
    if algorithm not in {ALGORITHM, LEGACY_ALGORITHM}:
        return _decision_result(False, "unsupported_calibration")

    references = _as_feature_matrix(calibration.get("features"))
    reference_labels = np.asarray(
        calibration.get("labels"), dtype=np.int32
    ).reshape(-1)
    if len(reference_labels) != len(references):
        raise ValueError("Open-set calibration feature and label counts do not match.")
    query = np.asarray(feature, dtype=np.float32).reshape(1, -1)
    if not np.all(np.isfinite(query)):
        raise ValueError("Candidate feature vector contains non-finite values.")
    if references.shape[1] != query.shape[1]:
        raise ValueError("Open-set calibration feature dimensions do not match the model.")

    class_scores = {}
    all_distances = _distance_matrix(query, references)[0]
    for class_id in sorted(int(value) for value in np.unique(reference_labels)):
        distances = all_distances[reference_labels == class_id]
        if not len(distances):
            continue
        if algorithm == LEGACY_ALGORITHM:
            neighbor_count = max(1, int(calibration.get("neighbors", DEFAULT_NEIGHBORS)))
            count = min(neighbor_count, len(distances))
            class_scores[class_id] = float(
                np.mean(np.partition(distances, count - 1)[:count])
            )
        else:
            class_scores[class_id] = float(np.min(distances))

    if not class_scores:
        return _decision_result(False, "calibration_empty")
    nearest_label = min(class_scores, key=class_scores.get)
    predicted_label = int(predicted_label)
    threshold_value = calibration.get("thresholds", {}).get(str(predicted_label))
    try:
        threshold = float(threshold_value)
    except (TypeError, ValueError, OverflowError):
        threshold = None
    if threshold is not None and (not np.isfinite(threshold) or threshold <= 0):
        threshold = None
    if threshold is not None:
        threshold *= threshold_multiplier
    predicted_distance = class_scores.get(predicted_label)

    if predicted_distance is None or threshold is None:
        return _decision_result(False, "class_not_calibrated", nearest_label, predicted_distance, threshold)
    if nearest_label != predicted_label:
        return _decision_result(False, "neighbour_class_disagrees", nearest_label, predicted_distance, threshold)
    if predicted_distance > threshold:
        return _decision_result(False, "outside_class_envelope", nearest_label, predicted_distance, threshold)
    return _decision_result(True, "within_class_envelope", nearest_label, predicted_distance, threshold)


def _calibration_fingerprint(features, labels):
    digest = hashlib.sha256()
    digest.update(np.asarray(features, dtype=np.float32).tobytes(order="C"))
    digest.update(np.asarray(labels, dtype=np.int32).tobytes(order="C"))
    return digest.hexdigest()


def save_calibration(model_file, features, labels):
    """Atomically persist numeric references; never requires pickle loading."""
    path = Path(str(model_file) + ".rejection.npz")
    path.parent.mkdir(parents=True, exist_ok=True)
    feature_matrix = _as_feature_matrix(features)
    class_labels = np.asarray(labels, dtype=np.int32).reshape(-1)
    if len(class_labels) != len(feature_matrix):
        raise ValueError("Open-set calibration feature and label counts do not match.")
    fingerprint = _calibration_fingerprint(feature_matrix, class_labels)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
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
    """Load v2 prototypes or a legacy k-NN sidecar, verifying its fingerprint."""
    settings = metadata.get("open_set_rejection") if isinstance(metadata, dict) else None
    if not isinstance(settings, dict):
        return None
    algorithm = settings.get("algorithm")
    if algorithm not in {ALGORITHM, LEGACY_ALGORITHM}:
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
    if len(features) != len(labels) or not np.all(np.isin(labels, list(range(6)))):
        return None

    thresholds = settings.get("thresholds")
    if not isinstance(thresholds, dict):
        return None
    try:
        normalized_thresholds = {
            str(int(key)): float(value) for key, value in thresholds.items()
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

    prototype_counts = settings.get("prototype_counts", {})
    if algorithm == ALGORITHM:
        if not isinstance(prototype_counts, dict):
            return None
        try:
            normalized_counts = {
                str(int(key)): int(value) for key, value in prototype_counts.items()
            }
            maximum = int(settings.get("max_prototypes_per_class", MAX_PROTOTYPES_PER_CLASS))
        except (TypeError, ValueError, OverflowError):
            return None
        if maximum < 1 or maximum > MAX_PROTOTYPES_PER_CLASS:
            return None
        actual_counts = {
            str(int(class_id)): int(np.sum(labels == class_id))
            for class_id in np.unique(labels)
        }
        if normalized_counts != actual_counts:
            return None
        if any(value < 1 or value > maximum for value in actual_counts.values()):
            return None
    else:
        normalized_counts, maximum = {}, None

    return {
        "algorithm": algorithm,
        "neighbors": neighbors,
        "thresholds": normalized_thresholds,
        "features": features,
        "labels": labels,
        "prototype_counts": normalized_counts,
        "max_prototypes_per_class": maximum,
    }
