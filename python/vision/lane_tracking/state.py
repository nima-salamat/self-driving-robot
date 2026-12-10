"""State owned by the joint lane boundary tracker."""
from dataclasses import dataclass


@dataclass
class BoundaryState:
    track_id: int | None = None
    x_px: float | None = None
    velocity_px: float = 0.0
    angle_deg: float = 0.0
    line_global: tuple[float, float, float, float] | None = None
    reference_y_px: float | None = None
    missed_frames: int = 0
    age: int = 0
    pending: dict | None = None
    observed: bool = False
    handoff_hall_track_id: int | None = None
