"""Cheap camera-frame health checks shared by the City and Race control loops."""

import numpy as np


def is_camera_frame_obscured(frame):
    """Return True for near-black or effectively featureless camera frames.

    A uniformly gray/white image can be a frozen, defocused, or saturated camera
    feed even though its mean brightness is not near zero. Such a frame contains
    too little spatial information for lane navigation and must not be accepted
    as a healthy view. A dark scene with meaningful image structure remains valid.

    Sampling a small grid keeps the check cheap enough for every control cycle.
    Invalid/missing frames remain the responsibility of Camera.capture_frame's
    existing validity path.
    """
    if not isinstance(frame, np.ndarray) or frame.size == 0 or frame.ndim not in (2, 3):
        return False
    height, width = frame.shape[:2]
    if height <= 0 or width <= 0:
        return False
    step_y = max(1, height // 48)
    step_x = max(1, width // 64)
    sample = frame[::step_y, ::step_x]
    if sample.ndim == 3:
        if sample.shape[2] < 3:
            sample = sample[..., 0]
        else:
            sample = np.max(sample[..., :3], axis=2)
    try:
        brightness = np.asarray(sample, dtype=np.float32)
    except (TypeError, ValueError, OverflowError):
        return False
    if brightness.size == 0 or not np.isfinite(brightness).all():
        return False

    mean_brightness = float(np.mean(brightness))
    bright_fraction = float(np.count_nonzero(brightness > 16.0)) / float(brightness.size)
    near_black = mean_brightness <= 4.0 and bright_fraction <= 0.002

    # Reject only effectively flat images. Percentile spread limits the effect
    # of a few hot pixels, while standard deviation avoids treating a broad,
    # low-contrast but structured scene as an obstruction.
    percentile_spread = float(
        np.percentile(brightness, 95) - np.percentile(brightness, 5)
    )
    featureless = float(np.std(brightness)) <= 1.0 and percentile_spread <= 3.0
    return near_black or featureless
