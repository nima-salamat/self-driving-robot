"""Safe storage for manually labelled traffic-sign crops."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import cv2

from .labels import SIGN_LABELS, label_name


_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
_SAMPLE_PREFIX = re.compile(r"^(\d{6})_")


class SignDatasetStore:
    """Store image crops in the numeric folder layout consumed by the trainer."""

    def __init__(self, dataset_dir):
        self.dataset_dir = Path(dataset_dir)
        self.dataset_dir.mkdir(parents=True, exist_ok=True)
        for class_id in SIGN_LABELS:
            (self.dataset_dir / str(class_id)).mkdir(parents=True, exist_ok=True)

    def _class_dir(self, class_id):
        if isinstance(class_id, bool):
            raise ValueError("Invalid traffic-sign class.")
        try:
            class_id = int(class_id)
        except (TypeError, ValueError):
            raise ValueError("Invalid traffic-sign class.") from None
        if class_id not in SIGN_LABELS:
            raise ValueError("Unsupported traffic-sign class.")
        directory = self.dataset_dir / str(class_id)
        directory.mkdir(parents=True, exist_ok=True)
        return class_id, directory

    def _image_paths(self, class_id):
        _, directory = self._class_dir(class_id)
        root = directory.resolve()
        return sorted(
            (
                path for path in directory.iterdir()
                if path.is_file()
                and path.suffix.lower() in _IMAGE_SUFFIXES
                and path.resolve().parent == root
            ),
            key=lambda path: (
                int(_SAMPLE_PREFIX.match(path.stem).group(1))
                if _SAMPLE_PREFIX.match(path.stem) else 0,
                path.name.lower(),
            ),
        )

    def count(self, class_id=None):
        if class_id is not None:
            return len(self._image_paths(class_id))
        return sum(len(self._image_paths(class_id)) for class_id in SIGN_LABELS)

    def _metadata_path(self, image_path):
        return Path(image_path).with_suffix(".json")

    def load_metadata(self, image_path):
        path = self._metadata_path(image_path)
        if not path.exists():
            return {}
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}

    def next_path(self, class_id):
        class_id, directory = self._class_dir(class_id)
        indices = []
        for path in self._image_paths(class_id):
            match = _SAMPLE_PREFIX.match(path.stem)
            if match:
                indices.append(int(match.group(1)))
        index = max(indices, default=0) + 1
        return directory / f"{index:06d}_{label_name(class_id).replace(' ', '_')}.png"

    def save(self, image, class_id, metadata):
        class_id, _ = self._class_dir(class_id)
        if image is None or getattr(image, "size", 0) == 0:
            raise ValueError("Cannot save an empty traffic-sign crop.")
        if getattr(image, "ndim", 0) != 3 or image.shape[2] != 3:
            raise ValueError("Traffic-sign crops must be three-channel color images.")

        path = self.next_path(class_id)
        temp_image = path.with_name(f".{path.stem}.{time.time_ns()}.tmp.png")
        metadata_path = self._metadata_path(path)
        temp_metadata = metadata_path.with_name(
            f".{metadata_path.name}.{time.time_ns()}.tmp"
        )
        payload = dict(metadata or {})
        payload.update({
            "sample_type": "traffic_sign_crop",
            "label_id": class_id,
            "label": label_name(class_id),
            "filename": path.name,
        })

        try:
            if not cv2.imwrite(str(temp_image), image):
                raise OSError(f"Failed to write traffic-sign crop: {path.name}")
            serialized = json.dumps(
                payload,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            )
            temp_metadata.write_text(serialized, encoding="utf-8")
            temp_image.replace(path)
            temp_metadata.replace(metadata_path)
        except Exception:
            for candidate in (temp_image, temp_metadata, path, metadata_path):
                try:
                    candidate.unlink()
                except OSError:
                    pass
            raise

        return self.describe(path, class_id)

    def resolve(self, class_id, filename):
        class_id, directory = self._class_dir(class_id)
        name = Path(str(filename)).name
        if name != str(filename) or Path(name).suffix.lower() not in _IMAGE_SUFFIXES:
            raise ValueError("Invalid traffic-sign image filename.")
        path = (directory / name).resolve()
        if path.parent != directory.resolve():
            raise ValueError("Invalid traffic-sign image path.")
        return path

    def describe(self, path, class_id):
        path = Path(path)
        metadata = self.load_metadata(path)
        try:
            size_bytes = path.stat().st_size
        except OSError:
            size_bytes = 0
        return {
            "class_id": int(class_id),
            "label": label_name(class_id),
            "filename": path.name,
            "url": f"/api/samples/{int(class_id)}/{path.name}",
            "size_bytes": size_bytes,
            "metadata": metadata,
        }

    def samples(self, class_id=None):
        class_ids = [int(class_id)] if class_id is not None else sorted(SIGN_LABELS)
        result = []
        for current_id in class_ids:
            for path in self._image_paths(current_id):
                result.append(self.describe(path, current_id))
        return result

    def folders(self):
        result = []
        for class_id in sorted(SIGN_LABELS):
            samples = self.samples(class_id)
            result.append({
                "class_id": class_id,
                "label": label_name(class_id),
                "count": len(samples),
                "preview_url": samples[-1]["url"] if samples else None,
            })
        return result

    def delete(self, class_id, filename):
        path = self.resolve(class_id, filename)
        if not path.exists() or not path.is_file():
            return False
        path.unlink()
        try:
            self._metadata_path(path).unlink()
        except FileNotFoundError:
            pass
        return True

    def delete_many(self, samples):
        """Delete a validated batch of crops and their metadata sidecars."""
        if not isinstance(samples, list) or not samples:
            raise ValueError("Select at least one sample to delete.")

        targets = []
        seen = set()
        for item in samples:
            if not isinstance(item, dict):
                raise ValueError("Every selected sample must include a class and filename.")
            raw_class_id = item.get("class_id")
            if isinstance(raw_class_id, bool):
                raise ValueError("Invalid traffic-sign class.")
            try:
                class_id = int(raw_class_id)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Invalid traffic-sign class.") from None
            filename = item.get("filename")
            if not isinstance(filename, str):
                raise ValueError("Invalid traffic-sign image filename.")

            path = self.resolve(class_id, filename)
            key = (class_id, path.name)
            if key in seen:
                raise ValueError(f"Duplicate sample in deletion list: {path.name}")
            seen.add(key)
            if not path.exists() or not path.is_file():
                raise FileNotFoundError(f"Sample not found: {path.name}")
            targets.append((class_id, path))

        # Move the full batch out of its class folders first. If any move fails,
        # restore everything already moved so a failed request does not delete
        # only part of the user's reviewed selection.
        import shutil

        staging = self.dataset_dir / f".bulk-delete-{time.time_ns()}"
        staging.mkdir()
        moved = []
        try:
            for index, (_class_id, path) in enumerate(targets):
                staged_image = staging / f"{index:06d}.image"
                path.replace(staged_image)
                moved.append((staged_image, path))

                metadata_path = self._metadata_path(path)
                if metadata_path.exists():
                    staged_metadata = staging / f"{index:06d}.metadata"
                    metadata_path.replace(staged_metadata)
                    moved.append((staged_metadata, metadata_path))
        except Exception:
            for staged_path, original_path in reversed(moved):
                if staged_path.exists():
                    original_path.parent.mkdir(parents=True, exist_ok=True)
                    staged_path.replace(original_path)
            try:
                staging.rmdir()
            except OSError:
                pass
            raise

        # Hidden staging content is outside the numbered class directories and
        # is never considered a dataset sample. Cleanup failure must not make
        # already-completed user deletion look like a failed/partial operation.
        shutil.rmtree(staging, ignore_errors=True)
        return [
            {"class_id": class_id, "filename": path.name}
            for class_id, path in targets
        ]
