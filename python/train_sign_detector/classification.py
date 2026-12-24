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


logger = logging.getLogger(__name__)
PACKAGE_DIR = Path(__file__).resolve().parent
DATASET_PATH = PACKAGE_DIR / "dataset"
COLLECTED_DATASET_PATH = PACKAGE_DIR / "collected_dataset"
MODEL_FILE = Path(BASE_DIR) / "assets" / "svm_model.xml"
MODEL_METADATA_FILE = MODEL_FILE.with_suffix(MODEL_FILE.suffix + ".metadata.json")
MODEL_REPORT_FILE = MODEL_FILE.with_suffix(MODEL_FILE.suffix + ".report.json")

FEATURE_VERSION = "hs-hist-hog-clahe-v2"
LEGACY_FEATURE_VERSION = "hs-hist-hog-v1"

WIN_SIZE = (32, 32)
BLOCK_SIZE = (16, 16)
BLOCK_STRIDE = (8, 8)
CELL_SIZE = (8, 8)
NBINS = 9
IMAGE_SIZE = (32, 32)
COLOR_BINS = (16, 16)
HOG_FEATURE_COUNT = 324
COLOR_FEATURE_COUNT = 256
FEATURE_COUNT = HOG_FEATURE_COUNT + COLOR_FEATURE_COUNT

_FEATURE_CLAHE = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))


def _numpy_hog(gray):
    """Deterministic HOG fallback matching the 32x32/9-bin descriptor layout."""
    gray = np.asarray(gray, dtype=np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=1)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=1)
    magnitude, angle = cv2.cartToPolar(gx, gy, angleInDegrees=True)
    angle = np.mod(angle, 180.0)

    hist = np.zeros((4, 4, NBINS), dtype=np.float32)
    bin_width = 180.0 / NBINS
    for cy in range(4):
        for cx in range(4):
            cell_mag = magnitude[cy * 8:(cy + 1) * 8, cx * 8:(cx + 1) * 8]
            cell_ang = angle[cy * 8:(cy + 1) * 8, cx * 8:(cx + 1) * 8]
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
    for by in range(3):
        for bx in range(3):
            block = hist[by:by + 2, bx:bx + 2].reshape(-1)
            block = block / np.sqrt(np.sum(block * block) + eps * eps)
            block = np.minimum(block, 0.2)
            block = block / np.sqrt(np.sum(block * block) + eps * eps)
            blocks.append(block)
    return np.concatenate(blocks).astype(np.float32)


