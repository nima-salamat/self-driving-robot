"""Low-cost temporal confirmation for traffic-sign detections."""

from __future__ import annotations

import math
import time


class TemporalSignTracker:
    """Track accepted sign boxes with a bounded 2-of-3 frame confirmation."""

    def __init__(
        self, *, min_hits=2, history_frames=3, max_missed_frames=1,
        max_gap_s=0.75, max_tracks=24, min_iou=0.08,
        center_distance_ratio=0.55,
    ):
        if min_hits < 1 or history_frames < min_hits:
            raise ValueError("Temporal hit threshold must fit inside the history window.")
        if max_missed_frames < 0 or max_tracks < 1 or max_gap_s <= 0:
            raise ValueError("Invalid temporal tracker resource limits.")
        self.min_hits = int(min_hits)
        self.history_frames = int(history_frames)
        self.max_missed_frames = int(max_missed_frames)
        self.max_gap_s = float(max_gap_s)
        self.max_tracks = int(max_tracks)
        self.min_iou = float(min_iou)
        self.center_distance_ratio = float(center_distance_ratio)
        self.reset()

    def reset(self):
        self._tracks = {}
        self._frame_index = 0
        self._next_track_id = 1
        self._last_timestamp = None

    @property
    def active_track_count(self):
        return len(self._tracks)

    @staticmethod
    def _box(coordinate):
        try:
            first, second = coordinate
            x1, y1 = float(first[0]), float(first[1])
            x2, y2 = float(second[0]), float(second[1])
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if not all(math.isfinite(value) for value in (x1, y1, x2, y2)):
            return None
        if x2 <= x1 or y2 <= y1:
            return None
        return (x1, y1, x2, y2)

    @staticmethod
    def _geometry(box):
        x1, y1, x2, y2 = box
        width, height = x2 - x1, y2 - y1
        return ((x1 + x2) * 0.5, (y1 + y2) * 0.5), math.hypot(width, height)

    @staticmethod
    def _iou(first, second):
        ax1, ay1, ax2, ay2 = first
        bx1, by1, bx2, by2 = second
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        intersection = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        if intersection <= 0:
            return 0.0
        union = (
            (ax2 - ax1) * (ay2 - ay1)
            + (bx2 - bx1) * (by2 - by1)
            - intersection
        )
        return intersection / union if union > 0 else 0.0

    def _match_score(self, candidate_box, track):
        iou = self._iou(candidate_box, track["box"])
        candidate_center, candidate_diag = self._geometry(candidate_box)
        track_center, track_diag = self._geometry(track["box"])
        distance = math.hypot(
            candidate_center[0] - track_center[0],
            candidate_center[1] - track_center[1],
        )
        scale_similarity = min(candidate_diag, track_diag) / max(candidate_diag, track_diag, 1e-6)
        distance_limit = max(12.0, self.center_distance_ratio * max(candidate_diag, track_diag))
        if iou < self.min_iou and (distance > distance_limit or scale_similarity < 0.30):
            return None
        proximity = 1.0 - min(1.0, distance / distance_limit)
        return iou + (0.20 * proximity) + (0.05 * scale_similarity)

    def update(self, candidates, timestamp=None):
        """Return one temporal status per candidate, without retaining frames."""
        now = time.monotonic() if timestamp is None else float(timestamp)
        if not math.isfinite(now):
            raise ValueError("Temporal tracker timestamp must be finite.")
        if self._last_timestamp is not None and (
            now < self._last_timestamp or now - self._last_timestamp > self.max_gap_s
        ):
            self._tracks.clear()
            self._frame_index = 0
        self._last_timestamp = now
        self._frame_index += 1
        frame_index = self._frame_index

        parsed = []
        for candidate in candidates:
            try:
                class_id = int(candidate.get("sign_type"))
            except (TypeError, ValueError, OverflowError):
                class_id = -1
            parsed.append((class_id, self._box(candidate.get("coordinate"))))

        for track_id, track in list(self._tracks.items()):
            if (
                now - track["last_seen_at"] > self.max_gap_s
                or frame_index - track["last_seen_frame"] > self.max_missed_frames + 1
            ):
                self._tracks.pop(track_id, None)

        # Greedy matching stays cheap because the active track budget is fixed.
        pairs = []
        for candidate_index, (class_id, box) in enumerate(parsed):
            if box is None or class_id <= 0:
                continue
            for track_id, track in self._tracks.items():
                if track["class_id"] == class_id:
                    score = self._match_score(box, track)
                    if score is not None:
                        pairs.append((score, candidate_index, track_id))
        pairs.sort(reverse=True)

        matched_candidates, matched_tracks = {}, set()
        for _score, candidate_index, track_id in pairs:
            if candidate_index not in matched_candidates and track_id not in matched_tracks:
                matched_candidates[candidate_index] = track_id
                matched_tracks.add(track_id)

        for track_id, track in list(self._tracks.items()):
            if track_id not in matched_tracks:
                track["missed_frames"] += 1
                if track["missed_frames"] > self.max_missed_frames:
                    self._tracks.pop(track_id, None)

        results = []
        for candidate_index, (class_id, box) in enumerate(parsed):
            if box is None or class_id <= 0:
                results.append({
                    "track_id": None, "hits": 0, "confirmed": False, "status": "untracked"
                })
                continue
            track_id = matched_candidates.get(candidate_index)
            if track_id is None:
                if len(self._tracks) >= self.max_tracks:
                    evictable = [key for key in self._tracks if key not in matched_tracks]
                    if evictable:
                        oldest = min(evictable, key=lambda key: self._tracks[key]["last_seen_at"])
                        self._tracks.pop(oldest, None)
                if len(self._tracks) >= self.max_tracks:
                    results.append({
                        "track_id": None, "hits": 1, "confirmed": False,
                        "status": "capacity_limited",
                    })
                    continue
                track_id = self._next_track_id
                self._next_track_id += 1
                self._tracks[track_id] = {
                    "class_id": class_id,
                    "box": box,
                    "hit_frames": [frame_index],
                    "last_seen_frame": frame_index,
                    "last_seen_at": now,
                    "missed_frames": 0,
                }
            else:
                track = self._tracks[track_id]
                track["box"] = box
                track["last_seen_frame"] = frame_index
                track["last_seen_at"] = now
                track["missed_frames"] = 0
                track["hit_frames"] = [
                    value for value in track["hit_frames"]
                    if frame_index - value < self.history_frames
                ]
                track["hit_frames"].append(frame_index)
            track = self._tracks[track_id]
            hits = len(track["hit_frames"])
            confirmed = hits >= self.min_hits
            results.append({
                "track_id": track_id,
                "hits": hits,
                "confirmed": confirmed,
                "status": "confirmed" if confirmed else "pending",
            })
        return results
