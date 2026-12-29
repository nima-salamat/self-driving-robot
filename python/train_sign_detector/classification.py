from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import cv2
import numpy as np

try:
    from base_config import BASE_DIR
except ImportError:
    BASE_DIR = Path(__file__).resolve().parents[1]

from train_sign_detector.labels import SIGN_LABELS
from train_sign_detector.open_set import (
    calibrate_class_envelopes,
    classify_with_envelope,
    save_calibration,
)


logger = logging.getLogger(__name__)
PACKAGE_DIR = Path(__file__).resolve().parent
DATASET_PATH = PACKAGE_DIR / "dataset"
COLLECTED_DATASET_PATH = PACKAGE_DIR / "collected_dataset"
MODEL_FILE = Path(BASE_DIR) / "assets" / "svm_model.xml"
MODEL_METADATA_FILE = MODEL_FILE.with_suffix(MODEL_FILE.suffix + ".metadata.json")
MODEL_REPORT_FILE = MODEL_FILE.with_suffix(MODEL_FILE.suffix + ".report.json")

FEATURE_VERSION = "hs-spatial-hist-hog-letterbox-v4"
V3_FEATURE_VERSION = "hs-spatial-hist-hog-letterbox-v3"
PREVIOUS_FEATURE_VERSION = "hs-hist-hog-clahe-v2"
LEGACY_FEATURE_VERSION = "hs-hist-hog-v1"
SUPPORTED_FEATURE_VERSIONS = frozenset({
    FEATURE_VERSION,
    V3_FEATURE_VERSION,
    PREVIOUS_FEATURE_VERSION,
    LEGACY_FEATURE_VERSION,
})

LEGACY_IMAGE_SIZE = (32, 32)
V3_IMAGE_SIZE = (48, 48)
IMAGE_SIZE = (64, 64)
BLOCK_SIZE = (16, 16)
BLOCK_STRIDE = (8, 8)
CELL_SIZE = (8, 8)
NBINS = 9
COLOR_BINS = (16, 16)
HOG_FEATURE_COUNT = 324
COLOR_FEATURE_COUNT = 256
V3_HOG_FEATURE_COUNT = 900
V3_COLOR_FEATURE_COUNT = 320
V3_FEATURE_COUNT = V3_HOG_FEATURE_COUNT + V3_COLOR_FEATURE_COUNT
V4_HOG_FEATURE_COUNT = 1764
V4_COLOR_FEATURE_COUNT = 320
FEATURE_COUNT = V4_HOG_FEATURE_COUNT + V4_COLOR_FEATURE_COUNT
MIN_TRAIN_CROP_SIZE = 20

_FEATURE_CLAHE = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))


def _numpy_hog(gray, cells_per_axis=4):
    """Deterministic HOG fallback for the 32px, 48px and 64px contracts."""
    gray = np.asarray(gray, dtype=np.float32)
    expected_size = int(cells_per_axis) * 8
    if gray.shape != (expected_size, expected_size):
        raise ValueError(
            f"HOG fallback expects {expected_size}x{expected_size}, got {gray.shape}."
        )
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=1)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=1)
    magnitude, angle = cv2.cartToPolar(gx, gy, angleInDegrees=True)
    angle = np.mod(angle, 180.0)

    hist = np.zeros((cells_per_axis, cells_per_axis, NBINS), dtype=np.float32)
    bin_width = 180.0 / NBINS
    for cy in range(cells_per_axis):
        for cx in range(cells_per_axis):
            y1, y2 = cy * 8, (cy + 1) * 8
            x1, x2 = cx * 8, (cx + 1) * 8
            cell_mag = magnitude[y1:y2, x1:x2]
            cell_ang = angle[y1:y2, x1:x2]
            position = cell_ang / bin_width
            lower = np.floor(position).astype(np.int32) % NBINS
            upper = (lower + 1) % NBINS
            upper_weight = position - np.floor(position)
            lower_weight = 1.0 - upper_weight
            hist[cy, cx] += np.bincount(
                lower.ravel(),
                weights=(cell_mag * lower_weight).ravel(),
                minlength=NBINS,
            )
            hist[cy, cx] += np.bincount(
                upper.ravel(),
                weights=(cell_mag * upper_weight).ravel(),
                minlength=NBINS,
            )

    blocks = []
    eps = 1e-5
    for by in range(cells_per_axis - 1):
        for bx in range(cells_per_axis - 1):
            block = hist[by:by + 2, bx:bx + 2].reshape(-1)
            block = block / np.sqrt(np.sum(block * block) + eps * eps)
            block = np.minimum(block, 0.2)
            block = block / np.sqrt(np.sum(block * block) + eps * eps)
            blocks.append(block)
    return np.concatenate(blocks).astype(np.float32)


