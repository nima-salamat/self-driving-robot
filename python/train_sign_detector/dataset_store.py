"""Safe storage for manually labelled traffic-sign crops."""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path

import cv2

from .labels import SIGN_LABELS, label_name


_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
_SAMPLE_PREFIX = re.compile(r"^(\d+)_")


class SignDatasetStore:
    """Store image crops in the numeric folder layout consumed by the trainer."""

    def __init__(self, dataset_dir):
        self.dataset_dir = Path(dataset_dir)
        self.dataset_dir.mkdir(parents=True, exist_ok=True)
        self._path_index_lock = threading.RLock()
        self._path_index_cache = {}
        self._path_index_ttl_s = 1.0
        self._search_text_cache = {}
        self._search_text_ttl_s = 10.0
        self._write_lock = threading.RLock()
        self._settings_path = self.dataset_dir / ".collector_settings.json"
        self._start_index = self._read_start_index()
        for class_id in SIGN_LABELS:
            (self.dataset_dir / str(class_id)).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _normalize_start_index(value):
        if isinstance(value, str):
            if not value.isascii() or not value.isdigit():
                raise ValueError("Starting image number must be a non-negative integer.")
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Starting image number must be a non-negative integer.")
        if not 0 <= value <= 9_999_999_999:
            raise ValueError("Starting image number must be between 0 and 9,999,999,999.")
        return value

    def _read_start_index(self):
        try:
            payload = json.loads(self._settings_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return self._normalize_start_index(payload.get("start_index", 1))
        except (OSError, ValueError, TypeError):
            pass
        return 1

    @property
    def start_index(self):
        return self._start_index

    def _persist_start_index_locked(self, index):
        temporary_path = self._settings_path.with_name(
            f".{self._settings_path.name}.{time.time_ns()}.tmp"
        )
        try:
            temporary_path.write_text(
                json.dumps({"start_index": index}, separators=(",", ":")),
                encoding="utf-8",
            )
            temporary_path.replace(self._settings_path)
        except Exception:
            try:
                temporary_path.unlink()
            except OSError:
                pass
            raise

    def set_start_index(self, value):
        """Set the starting number for future captures without renaming samples."""
        index = self._normalize_start_index(value)
        with self._write_lock:
            self._persist_start_index_locked(index)
            self._start_index = index
        return index

    def apply_start_index(self, value):
        """Renumber every existing sample from value, then persist the setting."""
        index = self._normalize_start_index(value)
        with self._write_lock:
            renamed_count = self._renumber_existing_locked(index)
            self._start_index = index
        return index, renamed_count

    def _renumber_existing_locked(self, start_index):
        """Transactionally renumber images and their JSON sidecars across classes."""
        self._invalidate_path_index()
        samples = []
        for class_id in sorted(SIGN_LABELS):
            for path in self._image_paths(class_id):
                match = _SAMPLE_PREFIX.match(path.stem)
                old_index = int(match.group(1)) if match else -1
                samples.append((old_index, class_id, path.name.casefold(), path))

        samples.sort(key=lambda item: (item[0], item[1], item[2]))
        sample_count = len(samples)
        if sample_count and start_index + sample_count - 1 > 9_999_999_999:
            raise ValueError(
                "The selected starting number leaves insufficient numbering space "
                "for all existing images."
            )

        if not samples:
            self._persist_start_index_locked(start_index)
            self._invalidate_path_index()
            return 0

        image_sources = {path.resolve() for _old, _class_id, _name, path in samples}
        metadata_sources = set()
        plan = []
        for offset, (_old_index, class_id, _name, path) in enumerate(samples):
            new_index = start_index + offset
            label_suffix = label_name(class_id).replace(" ", "_")
            target_image = path.parent / (
                f"{new_index:06d}_{label_suffix}{path.suffix.lower()}"
            )
            target_metadata = self._metadata_path(target_image)
            metadata_path = self._metadata_path(path)
            metadata_bytes = None

            if metadata_path.is_file():
                resolved_metadata = metadata_path.resolve()
                if resolved_metadata.parent != path.parent.resolve():
                    raise ValueError(
                        f"Metadata sidecar escapes its class folder: {metadata_path.name}"
                    )
                if resolved_metadata in metadata_sources:
                    raise ValueError(
                        f"Multiple images share one metadata sidecar: {metadata_path.name}"
                    )
                metadata_sources.add(resolved_metadata)
                raw_metadata = metadata_path.read_bytes()
                try:
                    payload = json.loads(raw_metadata)
                except (UnicodeDecodeError, ValueError, TypeError):
                    payload = None
                if isinstance(payload, dict):
                    payload["filename"] = target_image.name
                    metadata_bytes = json.dumps(
                        payload,
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                else:
                    metadata_bytes = raw_metadata

            plan.append({
                "source_image": path.resolve(),
                "source_metadata": metadata_path if metadata_bytes is not None else None,
                "target_image": target_image.resolve(),
                "target_metadata": target_metadata.resolve(),
                "metadata_bytes": metadata_bytes,
                "staged_image": None,
                "staged_metadata": None,
                "installed_image": False,
                "installed_metadata": False,
            })

        # Do not overwrite unrelated files. Existing dataset images and their
        # sidecars are safe because every source is staged before any target is
        # installed, including when a new name equals another sample's old name.
        for item in plan:
            target_image = item["target_image"]
            target_metadata = item["target_metadata"]
            if (
                (target_image.exists() or target_image.is_symlink())
                and target_image not in image_sources
            ):
                raise FileExistsError(
                    f"Renumbering would overwrite an existing file: {target_image.name}"
                )
            if (
                item["metadata_bytes"] is not None
                and (target_metadata.exists() or target_metadata.is_symlink())
                and target_metadata not in metadata_sources
            ):
                raise FileExistsError(
                    f"Renumbering would overwrite an existing metadata file: "
                    f"{target_metadata.name}"
                )

        staging = self.dataset_dir / f".renumber-{time.time_ns()}"
        staging.mkdir()
        settings_temp = self._settings_path.with_name(
            f".{self._settings_path.name}.{time.time_ns()}.tmp"
        )
        try:
            settings_temp.write_text(
                json.dumps({"start_index": start_index}, separators=(",", ":")),
                encoding="utf-8",
            )

            # Phase one: move all original files out of their numbered folders.
            for offset, item in enumerate(plan):
                staged_image = staging / f"{offset:010d}.image"
                item["staged_image"] = staged_image
                item["source_image"].replace(staged_image)

                if item["source_metadata"] is not None:
                    staged_metadata = staging / f"{offset:010d}.metadata"
                    item["staged_metadata"] = staged_metadata
                    item["source_metadata"].replace(staged_metadata)

            # Phase two: install new image names and rewritten sidecars.
            for offset, item in enumerate(plan):
                item["staged_image"].replace(item["target_image"])
                item["installed_image"] = True

                if item["metadata_bytes"] is not None:
                    staged_new_metadata = staging / f"{offset:010d}.metadata.new"
                    staged_new_metadata.write_bytes(item["metadata_bytes"])
                    staged_new_metadata.replace(item["target_metadata"])
                    item["installed_metadata"] = True

            # Persist the setting last. A settings-write failure rolls the file
            # renames back instead of leaving the dataset half-applied.
            settings_temp.replace(self._settings_path)
        except Exception as operation_error:
            rollback_errors = []
            for item in reversed(plan):
                if item["installed_metadata"]:
                    try:
                        item["target_metadata"].unlink(missing_ok=True)
                    except OSError as exc:
                        rollback_errors.append(exc)
                if item["installed_image"] and item["target_image"].exists():
                    try:
                        item["target_image"].replace(item["staged_image"])
                    except OSError as exc:
                        rollback_errors.append(exc)

            for item in reversed(plan):
                if item["staged_metadata"] is not None and item["staged_metadata"].exists():
                    try:
                        item["staged_metadata"].replace(item["source_metadata"])
                    except OSError as exc:
                        rollback_errors.append(exc)
                if item["staged_image"] is not None and item["staged_image"].exists():
                    try:
                        item["staged_image"].replace(item["source_image"])
                    except OSError as exc:
                        rollback_errors.append(exc)

            try:
                settings_temp.unlink()
            except OSError:
                pass
            self._invalidate_path_index()
            if rollback_errors:
                raise OSError(
                    "Renumbering failed and automatic rollback was incomplete. "
                    f"Original files were retained in staging directory: {staging}"
                ) from operation_error
            shutil.rmtree(staging, ignore_errors=True)
            raise

        shutil.rmtree(staging, ignore_errors=True)
        self._invalidate_path_index()
        return sample_count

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

    def _invalidate_path_index(self, class_ids=None):
        with self._path_index_lock:
            if class_ids is None:
                self._path_index_cache.clear()
                self._search_text_cache.clear()
                return
            for class_id in class_ids:
                try:
                    normalized = int(class_id)
                except (TypeError, ValueError, OverflowError):
                    continue
                self._path_index_cache.pop(normalized, None)
                self._search_text_cache.pop(normalized, None)

    def _image_paths(self, class_id):
        class_id, directory = self._class_dir(class_id)
        now = time.monotonic()
        with self._path_index_lock:
            cached = self._path_index_cache.get(class_id)
            if (
                cached is not None
                and now - cached[0] <= self._path_index_ttl_s
            ):
                return list(cached[1])

            root = directory.resolve()
            paths = tuple(sorted(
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
            ))
            self._path_index_cache[class_id] = (time.monotonic(), paths)
            return list(paths)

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
        highest_index = self._start_index - 1
        # One counter across all classes avoids filename collisions when
        # class folders are merged or datasets are transferred between machines.
        for current_class_id in SIGN_LABELS:
            _current_id, current_directory = self._class_dir(current_class_id)
            for candidate in current_directory.iterdir():
                if not candidate.is_file():
                    continue
                match = _SAMPLE_PREFIX.match(candidate.stem)
                if match:
                    highest_index = max(highest_index, int(match.group(1)))
        index = max(self._start_index, highest_index + 1)
        label_suffix = label_name(class_id).replace(" ", "_")
        while True:
            path = directory / f"{index:06d}_{label_suffix}.png"
            if not path.exists() and not self._metadata_path(path).exists():
                return path
            index += 1

    def save(self, image, class_id, metadata):
        with self._write_lock:
            return self._save_locked(image, class_id, metadata)

    def _save_locked(self, image, class_id, metadata):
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

        self._invalidate_path_index((class_id,))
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

    @staticmethod
    def _searchable_sample_text(path, metadata):
        """Build a bounded text view for server-side dataset search."""
        fields = (
            path.name,
            metadata.get("note", ""),
            metadata.get("technique_label", ""),
            metadata.get("lighting_label", ""),
            metadata.get("view_angle_label", ""),
            metadata.get("predicted_label", ""),
            metadata.get("rejection_reason", ""),
        )
        return " ".join(str(value) for value in fields).casefold()

    def _search_text_index(self, class_id):
        """Cache metadata-derived search text so repeated keystrokes avoid disk I/O."""
        class_id, _directory = self._class_dir(class_id)
        now = time.monotonic()
        with self._path_index_lock:
            cached = self._search_text_cache.get(class_id)
            if (
                cached is not None
                and now - cached[0] <= self._search_text_ttl_s
            ):
                return cached[1]

            entries = tuple(
                (path, self._searchable_sample_text(path, self.load_metadata(path)))
                for path in self._image_paths(class_id)
            )
            self._search_text_cache[class_id] = (time.monotonic(), entries)
            return entries

    def _matching_paths(self, class_id=None, query=""):
        class_ids = [int(class_id)] if class_id is not None else sorted(SIGN_LABELS)
        normalized_query = str(query or "").strip().casefold()
        for current_id in class_ids:
            if not normalized_query:
                for path in self._image_paths(current_id):
                    yield current_id, path
                continue
            for path, searchable_text in self._search_text_index(current_id):
                if normalized_query in searchable_text:
                    yield current_id, path

    def sample_page(self, class_id=None, *, offset=0, limit=48, query=""):
        """Return metadata only for one bounded gallery page."""
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 96:
            raise ValueError("limit must be an integer between 1 and 96")
        if class_id is not None:
            class_id, _directory = self._class_dir(class_id)
        if len(str(query or "")) > 120:
            raise ValueError("Search query must be 120 characters or fewer.")

        if not str(query or "").strip():
            class_ids = [class_id] if class_id is not None else sorted(SIGN_LABELS)
            total = 0
            selected_paths = []
            page_end = offset + limit
            for current_id in class_ids:
                paths = self._image_paths(current_id)
                local_start = max(0, offset - total)
                local_end = min(len(paths), page_end - total)
                if local_start < local_end:
                    selected_paths.extend(
                        (current_id, path)
                        for path in paths[local_start:local_end]
                    )
                total += len(paths)
            return [
                self.describe(path, current_id)
                for current_id, path in selected_paths
            ], total

        total = 0
        page = []
        page_end = offset + limit
        for current_id, path in self._matching_paths(class_id, query):
            if offset <= total < page_end:
                page.append(self.describe(path, current_id))
            total += 1
        return page, total

    def sample_refs(self, class_id=None, *, query=""):
        """Return small references for bulk-selection actions, not image metadata."""
        if class_id is not None:
            class_id, _directory = self._class_dir(class_id)
        if len(str(query or "")) > 120:
            raise ValueError("Search query must be 120 characters or fewer.")
        return [
            {
                "class_id": current_id,
                "label": label_name(current_id),
                "filename": path.name,
                "url": f"/api/samples/{current_id}/{path.name}",
            }
            for current_id, path in self._matching_paths(class_id, query)
        ]

    def samples(self, class_id=None):
        """Compatibility helper for callers that explicitly need the full dataset."""
        class_ids = [int(class_id)] if class_id is not None else sorted(SIGN_LABELS)
        result = []
        for current_id in class_ids:
            for path in self._image_paths(current_id):
                result.append(self.describe(path, current_id))
        return result

    def folders(self):
        """Count filenames only; do not load every image's JSON metadata."""
        result = []
        for class_id in sorted(SIGN_LABELS):
            paths = self._image_paths(class_id)
            preview = paths[-1] if paths else None
            result.append({
                "class_id": class_id,
                "label": label_name(class_id),
                "count": len(paths),
                "preview_url": (
                    f"/api/samples/{class_id}/{preview.name}"
                    if preview is not None else None
                ),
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
        self._invalidate_path_index((class_id,))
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
        self._invalidate_path_index(
            {class_id for class_id, _path in targets}
        )
        return [
            {"class_id": class_id, "filename": path.name}
            for class_id, path in targets
        ]

    def delete_all(self):
        """Remove all labelled crops and sidecars while preserving folders/settings."""
        with self._write_lock:
            self._invalidate_path_index()
            targets = [
                (class_id, path)
                for class_id in sorted(SIGN_LABELS)
                for path in self._image_paths(class_id)
                if path.is_file()
            ]
            if not targets:
                self._invalidate_path_index()
                return 0

            staging = self.dataset_dir / f".delete-all-{time.time_ns()}"
            staging.mkdir()
            moved = []
            try:
                for index, (class_id, path) in enumerate(targets):
                    staged_dir = staging / str(class_id)
                    staged_dir.mkdir(parents=True, exist_ok=True)
                    staged_image = staged_dir / f"{index:010d}.image"
                    path.replace(staged_image)
                    moved.append((staged_image, path))

                    metadata_path = self._metadata_path(path)
                    if metadata_path.exists():
                        staged_metadata = staged_dir / f"{index:010d}.metadata"
                        metadata_path.replace(staged_metadata)
                        moved.append((staged_metadata, metadata_path))
            except Exception:
                for staged_path, original_path in reversed(moved):
                    if staged_path.exists():
                        original_path.parent.mkdir(parents=True, exist_ok=True)
                        staged_path.replace(original_path)
                shutil.rmtree(staging, ignore_errors=True)
                self._invalidate_path_index()
                raise

            shutil.rmtree(staging, ignore_errors=True)
            self._invalidate_path_index()
            return len(targets)

    def write_archive(self, archive_path):
        """Write numeric class folders, crops and JSON sidecars to a ZIP archive."""
        archive_path = Path(archive_path)
        with self._write_lock:
            self._invalidate_path_index()
            sample_count = 0
            with zipfile.ZipFile(
                archive_path,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
                allowZip64=True,
            ) as archive:
                for class_id in sorted(SIGN_LABELS):
                    prefix = f"{class_id}/"
                    archive.writestr(prefix, b"")
                    for path in self._image_paths(class_id):
                        if not path.is_file():
                            continue
                        archive.write(path, arcname=prefix + path.name)
                        sample_count += 1
                        metadata_path = self._metadata_path(path)
                        if (
                            metadata_path.is_file()
                            and metadata_path.resolve().parent == path.parent.resolve()
                        ):
                            archive.write(metadata_path, arcname=prefix + metadata_path.name)
            return sample_count

    def move_many(self, samples, target_class_id):
        """Move a validated batch into one class and update its label metadata.

        Image bytes are moved unchanged. Original sidecars are staged with the
        images, then rewritten with the destination label and filename. A
        failed batch restores every source file instead of leaving a partial
        relabel operation.
        """
        if not isinstance(samples, list) or not samples:
            raise ValueError("Select at least one sample to move.")

        target_class_id, target_dir = self._class_dir(target_class_id)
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

            source = self.resolve(class_id, filename)
            key = (class_id, source.name)
            if key in seen:
                raise ValueError(f"Duplicate sample in move list: {source.name}")
            seen.add(key)
            if not source.exists() or not source.is_file():
                raise FileNotFoundError(f"Sample not found: {source.name}")

            source_metadata = self._metadata_path(source)
            metadata_exists = source_metadata.exists()
            metadata = {}
            if metadata_exists:
                try:
                    metadata = json.loads(source_metadata.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError) as exc:
                    raise ValueError(
                        f"Cannot move {source.name}: its metadata sidecar is unreadable."
                    ) from exc
                if not isinstance(metadata, dict):
                    raise ValueError(
                        f"Cannot move {source.name}: its metadata sidecar must contain an object."
                    )

            targets.append({
                "source_class_id": class_id,
                "source": source,
                "source_metadata": source_metadata,
                "metadata_exists": metadata_exists,
                "metadata": metadata,
            })

        unchanged = [
            self.describe(item["source"], target_class_id)
            for item in targets
            if item["source_class_id"] == target_class_id
        ]
        changed = [
            item for item in targets
            if item["source_class_id"] != target_class_id
        ]
        if not changed:
            return {"moved": [], "unchanged": unchanged}

        # Allocate unique target names before moving anything. Keep each
        # source extension and avoid overwriting either an image or sidecar.
        indices = [
            int(match.group(1))
            for path in self._image_paths(target_class_id)
            if (match := _SAMPLE_PREFIX.match(path.stem))
        ]
        next_index = max(indices, default=0) + 1
        reserved = set()
        label_suffix = label_name(target_class_id).replace(" ", "_")
        for item in changed:
            extension = item["source"].suffix.lower()
            while True:
                filename = f"{next_index:06d}_{label_suffix}{extension}"
                next_index += 1
                destination = target_dir / filename
                destination_metadata = self._metadata_path(destination)
                if (
                    filename not in reserved
                    and not destination.exists()
                    and not destination_metadata.exists()
                ):
                    reserved.add(filename)
                    item["destination"] = destination
                    item["destination_metadata"] = destination_metadata
                    break

        import shutil

        staging = self.dataset_dir / f".bulk-move-{time.time_ns()}"
        staging.mkdir()
        staged = []
        try:
            # First stage every original so a late missing/unreadable file
            # cannot leave only part of the selection moved.
            for index, item in enumerate(changed):
                record = {
                    **item,
                    "staged_image": staging / f"{index:06d}.image",
                    "staged_metadata": staging / f"{index:06d}.metadata",
                    "new_metadata": staging / f"{index:06d}.metadata.new",
                    "image_staged": False,
                    "metadata_staged": False,
                    "image_installed": False,
                    "metadata_installed": False,
                }
                staged.append(record)
                item["source"].replace(record["staged_image"])
                record["image_staged"] = True
                if item["metadata_exists"]:
                    item["source_metadata"].replace(record["staged_metadata"])
                    record["metadata_staged"] = True

            for item in staged:
                payload = dict(item["metadata"])
                payload.update({
                    "label_id": target_class_id,
                    "label": label_name(target_class_id),
                    "filename": item["destination"].name,
                })
                serialized = json.dumps(
                    payload,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                item["new_metadata"].write_text(serialized, encoding="utf-8")

            # Install every destination only after all source files and new
            # metadata have been prepared successfully.
            for item in staged:
                item["staged_image"].replace(item["destination"])
                item["image_installed"] = True
                item["new_metadata"].replace(item["destination_metadata"])
                item["metadata_installed"] = True
        except Exception as exc:
            rollback_errors = []
            for item in reversed(staged):
                if item["metadata_installed"] and item["destination_metadata"].exists():
                    try:
                        item["destination_metadata"].unlink()
                    except OSError as rollback_error:
                        rollback_errors.append(str(rollback_error))
                if item["metadata_staged"] and item["staged_metadata"].exists():
                    try:
                        item["staged_metadata"].replace(item["source_metadata"])
                    except OSError as rollback_error:
                        rollback_errors.append(str(rollback_error))

                if item["image_installed"] and item["destination"].exists():
                    try:
                        item["destination"].replace(item["source"])
                    except OSError as rollback_error:
                        rollback_errors.append(str(rollback_error))
                elif item["image_staged"] and item["staged_image"].exists():
                    try:
                        item["staged_image"].replace(item["source"])
                    except OSError as rollback_error:
                        rollback_errors.append(str(rollback_error))
            shutil.rmtree(staging, ignore_errors=True)
            if rollback_errors:
                raise OSError(
                    "Bulk move failed and rollback was incomplete: "
                    + "; ".join(rollback_errors)
                ) from exc
            raise

        shutil.rmtree(staging, ignore_errors=True)
        self._invalidate_path_index(
            {target_class_id, *(item["source_class_id"] for item in staged)}
        )
        moved = []
        for item in staged:
            sample = self.describe(item["destination"], target_class_id)
            moved.append({
                "source_class_id": item["source_class_id"],
                "source_label": label_name(item["source_class_id"]),
                "source_filename": item["source"].name,
                **sample,
            })
        return {"moved": moved, "unchanged": unchanged}