if hasattr(cv2, "HOGDescriptor"):
    _HOG = cv2.HOGDescriptor(
        WIN_SIZE,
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
else:  # pragma: no cover - OpenCV builds normally expose HOGDescriptor.
    _HOG = None

    def _compute_hog(gray):
        return _numpy_hog(gray)


def _prepare_image(image, interpolation=cv2.INTER_LINEAR):
    if image is None or getattr(image, "size", 0) == 0:
        raise ValueError("Cannot extract traffic-sign features from an empty image.")
    if getattr(image, "ndim", 0) != 3 or image.shape[2] != 3:
        raise ValueError("Traffic-sign feature extraction expects a BGR color image.")
    return cv2.resize(image, IMAGE_SIZE, interpolation=interpolation)


def extract_features(image, feature_version=FEATURE_VERSION):
    """Return one fixed-length feature vector for both training and inference.

    v1 preserves the original 580-value Random Trees/SVM feature pipeline
    exactly (including OpenCV's default linear resize and L2 colour histogram).
    v2 applies CLAHE to luminance and uses an L1-normalized H-S histogram.
    """
    if feature_version not in {FEATURE_VERSION, LEGACY_FEATURE_VERSION}:
        raise ValueError(f"Unsupported traffic-sign feature version: {feature_version}")
    interpolation = (
        cv2.INTER_LINEAR
        if feature_version == LEGACY_FEATURE_VERSION
        else (
            cv2.INTER_AREA
            if image is not None and (image.shape[0] > 32 or image.shape[1] > 32)
            else cv2.INTER_LINEAR
        )
    )
    resized = _prepare_image(image, interpolation)

    hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)
    color_hist = cv2.calcHist(
        [hsv], [0, 1], None, list(COLOR_BINS), [0, 180, 0, 256]
    )
    histogram_norm = (
        cv2.NORM_L2
        if feature_version == LEGACY_FEATURE_VERSION
        else cv2.NORM_L1
    )
    color_hist = cv2.normalize(
        color_hist, None, alpha=1.0, norm_type=histogram_norm
    )
    color_features = color_hist.reshape(-1).astype(np.float32)

    if feature_version == LEGACY_FEATURE_VERSION:
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    else:
        lab = cv2.cvtColor(resized, cv2.COLOR_BGR2LAB)
        luminance = lab[:, :, 0]
        gray = _FEATURE_CLAHE.apply(luminance)

    hog_features = _compute_hog(gray)
    features = np.concatenate((color_features, hog_features)).astype(np.float32)
    if features.shape != (FEATURE_COUNT,):
        raise RuntimeError(
            f"Traffic-sign feature contract mismatch: expected {FEATURE_COUNT}, "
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


def load_dataset(dataset_path=DATASET_PATH, include_images=False):
    dataset_path = DATASET_PATH if dataset_path is None else Path(dataset_path)
    if not dataset_path.exists():
        return (None, None, None) if include_images else (None, None)

    # The browser workspace writes metadata identifying genuine sign crops.
    # Older collector output contains full camera frames and must not silently
    # become classification examples.
    require_crop_metadata = (
        dataset_path.resolve() == COLLECTED_DATASET_PATH.resolve()
    )

    labels, features_list, images_list = [], [], []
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
            if require_crop_metadata:
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(metadata, dict) or metadata.get("sample_type") != "traffic_sign_crop":
                    continue

            image = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if image is None or image.size == 0:
                logger.warning("Skipping unreadable traffic-sign image: %s", img_path)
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

    if duplicate_count:
        logger.warning(
            "Ignored %d exact duplicate traffic-sign images while loading %s.",
            duplicate_count,
            dataset_path,
        )
    if not features_list:
        return (None, None, None) if include_images else (None, None)
    base_result = (
        np.asarray(features_list, dtype=np.float32),
        np.asarray(labels, dtype=np.int32),
    )
    return (*base_result, images_list) if include_images else base_result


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
    if version in {FEATURE_VERSION, LEGACY_FEATURE_VERSION}:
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
        in {FEATURE_VERSION, LEGACY_FEATURE_VERSION}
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


def _augment_training_data(images, labels):
    """Augment only the training partition to prevent holdout leakage."""
    feature_rows = []
    expanded_labels = []
    for image, label in zip(images, labels):
        for sample in (image, *_lighting_variants(image)):
            feature_rows.append(extract_features(sample, FEATURE_VERSION))
            expanded_labels.append(int(label))
    return (
        np.asarray(feature_rows, dtype=np.float32),
        np.asarray(expanded_labels, dtype=np.int32),
    )


def _train_svm(features, labels):
    svm = _new_svm()
    # trainAuto selects C/gamma by cross-validation. A smaller fold count
    # keeps this practical on the Raspberry Pi while retaining validation.
    folds = min(5, max(2, len(features) // 2))
    trained = svm.trainAuto(
        features,
        cv2.ml.ROW_SAMPLE,
        labels,
        folds,
    )
    if not trained:
        raise RuntimeError("OpenCV could not train the traffic-sign SVM.")
    return svm


def _stratified_split(labels, test_fraction=0.2, seed=42):
    rng = np.random.default_rng(seed)
    train_indices, test_indices = [], []
    for class_id in sorted(set(int(value) for value in labels.tolist())):
        class_indices = np.flatnonzero(labels == class_id)
        if len(class_indices) < 3:
            raise ValueError(
                f"Class {class_id} needs at least 3 unique images for a held-out evaluation."
            )
        shuffled = rng.permutation(class_indices)
        test_count = max(1, int(round(len(shuffled) * test_fraction)))
        test_count = min(test_count, len(shuffled) - 2)
        test_indices.extend(shuffled[:test_count].tolist())
        train_indices.extend(shuffled[test_count:].tolist())
    return np.asarray(train_indices), np.asarray(test_indices)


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
):
    model_file = Path(model_file)
    dataset_path = DATASET_PATH if dataset_path is None else Path(dataset_path)
    if not retrain:
        model = load_model_compatible(model_file)
        if model is not None:
            return model

    features, labels, images = load_dataset(dataset_path, include_images=True)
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

    train_indices, test_indices = _stratified_split(labels)
    evaluation_features, evaluation_labels = _augment_training_data(
        [images[int(index)] for index in train_indices],
        labels[train_indices],
    )
    evaluation_model = _train_svm(evaluation_features, evaluation_labels)
    _, predicted = evaluation_model.predict(features[test_indices])
    report = _evaluation_report(
        labels[test_indices],
        predicted.reshape(-1).astype(np.int32),
        sorted(int(value) for value in classes),
    )

    # Refit the deployed model on every eligible sample after the held-out
    # score has been recorded. The held-out images never participate in the
    # evaluation model's fit.
    deployed_features, deployed_labels = _augment_training_data(images, labels)
    svm = _train_svm(deployed_features, deployed_labels)
    model_file.parent.mkdir(parents=True, exist_ok=True)
    svm.save(str(model_file))

    metadata = {
        "model_type": "svm",
        "feature_version": FEATURE_VERSION,
        "feature_contract": (
            "H-S 16x16 L1-normalized HSV histogram + 32x32 HOG computed from "
            "CLAHE-normalized Lab luminance"
        ),
        "image_size": list(IMAGE_SIZE),
        "feature_count": FEATURE_COUNT,
        "class_mapping": {str(key): value for key, value in SIGN_LABELS.items()},
        "dataset_path": str(dataset_path),
        "training_samples": int(len(labels)),
        "training_augmentation": {
            "variants_per_original": 2,
            "gamma_values": [0.72, 1.38],
            "saturation_scale": 0.90,
            "applied_to": "training_partition_only",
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
        "dataset_path": str(dataset_path),
        "split_seed": 42,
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