if hasattr(cv2, "HOGDescriptor"):
    _HOG = cv2.HOGDescriptor(
        LEGACY_IMAGE_SIZE,
        BLOCK_SIZE,
        BLOCK_STRIDE,
        CELL_SIZE,
        NBINS,
        1,
        4.0,
        0,
        0.2,
        0,
        64,
    )
    _HOG_V3 = cv2.HOGDescriptor(
        V3_IMAGE_SIZE,
        BLOCK_SIZE,
        BLOCK_STRIDE,
        CELL_SIZE,
        NBINS,
        1,
        4.0,
        0,
        0.2,
        0,
        64,
    )
    _HOG_V4 = cv2.HOGDescriptor(
        IMAGE_SIZE,
        BLOCK_SIZE,
        BLOCK_STRIDE,
        CELL_SIZE,
        NBINS,
        1,
        4.0,
        0,
        0.2,
        0,
        64,
    )

    def _compute_hog(gray):
        return _HOG.compute(gray).reshape(-1).astype(np.float32)

    def _compute_hog_v3(gray):
        return _HOG_V3.compute(gray).reshape(-1).astype(np.float32)

    def _compute_hog_v4(gray):
        return _HOG_V4.compute(gray).reshape(-1).astype(np.float32)
else:  # pragma: no cover - OpenCV builds normally expose HOGDescriptor.
    _HOG = None
    _HOG_V3 = None
    _HOG_V4 = None

    def _compute_hog(gray):
        return _numpy_hog(gray, cells_per_axis=4)

    def _compute_hog_v3(gray):
        return _numpy_hog(gray, cells_per_axis=6)

    def _compute_hog_v4(gray):
        return _numpy_hog(gray, cells_per_axis=8)


def _prepare_image(image, interpolation=cv2.INTER_LINEAR, size=LEGACY_IMAGE_SIZE):
    if image is None or getattr(image, "size", 0) == 0:
        raise ValueError("Cannot extract traffic-sign features from an empty image.")
    if getattr(image, "ndim", 0) != 3 or image.shape[2] != 3:
        raise ValueError("Traffic-sign feature extraction expects a BGR color image.")
    return cv2.resize(image, size, interpolation=interpolation)


def _prepare_letterboxed_image(image, size=IMAGE_SIZE):
    """Resize to a square feature size without stretching the sign crop."""
    if image is None or getattr(image, "size", 0) == 0:
        raise ValueError("Cannot extract traffic-sign features from an empty image.")
    if getattr(image, "ndim", 0) != 3 or image.shape[2] != 3:
        raise ValueError("Traffic-sign feature extraction expects a BGR color image.")

    target_width, target_height = (int(size[0]), int(size[1]))
    if target_width < 1 or target_height < 1:
        raise ValueError("Feature image dimensions must be positive.")
    height, width = image.shape[:2]
    if height < 1 or width < 1:
        raise ValueError("Traffic-sign crop must have positive dimensions.")
    scale = min(target_width / float(width), target_height / float(height))
    resized_width = max(1, min(target_width, int(round(width * scale))))
    resized_height = max(1, min(target_height, int(round(height * scale))))
    interpolation = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    resized = cv2.resize(
        image,
        (resized_width, resized_height),
        interpolation=interpolation,
    )
    canvas = np.full(
        (target_height, target_width, 3),
        114,
        dtype=np.uint8,
    )
    x_offset = (target_width - resized_width) // 2
    y_offset = (target_height - resized_height) // 2
    canvas[
        y_offset:y_offset + resized_height,
        x_offset:x_offset + resized_width,
    ] = resized
    return canvas


def _normalized_hs_histogram(hsv, x1, y1, x2, y2, bins=(8, 8)):
    patch = hsv[y1:y2, x1:x2]
    if patch.size == 0:
        return np.zeros(int(bins[0] * bins[1]), dtype=np.float32)
    histogram = cv2.calcHist(
        [patch],
        [0, 1],
        None,
        list(bins),
        [0, 180, 0, 256],
    )
    histogram = cv2.normalize(
        histogram,
        None,
        alpha=1.0,
        norm_type=cv2.NORM_L1,
    )
    return histogram.reshape(-1).astype(np.float32)


