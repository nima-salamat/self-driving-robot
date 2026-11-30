from modes.city.config_city import (
    MAX_SERVO_ANGLE, MIN_SERVO_ANGLE, SERVO_CENTER, SERVO_DIRECTION,
    CAMERA_HEIGHT, CAMERA_PITCH_DEG, LANE_WIDTH, OLD_METHOD, ROI_RESIZABLE,
    CW_OLD_METHOD
)

import modes.city.config_city as conf
import math
import time
import cv2
import numpy as np

from vision.lane_boundary_tracking import LaneBoundaryTracker
from vision.lane_recovery_detection import detect_recovery_lines

class VisionProcessor:
    def __init__(self):
        self.last_steering = float(getattr(conf, "SERVO_CENTER", SERVO_CENTER))
        self.last_error = 0
        self.rroi_unseen_counter = 0
        self.lroi_unseen_counter = 0
        self.max_unseen_counter = 10
        self._bev_cache_key = None
        self._bev_matrix = None
        self._morph_kernel = np.ones((3, 3), np.uint8)
        self._lsd = cv2.createLineSegmentDetector(0)
        self._lane_boundary_tracker = LaneBoundaryTracker()

    @staticmethod
    def _extract_line(line):
        """Normalize OpenCV line-segment outputs to four coordinates.

        OpenCV detectors can return each segment as either ``(4,)`` or
        ``(1, 4)``. Flattening the segment supports both formats while
        rejecting malformed data with a useful error.
        """
        coordinates = np.asarray(line).reshape(-1)
        if coordinates.size != 4:
            raise ValueError(
                "Expected a line segment with 4 coordinates, "
                f"got shape {np.asarray(line).shape}"
            )
        return coordinates

    @staticmethod
    def _angle_target_score(angle, target_angle, sigma):
        diff = abs(angle - target_angle)
        return math.exp(-(diff ** 2) / (2 * sigma ** 2))

    def _expected_lane_angle(self, side):
        if getattr(conf, "USE_BEV", False):
            return 90
        # Simulator settings live on the same City config module but may be
        # changed from the simulator editor at runtime. Read geometry dynamically
        # instead of freezing imported physical-City values at module import.
        camera_pitch = math.radians(float(getattr(conf, "CAMERA_PITCH_DEG", CAMERA_PITCH_DEG)))
        camera_height = max(0.1, float(getattr(conf, "CAMERA_HEIGHT", CAMERA_HEIGHT)))
        lane_width = max(0.1, float(getattr(conf, "LANE_WIDTH", LANE_WIDTH)))
        y_projection = camera_height / max(1e-6, math.tan(max(1e-4, -camera_pitch)))
        alpha = math.degrees(math.atan((lane_width / 2) / y_projection))
        return 90 + alpha if side == "right" else 90 - alpha

    def _best_mid_x(self, lines, roi_w, roi_h, side="", angle_side=None):
        if lines is None:
            return None
        
        roi_w_center = roi_w / 2
        roi_h_bottom = roi_h
        max_length = math.sqrt(math.pow(roi_w,2)+math.pow(roi_h,2))
        
        best_x_mid = None
        best_score = -1
        
        for line in lines:
            x1, y1, x2, y2 = self._extract_line(line)

            slope = (y2 - y1) / (x2 - x1 + 1e-9)
            angle = abs(math.degrees(math.atan(slope)))
            
            length = math.hypot(x2 - x1, y2 - y1)

            x_mid = (x1 + x2) / 2
            y_mid = (y1 + y2) / 2
            
            norm_length = min(length / max_length , 1)
            norm_y = min(y_mid / roi_h_bottom, 1)
            
            if side == "right":
                norm_x_side = max(0.0, min(1.0, 1.0 - (x_mid / roi_w)))
            elif side == "left":
                norm_x_side = max(0.0, min(1.0, x_mid / roi_w))
            else:
                norm_x_side = max(0.0, min(1.0, 1.0 - abs(x_mid - roi_w_center) / roi_w_center))
            
            angle_reference = angle_side or side
            if angle_reference == "left":
                target_angle = self._expected_lane_angle("left")
                angle_score = self._angle_target_score(angle, target_angle, sigma=20)
            elif angle_reference == "right":
                target_angle = self._expected_lane_angle("right")
                angle_score = self._angle_target_score(angle, target_angle, sigma=20)
            else:
                angle_score = self._angle_target_score(angle, 90, sigma=25)

            score = (
                0.25 * norm_length +
                0.45 * norm_x_side +
                0.10 * norm_y +
                0.20 * angle_score
            )
            
            if score > best_score:
                best_x_mid = x_mid
                best_score = score

        return best_x_mid

    @staticmethod
    def _prepare_lane_roi(roi, mask=None, mirrored=False):
        """Prepare one lane crop for processing without changing the source frame."""
        if not mirrored or roi is None:
            return roi, mask
        mirrored_roi = cv2.flip(roi, 1)
        mirrored_mask = cv2.flip(mask, 1) if mask is not None else None
        return mirrored_roi, mirrored_mask

    @staticmethod
    def _restore_lane_roi_lines(lines, roi_width, mirrored=False):
        """Map line coordinates from a mirrored crop back into source-crop space."""
        if lines is None or not mirrored:
            return lines
        restored = np.asarray(lines).copy()
        points = restored.reshape(-1, 4)
        points[:, [0, 2]] = (max(0, int(roi_width)) - 1) - points[:, [0, 2]]
        return restored

    @staticmethod
    def _line_index_for_midpoint(lines, midpoint):
        if lines is None or midpoint is None:
            return None
        best_index, best_distance = None, float("inf")
        for index, line in enumerate(lines):
            x1, _y1, x2, _y2 = VisionProcessor._extract_line(line)
            distance = abs(float((x1 + x2) * 0.5) - float(midpoint))
            if distance < best_distance:
                best_index, best_distance = index, distance
        return best_index

    def detect(self, frame, debug_frame=None):
        if frame is None:
            return {
                "steering_angle": self.last_steering,
                "error": self.last_error,
                "lane_type": "none",
                "perception_valid": False,
                "crosswalk": False,
                "debug": None,
                "kp": 0
            }

        height, width = frame.shape[:2]
        servo_center = float(getattr(conf, "SERVO_CENTER", SERVO_CENTER))

        if hasattr(conf, 'USE_BEV') and conf.USE_BEV:
            cache_key = (
                width, height,
                conf.BEV_SRC_TL_X, conf.BEV_SRC_TL_Y,
                conf.BEV_SRC_TR_X, conf.BEV_SRC_TR_Y,
                conf.BEV_SRC_BR_X, conf.BEV_SRC_BR_Y,
                conf.BEV_SRC_BL_X, conf.BEV_SRC_BL_Y,
            )
            if cache_key != self._bev_cache_key:
                src_pts = np.float32([
                    [width * conf.BEV_SRC_TL_X, height * conf.BEV_SRC_TL_Y],
                    [width * conf.BEV_SRC_TR_X, height * conf.BEV_SRC_TR_Y],
                    [width * conf.BEV_SRC_BR_X, height * conf.BEV_SRC_BR_Y],
                    [width * conf.BEV_SRC_BL_X, height * conf.BEV_SRC_BL_Y]
                ])
                dst_pts = np.float32([
                    [0, 0],
                    [width, 0],
                    [width, height],
                    [0, height]
                ])
                self._bev_matrix = cv2.getPerspectiveTransform(src_pts, dst_pts)
                self._bev_cache_key = cache_key
            frame = cv2.warpPerspective(frame, self._bev_matrix, (width, height), flags=cv2.INTER_LINEAR)
            
        debug_frame = frame.copy() if (conf.DEBUG or getattr(conf, "STREAM", False) or bool(getattr(conf, "HALL_LINE_TRACKING_ENABLED", False))) else None

        rl_top, rl_bottom = int(conf.RL_TOP_ROI * height), int(conf.RL_BOTTOM_ROI * height)
        rl_left, rl_right = int(conf.RL_LEFT_ROI * width), int(conf.RL_RIGHT_ROI * width)
        ll_top, ll_bottom = int(conf.LL_TOP_ROI * height), int(conf.LL_BOTTOM_ROI * height)
        ll_left, ll_right = int(conf.LL_LEFT_ROI * width), int(conf.LL_RIGHT_ROI * width)
        
        hall_requested = bool(getattr(conf, "HALL_LINE_TRACKING_ENABLED", False))
        sobel_hough_active = not bool(getattr(conf, "OLD_METHOD", OLD_METHOD))
        simulator_backend = str(getattr(conf, "SIMULATOR_BACKEND", "")).lower()
        simulator_joint_tracking = (
            hall_requested
            and sobel_hough_active
            and simulator_backend in ("carla", "avis")
        )

        # The user-configured rectangle is the detector's primary ROI. The
        # legacy ROI_RESIZABLE edge-growth behavior is kept for the old pipeline
        # only; simulator Hall tracking has its own prediction-centred recovery
        # window and must not silently rewrite the configured coordinates.
        legacy_roi_resizing = (
            bool(getattr(conf, "ROI_RESIZABLE", ROI_RESIZABLE))
            and not simulator_joint_tracking
        )
        if legacy_roi_resizing:
            rl_right_ = rl_right + int(
                (1 - conf.RL_RIGHT_ROI) * width
                / self.max_unseen_counter * self.rroi_unseen_counter
            )
            ll_left_ = ll_left + int(
                (0 - conf.LL_LEFT_ROI) * width
                / self.max_unseen_counter * self.lroi_unseen_counter
            )
        else:
            rl_right_ = rl_right
            ll_left_ = ll_left

        cw_top, cw_bottom = int(conf.CW_TOP_ROI * height), int(conf.CW_BOTTOM_ROI * height)
        cw_left, cw_right = int(conf.CW_LEFT_ROI * width), int(conf.CW_RIGHT_ROI * width)

        rl_frame = frame[rl_top:rl_bottom, rl_left:rl_right_].copy()
        ll_frame = frame[ll_top:ll_bottom, ll_left_:ll_right].copy()
        # Crosswalk detection only reads this crop; keep it as a view and
        # allocate a smaller working image only when downsampling is enabled.
        cw_frame = frame[cw_top:cw_bottom, cw_left:cw_right]

        rl_frame = rl_frame if (rl_frame is not None and rl_frame.size != 0) else None
        ll_frame = ll_frame if (ll_frame is not None and ll_frame.size != 0) else None
        cw_frame = cw_frame if (cw_frame is not None and cw_frame.size != 0) else None

        mask_rl = None
        mask_ll = None
        if hasattr(conf, 'LANE_ROI_MODE') and conf.LANE_ROI_MODE == "trapezoid":
            if rl_frame is not None:
                rl_h, rl_w = rl_frame.shape[:2]
                rl_base_w = int((conf.RL_RIGHT_ROI - conf.RL_LEFT_ROI) * width)
                pts_rl = np.array([
                    [0, 0],                                       
                    [int(rl_base_w * conf.RL_TOP_WIDTH_FACTOR), 0],     
                    [rl_w, rl_h],                               
                    [0, rl_h]                                   
                ], np.int32)
                mask_rl = np.zeros((rl_h, rl_w), dtype=np.uint8)
                cv2.fillPoly(mask_rl, [pts_rl], 255)

            if ll_frame is not None:
                ll_h, ll_w = ll_frame.shape[:2]
                ll_base_w = int((conf.LL_RIGHT_ROI - conf.LL_LEFT_ROI) * width)
                pts_ll = np.array([
                    [ll_w - int(ll_base_w * conf.LL_TOP_WIDTH_FACTOR), 0], 
                    [ll_w, 0],                                            
                    [ll_w, ll_h],                                       
                    [0, ll_h]                                         
                ], np.int32)
                mask_ll = np.zeros((ll_h, ll_w), dtype=np.uint8)
                cv2.fillPoly(mask_ll, [pts_ll], 255)

        def process_roi(roi, mask=None):
            if bool(getattr(conf, "OLD_METHOD", OLD_METHOD)):
                if roi is None:
                    return None, None
                
                gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
                _, gray = cv2.threshold(gray, conf.LANE_THRESHOLD, 255, cv2.THRESH_BINARY)
                edges = cv2.Canny(gray, 100, 150)
                
                if mask is not None:
                    edges = cv2.bitwise_and(edges, edges, mask=mask)
                    
                legacy_method = bool(getattr(conf, "OLD_METHOD", OLD_METHOD))
                lines = cv2.HoughLinesP(
                    edges,
                    1,
                    np.pi / 180,
                    threshold=int(getattr(conf, "HOUGH_THRESHOLD", 20 if legacy_method else 15)),
                    minLineLength=max(1, int(getattr(conf, "HOUGH_MIN_LINE_LENGTH", 5))),
                    maxLineGap=max(0, int(getattr(conf, "HOUGH_MAX_LINE_GAP", 5 if legacy_method else 20))),
                )
                return edges, lines
            else:
                if roi is None:
                    return None, None

                gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
                blur_kernel = max(1, int(getattr(conf, "HOUGH_BLUR_KERNEL", 3)))
                if blur_kernel % 2 == 0:
                    blur_kernel += 1
                if blur_kernel > 1:
                    gray = cv2.GaussianBlur(gray, (blur_kernel, blur_kernel), 0)
                sobel_x = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
                sobel_y = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)

                magnitude = cv2.magnitude(sobel_x, sobel_y)
                magnitude = cv2.convertScaleAbs(magnitude)

                _, edges = cv2.threshold(
                    magnitude,
                    conf.LANE_THRESHOLD,
                    255,
                    cv2.THRESH_BINARY
                )
                if bool(getattr(conf, "HOUGH_MORPH_CLOSE", True)):
                    kernel = self._morph_kernel
                    edges = cv2.morphologyEx(
                        edges,
                        cv2.MORPH_CLOSE,
                        kernel,
                        iterations=1
                    )

                if mask is not None:
                    edges = cv2.bitwise_and(edges, edges, mask=mask)

                legacy_method = bool(getattr(conf, "OLD_METHOD", OLD_METHOD))
                lines = cv2.HoughLinesP(
                    edges,
                    1,
                    np.pi / 180,
                    threshold=int(getattr(conf, "HOUGH_THRESHOLD", 20 if legacy_method else 15)),
                    minLineLength=max(1, int(getattr(conf, "HOUGH_MIN_LINE_LENGTH", 5))),
                    maxLineGap=max(0, int(getattr(conf, "HOUGH_MAX_LINE_GAP", 5 if legacy_method else 20))),
                )
                return edges, lines

        rl_current_w = rl_right_ - rl_left
        ll_current_w = ll_right - ll_left_
        rl_mirrored = bool(getattr(conf, "RL_MIRRORED", False))
        ll_mirrored = bool(getattr(conf, "LL_MIRRORED", False))
        rl_input, rl_input_mask = self._prepare_lane_roi(rl_frame, mask_rl, rl_mirrored)
        ll_input, ll_input_mask = self._prepare_lane_roi(ll_frame, mask_ll, ll_mirrored)

        rl_edge, rl_lines = process_roi(rl_input, mask=rl_input_mask)
        ll_edge, ll_lines = process_roi(ll_input, mask=ll_input_mask)

        crosswalk = False
        cw_lines = []

        if cw_frame is not None:
            crosswalk_started = time.monotonic()
            try:
                # City previously ran LSD/Canny over the full-resolution CW
                # crop on every control cycle. Downsample only this auxiliary
                # detector; lane ROIs and the camera/control cadence are unchanged.
                try:
                    cw_scale = float(getattr(conf, "CROSSWALK_PROCESS_SCALE", 0.5))
                except (TypeError, ValueError):
                    cw_scale = 0.5
                if not math.isfinite(cw_scale):
                    cw_scale = 0.5
                cw_scale = min(1.0, max(0.25, cw_scale))

                cw_processing_frame = cw_frame
                cw_scale_x = 1.0
                cw_scale_y = 1.0
                cw_detector_scale = cw_scale
                if cw_scale < 0.999:
                    scaled_width = max(1, int(round(cw_frame.shape[1] * cw_scale)))
                    scaled_height = max(1, int(round(cw_frame.shape[0] * cw_scale)))
                    cw_processing_frame = cv2.resize(
                        cw_frame,
                        (scaled_width, scaled_height),
                        interpolation=cv2.INTER_AREA,
                    )
                    # Account for integer resize rounding independently on
                    # each axis so published line coordinates remain exact.
                    cw_scale_x = scaled_width / float(cw_frame.shape[1])
                    cw_scale_y = scaled_height / float(cw_frame.shape[0])
                    cw_detector_scale = math.sqrt(cw_scale_x * cw_scale_y)

                # Apply the trapezoid to a one-channel image, rather than
                # allocating and masking a three-channel BGR crop.
                mask_cw = None
                if bool(getattr(conf, "CW_TRAPEZOID_MODE", False)):
                    cw_h, cw_w = cw_processing_frame.shape[:2]
                    pts_cw = np.array([
                        [int(cw_w * (1 - conf.CW_TOP_WIDTH_FACTOR) / 2), 0],
                        [int(cw_w * (1 + conf.CW_TOP_WIDTH_FACTOR) / 2), 0],
                        [cw_w, cw_h],
                        [0, cw_h],
                    ], np.int32)
                    mask_cw = np.zeros((cw_h, cw_w), dtype=np.uint8)
                    cv2.fillPoly(mask_cw, [pts_cw], 255)

                gray = cv2.cvtColor(cw_processing_frame, cv2.COLOR_BGR2GRAY)
                if mask_cw is not None:
                    gray = cv2.bitwise_and(gray, gray, mask=mask_cw)
                _, binary = cv2.threshold(
                    gray, conf.CROSSWALK_THRESHOLD, 255, cv2.THRESH_BINARY
                )
                edges = cv2.Canny(binary, 100, 150)

                if bool(getattr(conf, "CW_OLD_METHOD", CW_OLD_METHOD)):
                    lines = self._lsd.detect(edges)[0]
                else:
                    # Scale pixel-based Hough settings with the working image
                    # so their effective source-frame geometry stays similar.
                    lines = cv2.HoughLinesP(
                        edges,
                        1,
                        np.pi / 180,
                        threshold=max(1, int(round(20 * cw_detector_scale))),
                        minLineLength=max(1, int(round(5 * cw_detector_scale))),
                        maxLineGap=max(0, int(round(5 * cw_detector_scale))),
                    )

                # All subsequent filters, safety thresholds and overlays use
                # the original crop coordinate system, independent of scale.
                if lines is not None and cw_scale < 0.999:
                    lines = np.asarray(lines, dtype=np.float32).copy()
                    points = lines.reshape(-1, 4)
                    points[:, [0, 2]] /= cw_scale_x
                    points[:, [1, 3]] /= cw_scale_y

                vertical = 0
                horizontal = 0
                cw_roi_diagonal = math.hypot(
                    cw_right - cw_left, cw_bottom - cw_top
                )
                crosswalk_pixel_dist = 0.7 * (cw_bottom - cw_top)
                line_min_length = max(cw_roi_diagonal / 10, 10)
                lowest_horizontal_line = None

                if lines is not None:
                    for line in lines:
                        x0, y0, x1, y1 = self._extract_line(line)
                        slope = (y1 - y0) / (x1 - x0 + 1e-6)
                        angle = abs(np.arctan(slope) * 180 / np.pi)
                        length = math.hypot(x1 - x0, y1 - y0)

                        if length >= line_min_length:
                            if angle <= 30:
                                horizontal += 1
                                cw_lines.append(line)
                                if lowest_horizontal_line is not None:
                                    _, ly0, _, ly1 = self._extract_line(lowest_horizontal_line)
                                    if max(y0, y1) > max(ly0, ly1):
                                        lowest_horizontal_line = line
                                else:
                                    lowest_horizontal_line = line
                            elif angle >= 60:
                                vertical += 1
                                cw_lines.append(line)

                if (
                    vertical >= conf.CROSSWALK_VERTICAL_MIN_LINES
                    and horizontal >= conf.CROSSWALK_HORIZONTAL_MIN_LINES
                    and lowest_horizontal_line is not None
                ):
                    _, ly0, _, ly1 = self._extract_line(lowest_horizontal_line)
                    if max(ly0, ly1) > crosswalk_pixel_dist:
                        crosswalk = True
            finally:
                metrics = getattr(conf, "runtime_metrics", None)
                if metrics is not None:
                    metrics.record_stage(
                        "crosswalk",
                        (time.monotonic() - crosswalk_started) * 1000.0,
                    )

        rl_x_mid = self._best_mid_x(
            rl_lines, rl_current_w, height * abs(conf.RL_BOTTOM_ROI - conf.RL_TOP_ROI),
            "left" if rl_mirrored else "right",
            angle_side="right",
        )
        ll_x_mid = self._best_mid_x(
            ll_lines, ll_current_w, height * abs(conf.LL_BOTTOM_ROI - conf.LL_TOP_ROI),
            "right" if ll_mirrored else "left",
            angle_side="left",
        )
        if rl_mirrored:
            if rl_x_mid is not None:
                rl_x_mid = (rl_current_w - 1) - rl_x_mid
            if rl_edge is not None:
                rl_edge = cv2.flip(rl_edge, 1)
            rl_lines = self._restore_lane_roi_lines(rl_lines, rl_current_w, True)
        if ll_mirrored:
            if ll_x_mid is not None:
                ll_x_mid = (ll_current_w - 1) - ll_x_mid
            if ll_edge is not None:
                ll_edge = cv2.flip(ll_edge, 1)
            ll_lines = self._restore_lane_roi_lines(ll_lines, ll_current_w, True)

        geometry_mode = (
            "bev" if bool(getattr(conf, "USE_BEV", False))
            else "perspective"
        )
        line_tracking = {"enabled": False, "state": "DISABLED"}
        lane_tracking_result = None
        tracking_left_roi = (ll_left_, ll_top, ll_right, ll_bottom)
        tracking_right_roi = (rl_left, rl_top, rl_right_, rl_bottom)
        tracking_left_lines, tracking_right_lines = ll_lines, rl_lines
        perception_valid = False
        configured_roi_bounds = None
        if hall_requested and sobel_hough_active:
            max_missed = max(1, int(getattr(conf, "HALL_LINE_TRACKING_MAX_MISSED", 4)))
            self._lane_boundary_tracker.max_missed_frames = max_missed
            if simulator_joint_tracking:
                # Simulator lane edges are already gated by the shared lane
                # width, side-of-road ROI, and tangent checks. One geometrically
                # valid Hough segment is enough; requiring repeated hits makes
                # a perfectly visible boundary flicker between LOST/REACQUIRING.
                # One Hough segment per ROI is enough; require the same
                # geometry on two consecutive frames to reject single-frame
                # texture and shadow detections without demanding three hits.
                self._lane_boundary_tracker.reacquire_frames = 2
            else:
                self._lane_boundary_tracker.reacquire_frames = max(
                    1, int(getattr(conf, "HALL_LINE_TRACKING_REACQUIRE_FRAMES", 1))
                )
            if simulator_joint_tracking:
                base_left_roi = (ll_left, ll_top, ll_right, ll_bottom)
                base_right_roi = (rl_left, rl_top, rl_right, rl_bottom)
                configured_roi_bounds = {
                    "LL": base_left_roi,
                    "RL": base_right_roi,
                }
            else:
                base_left_roi = (ll_left_, ll_top, ll_right, ll_bottom)
                base_right_roi = (rl_left, rl_top, rl_right_, rl_bottom)
            self._lane_boundary_tracker.set_geometry_mode(geometry_mode)
            if simulator_backend in ("carla", "avis"):
                recovery = self._lane_boundary_tracker.recovery_rois(
                    base_left_roi, base_right_roi, frame.shape,
                    geometry_mode=geometry_mode,
                )
            else:
                recovery = {
                    "left": {"roi": base_left_roi, "expanded": False},
                    "right": {"roi": base_right_roi, "expanded": False},
                }
            tracking_left_roi = recovery["left"]["roi"]
            tracking_right_roi = recovery["right"]["roi"]
            tracking_left_lines = ll_lines
            tracking_right_lines = rl_lines
            if simulator_joint_tracking:
                # Use one deterministic detector path on every frame. Switching
                # between normal ROI preprocessing and an unmasked recovery
                # crop made the same physical line alternate DETECTED/INFERRED.
                _left_edges, tracking_left_lines = detect_recovery_lines(
                    frame, tracking_left_roi, conf, self._morph_kernel,
                    side="left", mirrored=ll_mirrored,
                )
                _right_edges, tracking_right_lines = detect_recovery_lines(
                    frame, tracking_right_roi, conf, self._morph_kernel,
                    side="right", mirrored=rl_mirrored,
                )
            else:
                if recovery["left"]["expanded"] or recovery["left"].get("recheck", False):
                    _left_edges, tracking_left_lines = detect_recovery_lines(
                        frame, tracking_left_roi, conf, self._morph_kernel
                    )
                if recovery["right"]["expanded"] or recovery["right"].get("recheck", False):
                    _right_edges, tracking_right_lines = detect_recovery_lines(
                        frame, tracking_right_roi, conf, self._morph_kernel
                    )
            lane_tracking_result = self._lane_boundary_tracker.update(
                left_lines=tracking_left_lines,
                right_lines=tracking_right_lines,
                frame_shape=frame.shape,
                left_roi=tracking_left_roi,
                right_roi=tracking_right_roi,
                reference_center_x=(conf.RL_LEFT_ROI + conf.LL_RIGHT_ROI) * width / 2.0,
                geometry_mode=geometry_mode,
                left_preferred_index=(
                    None if simulator_joint_tracking or recovery["left"]["expanded"]
                    else self._line_index_for_midpoint(ll_lines, ll_x_mid)
                ),
                right_preferred_index=(
                    None if simulator_joint_tracking or recovery["right"]["expanded"]
                    else self._line_index_for_midpoint(rl_lines, rl_x_mid)
                ),
                left_prediction_valid=bool(recovery["left"].get("prediction_valid", True)),
                right_prediction_valid=bool(recovery["right"].get("prediction_valid", True)),
                enable_full_pair_reacquisition=bool(simulator_joint_tracking),
                max_inferred_frames=(
                    max(
                        self._lane_boundary_tracker.reacquire_frames * 2,
                        max_missed * 3,
                    )
                    if simulator_joint_tracking else None
                ),
                coast_frames=2 if simulator_joint_tracking else 0,
            )
            # Keep the configured-vs-search ROI geometry and signed edge
            # distances attached to the live diagnostics for each side.
            for side_name in ("left", "right"):
                lane_tracking_result[side_name]["recovery"] = recovery[side_name]
            line_tracking = lane_tracking_result
            perception_valid = bool(lane_tracking_result["perception_valid"])
            lane_type = str(lane_tracking_result["lane_type"])
            rl_x_mid = (
                lane_tracking_result["right"]["x_px"] - tracking_right_roi[0]
                if lane_tracking_result["right"]["observed"] else None
            )
            ll_x_mid = (
                lane_tracking_result["left"]["x_px"] - tracking_left_roi[0]
                if lane_tracking_result["left"]["observed"] else None
            )
            self.rroi_unseen_counter += -1 if lane_tracking_result["right"]["observed"] else 2
            self.lroi_unseen_counter += -1 if lane_tracking_result["left"]["observed"] else 2
        else:
            self._lane_boundary_tracker.reset()
            if hall_requested:
                line_tracking = {
                    "enabled": False,
                    "state": "UNSUPPORTED_LEGACY",
                    "reason": "Joint lane tracking is available only with the Sobel + Hough detector (OLD_METHOD=False).",
                }
            rl_x_mid_full = rl_x_mid
            ll_x_mid_full = ll_x_mid
            if (rl_x_mid_full is not None) and (ll_x_mid_full is not None):
                lane_type = "both"
                self.rroi_unseen_counter -= 1
                self.lroi_unseen_counter -= 1
            elif (rl_x_mid_full is None) and (ll_x_mid_full is not None):
                lane_type = "only_left"
                self.rroi_unseen_counter += 2
            elif (rl_x_mid_full is not None) and (ll_x_mid_full is None):
                lane_type = "only_right"
                self.lroi_unseen_counter += 2
            else:
                lane_type = "none"
                self.rroi_unseen_counter += 2
                self.lroi_unseen_counter += 2

        self.rroi_unseen_counter = max(0, min(self.max_unseen_counter, self.rroi_unseen_counter))
        self.lroi_unseen_counter = max(0, min(self.max_unseen_counter, self.lroi_unseen_counter))

        frame_center = (conf.RL_LEFT_ROI + conf.LL_RIGHT_ROI) * width / 2.0

        if lane_tracking_result is not None:
            lane_center_px = lane_tracking_result.get("steering_center_px")
            if lane_center_px is None:
                lane_center_px = lane_tracking_result["lane_center_px"]
            lane_center = (
                frame_center - float(lane_center_px)
                if perception_valid and lane_center_px is not None
                else 0.0
            )
        else:
            rl_x_mid_full = rl_x_mid
            ll_x_mid_full = ll_x_mid
            rl_roi_center = abs(rl_left - rl_right_) / 2.0
            ll_roi_center = abs(ll_left_ - ll_right) / 2.0
            if rl_x_mid_full is None and ll_x_mid_full is not None:
                rl_x_mid_full = ll_x_mid_full
            if ll_x_mid_full is None and rl_x_mid_full is not None:
                ll_x_mid_full = rl_x_mid_full
            if lane_type in ("both", "only_right", "only_left"):
                lane_center = (rl_roi_center - rl_x_mid_full + ll_roi_center - ll_x_mid_full) / 2.0
            else:
                lane_center = frame_center
            perception_valid = lane_type != "none"
            
        min_error = frame_center - (ll_right + rl_right) / 2
        max_error = frame_center - (ll_left + rl_left) / 2 
        
        error = -lane_center
        
        if error < 0:
            kp = (180 - servo_center) / abs(min_error) 
        elif error > 0:
            kp = servo_center / abs(max_error)
        else:
            kp = 0

        servo_direction = str(getattr(conf, "SERVO_DIRECTION", SERVO_DIRECTION)).lower()
        if servo_direction == "ltr":
            steering_angle = servo_center - kp * error
        elif servo_direction == "rtl":
            steering_angle = servo_center + kp * error
        else:
            steering_angle = servo_center - kp * error

        servo_min = float(getattr(conf, "MIN_SERVO_ANGLE", MIN_SERVO_ANGLE))
        servo_max = float(getattr(conf, "MAX_SERVO_ANGLE", MAX_SERVO_ANGLE))
        steering_angle = int(max(servo_min, min(servo_max, steering_angle)))
        
        if lane_type == "none":
            # A valid frame with temporarily missing lane markings is not a
            # new steering command. Preserve the last useful visual estimate.
            steering_angle = self.last_steering
        else:
            steering_angle = self.last_steering * 0.3 + 0.7 * steering_angle
            self.last_steering = steering_angle

        self.last_error = error
        
        # Package geometry only; the optional visualization layer draws it later.
        debug = None
        if (conf.DEBUG or getattr(conf, "STREAM", False) or bool(getattr(conf, "HALL_LINE_TRACKING_ENABLED", False))) and debug_frame is not None:
            frame_center = (conf.RL_LEFT_ROI + conf.LL_RIGHT_ROI) * width / 2.0
            draw_data = {
                "kind": "classical",
                "frame_width": int(width),
                "frame_height": int(height),
                "roi_bounds": {
                    "RL": tracking_right_roi,
                    "LL": tracking_left_roi,
                    "CW": (cw_left, cw_top, cw_right, cw_bottom),
                },
                "configured_roi_bounds": configured_roi_bounds,
                "geometry_mode": geometry_mode,
                "legacy_roi_resizable_applied": bool(legacy_roi_resizing),
                "search_roi_bounds": {
                    "RL": tracking_right_roi,
                    "LL": tracking_left_roi,
                    "CW": (cw_left, cw_top, cw_right, cw_bottom),
                },
                "line_offsets": {
                    "RL": tracking_right_roi[:2],
                    "LL": tracking_left_roi[:2],
                    "CW": (cw_left, cw_top),
                },
                "lines": {"RL": tracking_right_lines, "LL": tracking_left_lines, "CW": cw_lines},
                "midpoints": {"RL": rl_x_mid, "LL": ll_x_mid},
                "frame_center_x": float(frame_center),
                "lane_center_offset_px": float(lane_center),
                "lane_tracking": lane_tracking_result,
            }
            debug = {
                "combined": debug_frame,
                "draw_data": draw_data,
                "rl_edges": rl_edge,
                "ll_edges": ll_edge,
                "rl_lines": tracking_right_lines,
                "ll_lines": tracking_left_lines,
                "rl_offset": tracking_right_roi[:2],
                "ll_offset": tracking_left_roi[:2],
            }

        return {
            "steering_angle": steering_angle,
            "error": error,
            "lane_type": lane_type,
            "perception_valid": bool(perception_valid),
            "crosswalk": crosswalk,
            "debug": debug,
            "kp": kp
            ,"perception_quality": (float(lane_tracking_result["perception_quality"]) if lane_tracking_result is not None else min(1.0, 0.65 + (0.2 if lane_type == "both" else 0.0)))
            ,"observed_lane_boundaries": (int(lane_tracking_result["left"]["observed"]) + int(lane_tracking_result["right"]["observed"]) if lane_tracking_result is not None else (2 if lane_type == "both" else 1 if lane_type in ("only_left", "only_right") else 0))
            ,"line_tracking": line_tracking
        }