def extract_features(image, feature_version=FEATURE_VERSION):
    """Extract versioned features; v3 preserves geometry and spatial colour layout."""
    if feature_version not in SUPPORTED_FEATURE_VERSIONS:
        raise ValueError(f"Unsupported traffic-sign feature version: {feature_version}")

    if feature_version == LEGACY_FEATURE_VERSION:
        resized = _prepare_image(
            image,
            interpolation=cv2.INTER_LINEAR,
            size=LEGACY_IMAGE_SIZE,
        )
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        color_hist = cv2.calcHist(
            [hsv], [0, 1], None, list(COLOR_BINS), [0, 180, 0, 256]
        )
        color_hist = cv2.normalize(
            color_hist, None, alpha=1.0, norm_type=cv2.NORM_L2
        )
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        features = np.concatenate((
            color_hist.reshape(-1).astype(np.float32),
            _compute_hog(gray),
        )).astype(np.float32)
        expected_count = COLOR_FEATURE_COUNT + HOG_FEATURE_COUNT

    elif feature_version == PREVIOUS_FEATURE_VERSION:
        interpolation = (
            cv2.INTER_AREA
            if image is not None and (image.shape[0] > 32 or image.shape[1] > 32)
            else cv2.INTER_LINEAR
        )
        resized = _prepare_image(
            image,
            interpolation=interpolation,
            size=LEGACY_IMAGE_SIZE,
        )
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        color_hist = cv2.calcHist(
            [hsv], [0, 1], None, list(COLOR_BINS), [0, 180, 0, 256]
        )
        color_hist = cv2.normalize(
            color_hist, None, alpha=1.0, norm_type=cv2.NORM_L1
        )
        lab = cv2.cvtColor(resized, cv2.COLOR_BGR2LAB)
        gray = _FEATURE_CLAHE.apply(lab[:, :, 0])
        features = np.concatenate((
            color_hist.reshape(-1).astype(np.float32),
            _compute_hog(gray),
        )).astype(np.float32)
        expected_count = COLOR_FEATURE_COUNT + HOG_FEATURE_COUNT

    else:
        is_v3 = feature_version == V3_FEATURE_VERSION
        target_size = V3_IMAGE_SIZE if is_v3 else IMAGE_SIZE
        resized = _prepare_letterboxed_image(image, size=target_size)
        hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
        global_histogram = _normalized_hs_histogram(
            hsv, 0, 0, target_size[0], target_size[1]
        )
        half_width = target_size[0] // 2
        half_height = target_size[1] // 2
        spatial_histograms = []
        for y1, y2 in ((0, half_height), (half_height, target_size[1])):
            for x1, x2 in ((0, half_width), (half_width, target_size[0])):
                spatial_histograms.append(
                    _normalized_hs_histogram(hsv, x1, y1, x2, y2)
                )
        color_features = np.concatenate(
            (global_histogram, *spatial_histograms)
        ).astype(np.float32)

        lab = cv2.cvtColor(resized, cv2.COLOR_BGR2LAB)
        gray = _FEATURE_CLAHE.apply(lab[:, :, 0])
        hog_features = (
            _compute_hog_v3(gray) if is_v3 else _compute_hog_v4(gray)
        )
        features = np.concatenate(
            (color_features, hog_features)
        ).astype(np.float32)
        expected_count = V3_FEATURE_COUNT if is_v3 else FEATURE_COUNT

    if features.shape != (expected_count,):
        raise RuntimeError(
            f"Traffic-sign feature contract mismatch: expected {expected_count}, "
            f"got {features.shape}"
        )
    return features

def _sample_metadata_path(image_path):
    return Path(image_path).with_suffix(".json")


def _image_digest(image):
    digest = hashlib.sha256()
    digest.update(str(tuple(image.shape)).encode("ascii"))
    digest.update(image.tobytes())
    return digest.hexdigest()


def load_dataset(dataset_path=DATASET_PATH, include_images=False, include_groups=False):
    dataset_path = DATASET_PATH if dataset_path is None else Path(dataset_path)
    if not dataset_path.exists():
        empty = (None, None, None, None) if include_images and include_groups else (
            (None, None, None) if include_images else (
                (None, None, None) if include_groups else (None, None)
            )
        )
        return empty

    # The browser workspace writes metadata identifying genuine sign crops.
    # Older collector output contains full camera frames and must not silently
    # become classification examples.
    require_crop_metadata = (
        dataset_path.resolve() == COLLECTED_DATASET_PATH.resolve()
    )

    labels, features_list, images_list, groups_list = [], [], [], []
    undersized_count = 0
    seen_images = {}
    duplicate_count = 0
    for label_dir in sorted(dataset_path.iterdir()):
        if not label_dir.is_dir() or not label_dir.name.isdigit():
            continue
        label = int(label_dir.name)
        if label not in SIGN_LABELS:
            continue

        for img_path in sorted(label_dir.iterdir()):
            if (
                not img_path.is_file()
                or img_path.suffix.lower() not in {".png", ".jpg", ".jpeg"}
            ):
                continue

            metadata_path = _sample_metadata_path(img_path)
            metadata = {}
            if require_crop_metadata:
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(metadata, dict) or metadata.get("sample_type") != "traffic_sign_crop":
                    continue
            elif metadata_path.exists():
                try:
                    value = json.loads(metadata_path.read_text(encoding="utf-8"))
                    metadata = value if isinstance(value, dict) else {}
                except (OSError, ValueError, TypeError):
                    metadata = {}

            image = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if image is None or image.size == 0:
                logger.warning("Skipping unreadable traffic-sign image: %s", img_path)
                continue

            if min(image.shape[:2]) < MIN_TRAIN_CROP_SIZE:
                undersized_count += 1
                continue

            digest = _image_digest(image)
            previous_label = seen_images.get(digest)
            if previous_label is not None:
                if previous_label != label:
                    raise ValueError(
                        "The same image content appears in different class folders: "
                        f"{img_path} (class {label}) and class {previous_label}."
                    )
                duplicate_count += 1
                continue
            seen_images[digest] = label

            try:
                features_list.append(extract_features(image, FEATURE_VERSION))
            except (ValueError, cv2.error) as exc:
                logger.warning("Skipping invalid traffic-sign image %s: %s", img_path, exc)
                continue
            labels.append(label)
            if include_images:
                images_list.append(image.copy())
            if include_groups:
                session_id = metadata.get("source_session_id")
                frame_sequence = metadata.get("source_frame_sequence")
                if session_id is not None and frame_sequence is not None:
                    group_id = f"frame:{session_id}:{frame_sequence}"
                else:
                    group_id = f"sample:{img_path.relative_to(dataset_path).as_posix()}"
                groups_list.append(group_id)

    if undersized_count:
        logger.warning(
            "Ignored %d traffic-sign crops smaller than %d pixels on one side while loading %s.",
            undersized_count,
            MIN_TRAIN_CROP_SIZE,
            dataset_path,
        )
    if duplicate_count:
        logger.warning(
            "Ignored %d exact duplicate traffic-sign images while loading %s.",
            duplicate_count,
            dataset_path,
        )
    if not features_list:
        if include_images and include_groups:
            return None, None, None, None
        if include_images or include_groups:
            return None, None, None
        return None, None
    base_result = (
        np.asarray(features_list, dtype=np.float32),
        np.asarray(labels, dtype=np.int32),
    )
    if include_images and include_groups:
        return (
            *base_result,
            images_list,
            np.asarray(groups_list, dtype=str),
        )
    if include_images:
        return (*base_result, images_list)
    if include_groups:
        return (*base_result, np.asarray(groups_list, dtype=str))
    return base_result


def load_model_metadata(model_file=MODEL_FILE):
    metadata_file = Path(model_file).with_suffix(Path(model_file).suffix + ".metadata.json")
    try:
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return metadata if isinstance(metadata, dict) else None


def model_feature_version(model_file=MODEL_FILE):
    metadata = load_model_metadata(model_file)
    version = metadata.get("feature_version") if metadata else None
    if version in SUPPORTED_FEATURE_VERSIONS:
        return version
    # Existing unversioned assets were trained with the original v1 contract.
    return LEGACY_FEATURE_VERSION


def _valid_metadata(metadata, model_type):
    if metadata is None:
        return True
    try:
        mapping = {
            int(key): value
            for key, value in metadata.get("class_mapping", {}).items()
        }
    except (AttributeError, TypeError, ValueError):
        return False
    return (
        metadata.get("model_type") == model_type
        and mapping == SIGN_LABELS
        and metadata.get("feature_version", LEGACY_FEATURE_VERSION)
        in SUPPORTED_FEATURE_VERSIONS
    )


def load_model_compatible(model_file=MODEL_FILE):
    model_file = Path(model_file)
    if not model_file.exists():
        legacy = Path(BASE_DIR) / "rf_model.xml"
        if legacy.exists():
            model_file = legacy
        else:
            return None

    metadata = load_model_metadata(model_file)
    metadata_path = model_file.with_suffix(model_file.suffix + ".metadata.json")
    if metadata_path.exists() and metadata is None:
        logger.error("Ignoring traffic-sign model with unreadable metadata: %s", metadata_path)
        return None
    model = None
    model_type = None
    try:
        model = cv2.ml.SVM_load(str(model_file))
        model_type = "svm"
    except Exception:
        try:
            model = cv2.ml.RTrees_load(str(model_file))
            model_type = "rtrees"
        except Exception:
            return None

    if not _valid_metadata(metadata, model_type):
        logger.error(
            "Ignoring traffic-sign model %s because its metadata does not match "
            "the model type, labels or feature contract.",
            model_file,
        )
        return None
    return model


def _new_svm():
    svm = cv2.ml.SVM_create()
    svm.setType(cv2.ml.SVM_C_SVC)
    svm.setKernel(cv2.ml.SVM_RBF)
    return svm


def _lighting_variants(image):
    """Create deterministic dark/bright variants without changing the label."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    variants = []
    for gamma in (0.72, 1.38):
        lookup = np.array(
            [np.clip(((value / 255.0) ** gamma) * 255.0, 0, 255)
             for value in range(256)],
            dtype=np.uint8,
        )
        adjusted = hsv.copy()
        adjusted[:, :, 2] = cv2.LUT(adjusted[:, :, 2], lookup)
        # A small saturation reduction models low-light/washed camera colour
        # without altering hue or introducing random, non-reproducible noise.
        adjusted[:, :, 1] = np.clip(
            adjusted[:, :, 1].astype(np.float32) * 0.90,
            0,
            255,
        ).astype(np.uint8)
        variants.append(cv2.cvtColor(adjusted, cv2.COLOR_HSV2BGR))
    return variants


def _directional_rotation_variants(image, label):
    """Create label-correct arrow-sign rotations without modifying the source."""
    label = int(label)
    variants = []
    if label == 4:  # STRAIGHT -> TURN RIGHT / TURN LEFT
        variants.append((cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE), 2))
        variants.append((cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE), 3))
    elif label == 3:  # TURN LEFT -> TURN RIGHT
        variants.append((cv2.rotate(image, cv2.ROTATE_180), 2))
    elif label == 2:  # TURN RIGHT -> TURN LEFT
        variants.append((cv2.rotate(image, cv2.ROTATE_180), 3))
    return variants


def _directional_rotation_features(images, labels):
    """Extract features for synthetic directional classes derived from sources."""
    feature_rows = []
    expanded_labels = []
    for image, label in zip(images, labels):
        for rotated, target_label in _directional_rotation_variants(image, label):
            feature_rows.append(extract_features(rotated, FEATURE_VERSION))
            expanded_labels.append(int(target_label))
    return (
        np.asarray(feature_rows, dtype=np.float32).reshape(-1, FEATURE_COUNT),
        np.asarray(expanded_labels, dtype=np.int32),
    )


def _augment_training_data(images, labels, directional_rotation=False):
    """Augment the training partition only, preventing validation leakage."""
    feature_rows = []
    expanded_labels = []
    for image, label in zip(images, labels):
        labelled_images = [(image, int(label))]
        if directional_rotation:
            labelled_images.extend(_directional_rotation_variants(image, label))
        for labelled_image, target_label in labelled_images:
            for sample in (labelled_image, *_lighting_variants(labelled_image)):
                feature_rows.append(extract_features(sample, FEATURE_VERSION))
                expanded_labels.append(int(target_label))
    return (
        np.asarray(feature_rows, dtype=np.float32),
        np.asarray(expanded_labels, dtype=np.int32),
    )


def _select_svm_hyperparameters(features, labels):
    """Tune on original captures only, before any augmented copies are made."""
    class_ids, class_counts = np.unique(labels, return_counts=True)
    if len(class_ids) < 2:
        raise ValueError("SVM parameter selection requires at least two classes.")
    folds = min(5, int(class_counts.min()))
    if folds < 2:
        raise ValueError("Each training class needs at least two samples for SVM tuning.")

    selector = _new_svm()
    trained = selector.trainAuto(
        np.ascontiguousarray(features, dtype=np.float32),
        cv2.ml.ROW_SAMPLE,
        np.asarray(labels, dtype=np.int32),
        folds,
    )
    if not trained:
        raise RuntimeError("OpenCV could not tune the traffic-sign SVM.")
    return float(selector.getC()), float(selector.getGamma())


def _train_svm(features, labels, c_value, gamma_value):
    """Fit the deployed SVM using parameters selected without augmented leakage."""
    svm = _new_svm()
    svm.setC(float(c_value))
    svm.setGamma(float(gamma_value))
    trained = svm.train(
        np.ascontiguousarray(features, dtype=np.float32),
        cv2.ml.ROW_SAMPLE,
        np.asarray(labels, dtype=np.int32),
    )
    if not trained:
        raise RuntimeError("OpenCV could not train the traffic-sign SVM.")
    return svm


def _stratified_split(labels, groups=None, test_fraction=0.2, seed=42):
    labels = np.asarray(labels, dtype=np.int32).reshape(-1)
    rng = np.random.default_rng(seed)
    class_ids, class_counts = np.unique(labels, return_counts=True)
    for class_id, count in zip(class_ids, class_counts):
        if int(count) < 3:
            raise ValueError(
                f"Class {int(class_id)} needs at least 3 unique images for a held-out evaluation."
            )

    if groups is None:
        train_indices, test_indices = [], []
        for class_id in sorted(int(value) for value in class_ids):
            class_indices = np.flatnonzero(labels == class_id)
            shuffled = rng.permutation(class_indices)
            test_count = max(1, int(round(len(shuffled) * test_fraction)))
            test_count = min(test_count, len(shuffled) - 2)
            test_indices.extend(shuffled[:test_count].tolist())
            train_indices.extend(shuffled[test_count:].tolist())
        return np.asarray(train_indices), np.asarray(test_indices)

    group_values = np.asarray(groups).reshape(-1)
    if len(group_values) != len(labels):
        raise ValueError("Capture group and label counts do not match.")

    members = {}
    for index, group_id in enumerate(group_values.tolist()):
        members.setdefault(str(group_id), []).append(index)
    group_ids = list(members)
    rng.shuffle(group_ids)

    targets = {
        int(class_id): min(
            int(count) - 2,
            max(1, int(round(int(count) * test_fraction))),
        )
        for class_id, count in zip(class_ids, class_counts)
    }
    total_by_class = {
        int(class_id): int(count)
        for class_id, count in zip(class_ids, class_counts)
    }
    selected_groups = set()
    test_by_class = {class_id: 0 for class_id in targets}
    group_counts = {}
    for group_id, indices in members.items():
        values, counts = np.unique(labels[indices], return_counts=True)
        group_counts[group_id] = {
            int(class_id): int(count)
            for class_id, count in zip(values, counts)
        }

    while any(test_by_class[class_id] < targets[class_id] for class_id in targets):
        best_group = None
        best_score = 0.0
        for group_id in group_ids:
            if group_id in selected_groups:
                continue
            counts = group_counts[group_id]
            if any(
                total_by_class[class_id] - test_by_class[class_id] - amount < 2
                for class_id, amount in counts.items()
            ):
                continue
            gain = sum(
                min(
                    max(0, targets[class_id] - test_by_class[class_id]),
                    amount,
                )
                for class_id, amount in counts.items()
            )
            overshoot = sum(
                max(0, amount - max(0, targets[class_id] - test_by_class[class_id]))
                for class_id, amount in counts.items()
            )
            # Prefer any group that advances a class toward holdout while
            # gently penalizing groups that contain already-satisfied classes.
            # A hard penalty can make a valid mixed-class frame impossible to
            # select even when keeping two training examples per class is safe.
            score = float(gain) / (1.0 + (0.05 * float(overshoot)))
            if score > best_score:
                best_score = score
                best_group = group_id
        if best_group is None:
            missing = [
                str(class_id)
                for class_id in targets
                if test_by_class[class_id] < 1
            ]
            raise ValueError(
                "A capture-frame-safe validation split is not possible for class(es) "
                + ", ".join(missing)
                + ". Capture samples from more distinct camera frames."
            )
        selected_groups.add(best_group)
        for class_id, amount in group_counts[best_group].items():
            test_by_class[class_id] += amount

    test_indices = [
        index
        for group_id in selected_groups
        for index in members[group_id]
    ]
    test_index_set = set(test_indices)
    train_indices = [
        index for index in range(len(labels)) if index not in test_index_set
    ]
    return np.asarray(train_indices, dtype=np.int64), np.asarray(test_indices, dtype=np.int64)


def _evaluation_report(true_labels, predicted_labels, labels):
    matrix = {}
    per_class = {}
    for class_id in labels:
        tp = int(np.sum((true_labels == class_id) & (predicted_labels == class_id)))
        fp = int(np.sum((true_labels != class_id) & (predicted_labels == class_id)))
        fn = int(np.sum((true_labels == class_id) & (predicted_labels != class_id)))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = (
            2.0 * precision * recall / (precision + recall)
            if precision + recall else 0.0
        )
        per_class[str(class_id)] = {
            "label": SIGN_LABELS[class_id],
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": int(np.sum(true_labels == class_id)),
        }
        matrix[str(class_id)] = {
            str(other_id): int(np.sum(
                (true_labels == class_id) & (predicted_labels == other_id)
            ))
            for other_id in labels
        }
    return {
        "accuracy": float(np.mean(true_labels == predicted_labels)),
        "samples": int(len(true_labels)),
        "per_class": per_class,
        "confusion_matrix": matrix,
    }


def train_and_evaluate(
    retrain=False,
    dataset_path=DATASET_PATH,
    model_file=MODEL_FILE,
    directional_rotation_augmentation=False,
):
    model_file = Path(model_file)
    dataset_path = DATASET_PATH if dataset_path is None else Path(dataset_path)
    directional_rotation_augmentation = bool(directional_rotation_augmentation)
    if not retrain:
        model = load_model_compatible(model_file)
        if model is not None:
            return model

    features, labels, images, groups = load_dataset(
        dataset_path,
        include_images=True,
        include_groups=True,
    )
    if features is None:
        return load_model_compatible(model_file)

    classes, class_counts = np.unique(labels, return_counts=True)
    if len(classes) < 2:
        raise ValueError("Training requires at least two numeric sign classes.")
    if int(class_counts.min()) < 3:
        missing = [
            f"{SIGN_LABELS[int(class_id)]}={int(count)}"
            for class_id, count in zip(classes, class_counts)
            if count < 3
        ]
        raise ValueError(
            "Each class needs at least 3 unique images for independent evaluation: "
            + ", ".join(missing)
        )

    train_indices, test_indices = _stratified_split(labels, groups=groups)

    # Select hyperparameters using only original training captures. Augmented
    # variants are generated only after selection, so one source image cannot
    # leak into separate trainAuto folds through its brightness variants.
    evaluation_c, evaluation_gamma = _select_svm_hyperparameters(
        features[train_indices],
        labels[train_indices],
    )
    training_images = [images[int(index)] for index in train_indices]
    training_labels = labels[train_indices]
    evaluation_features, evaluation_labels = _augment_training_data(
        training_images,
        training_labels,
        directional_rotation=directional_rotation_augmentation,
    )
    evaluation_model = _train_svm(
        evaluation_features,
        evaluation_labels,
        evaluation_c,
        evaluation_gamma,
    )
    _, predicted = evaluation_model.predict(features[test_indices])
    predicted_labels = predicted.reshape(-1).astype(np.int32)
    evaluation_rejector_features = features[train_indices]
    evaluation_rejector_labels = labels[train_indices]
    if directional_rotation_augmentation:
        rotated_features, rotated_labels = _directional_rotation_features(
            training_images,
            training_labels,
        )
        if len(rotated_labels):
            evaluation_rejector_features = np.vstack((
                evaluation_rejector_features,
                rotated_features,
            ))
            evaluation_rejector_labels = np.concatenate((
                evaluation_rejector_labels,
                rotated_labels,
            ))
    evaluation_rejector = calibrate_class_envelopes(
        evaluation_rejector_features,
        evaluation_rejector_labels,
    )
    report_class_ids = set(int(value) for value in classes)
    if directional_rotation_augmentation:
        report_class_ids.update(
            int(value) for value in evaluation_rejector_labels
        )
    report = _evaluation_report(
        labels[test_indices],
        predicted_labels,
        sorted(report_class_ids),
    )
    open_predictions = []
    rejected_count = 0
    for sample_features, raw_label in zip(features[test_indices], predicted_labels):
        decision = classify_with_envelope(
            sample_features,
            int(raw_label),
            evaluation_rejector,
        )
        if decision["accepted"]:
            open_predictions.append(int(raw_label))
        else:
            open_predictions.append(-1)
            rejected_count += 1
    open_predictions = np.asarray(open_predictions, dtype=np.int32)
    open_true = labels[test_indices]
    true_stop = open_true == 1
    predicted_stop = open_predictions == 1
    stop_true_positives = int(np.sum(true_stop & predicted_stop))
    stop_false_positives = int(np.sum((~true_stop) & predicted_stop))
    report["open_set"] = {
        "algorithm": evaluation_rejector["algorithm"],
        "accuracy": float(np.mean(open_predictions == open_true)),
        "rejected_samples": int(rejected_count),
        "prototype_count": int(len(evaluation_rejector["features"])),
        "rejection_rate": float(rejected_count / len(open_predictions)),
        "accepted_samples": int(len(open_predictions) - rejected_count),
        "stop_precision": (
            stop_true_positives / (stop_true_positives + stop_false_positives)
            if stop_true_positives + stop_false_positives else 0.0
        ),
        "stop_recall": (
            stop_true_positives / int(np.sum(true_stop))
            if int(np.sum(true_stop)) else 0.0
        ),
        "stop_false_positives": stop_false_positives,
        "note": "Unknown rejections count as incorrect in this held-out known-class evaluation.",
    }

    # Refit on every eligible sample after evaluation. Parameter selection is
    # still performed on original captures, then lighting variants are added.
    deployed_c, deployed_gamma = _select_svm_hyperparameters(features, labels)
    deployed_features, deployed_labels = _augment_training_data(
        images,
        labels,
        directional_rotation=directional_rotation_augmentation,
    )
    svm = _train_svm(
        deployed_features,
        deployed_labels,
        deployed_c,
        deployed_gamma,
    )
    rejector_features = features
    rejector_labels = labels
    directional_rotation_sample_count = 0
    if directional_rotation_augmentation:
        rotated_features, rotated_labels = _directional_rotation_features(images, labels)
        directional_rotation_sample_count = int(len(rotated_labels))
        if directional_rotation_sample_count:
            rejector_features = np.vstack((rejector_features, rotated_features))
            rejector_labels = np.concatenate((rejector_labels, rotated_labels))
    deployed_rejector = calibrate_class_envelopes(rejector_features, rejector_labels)
    _calibration_path, calibration_fingerprint = save_calibration(
        model_file,
        deployed_rejector["features"],
        deployed_rejector["labels"],
    )
    model_file.parent.mkdir(parents=True, exist_ok=True)
    svm.save(str(model_file))

    metadata = {
        "model_type": "svm",
        "feature_version": FEATURE_VERSION,
        "feature_contract": (
            "64x64 aspect-preserving letterbox; 8x8 global H-S histogram plus "
            "four 8x8 quadrant histograms (L1); 64x64 HOG with 16x16 blocks, "
            "8x8 cells and 9 orientation bins on CLAHE-normalized Lab luminance"
        ),
        "image_size": list(IMAGE_SIZE),
        "feature_count": FEATURE_COUNT,
        "minimum_training_crop_side_px": MIN_TRAIN_CROP_SIZE,
        "class_mapping": {str(key): value for key, value in SIGN_LABELS.items()},
        "dataset_path": str(dataset_path),
        "training_samples": int(len(labels)),
        "training_augmentation": {
            "variants_per_original": 2,
            "gamma_values": [0.72, 1.38],
            "saturation_scale": 0.90,
            "applied_to": "training_partition_only",
        },
        "directional_rotation_augmentation": {
            "enabled": directional_rotation_augmentation,
            "applied_to": "training_partition_only",
            "transforms": {
                "STRAIGHT": {
                    "clockwise_90": "TURN RIGHT",
                    "counterclockwise_90": "TURN LEFT",
                },
                "TURN LEFT": {"rotate_180": "TURN RIGHT"},
                "TURN RIGHT": {"rotate_180": "TURN LEFT"},
            } if directional_rotation_augmentation else {},
        },
        "open_set_rejection": {
            "algorithm": deployed_rejector["algorithm"],
            "neighbors": deployed_rejector["neighbors"],
            "thresholds": deployed_rejector["thresholds"],
            "class_counts": deployed_rejector["class_counts"],
            "prototype_counts": deployed_rejector["prototype_counts"],
            "max_prototypes_per_class": deployed_rejector["max_prototypes_per_class"],
            "artifact": model_file.name + ".rejection.npz",
            "fingerprint": calibration_fingerprint,
        },
    }
    model_file.with_suffix(model_file.suffix + ".metadata.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    report.update({
        "feature_version": FEATURE_VERSION,
        "training_samples": int(len(train_indices)),
        "augmented_training_samples": int(len(evaluation_labels)),
        "deployed_samples": int(len(labels)),
        "deployed_augmented_samples": int(len(deployed_labels)),
        "directional_rotation_augmentation": {
            "enabled": directional_rotation_augmentation,
            "generated_samples": directional_rotation_sample_count,
            "applied_to": "training_partition_only",
        },
        "dataset_path": str(dataset_path),
        "split_seed": 42,
        "validation_groups": int(len(set(groups[test_indices].tolist()))),
        "training_groups": int(len(set(groups[train_indices].tolist()))),
        "svm_parameters": {
            "C": float(deployed_c),
            "gamma": float(deployed_gamma),
        },
    })
    model_file.with_suffix(model_file.suffix + ".report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    logger.info(
        "Trained traffic-sign SVM: %d samples, held-out accuracy %.3f",
        len(labels),
        report["accuracy"],
    )
    return svm


def get_label(model, image, feature_version=None):
    if model is None or image is None or getattr(image, "size", 0) == 0:
        return 0
    if feature_version is None:
        feature_version = model_feature_version(MODEL_FILE)
    try:
        features = extract_features(image, feature_version)
        _, result = model.predict(
            np.asarray([features], dtype=np.float32)
        )
        label = int(result[0][0])
        return label if label in SIGN_LABELS else 0
    except Exception:
        logger.exception("Traffic-sign classification failed")
        return 0
