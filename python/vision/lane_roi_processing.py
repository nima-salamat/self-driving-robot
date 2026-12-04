"""Shared classical lane-ROI preprocessing for the physical City and Race modes.

The OpenCV and NumPy modules are injected by callers to preserve the modules'
existing monkeypatch and instrumentation behavior.
"""


def process_lane_roi(
    roi,
    mask=None,
    *,
    config,
    morph_kernel,
    cv2_module,
    np_module,
    old_method_default,
):
            if bool(getattr(config, "old_method_default", old_method_default)):
                if roi is None:
                    return None, None
                
                gray = cv2_module.cvtColor(roi, cv2_module.COLOR_BGR2GRAY)
                _, gray = cv2_module.threshold(gray, config.LANE_THRESHOLD, 255, cv2_module.THRESH_BINARY)
                edges = cv2_module.Canny(gray, 100, 150)
                
                if mask is not None:
                    edges = cv2_module.bitwise_and(edges, edges, mask=mask)
                    
                legacy_method = bool(getattr(config, "old_method_default", old_method_default))
                lines = cv2_module.HoughLinesP(
                    edges,
                    1,
                    np_module.pi / 180,
                    threshold=int(getattr(config, "HOUGH_THRESHOLD", 20 if legacy_method else 15)),
                    minLineLength=max(1, int(getattr(config, "HOUGH_MIN_LINE_LENGTH", 5))),
                    maxLineGap=max(0, int(getattr(config, "HOUGH_MAX_LINE_GAP", 5 if legacy_method else 20))),
                )
                return edges, lines
            else:
                if roi is None:
                    return None, None
    
                gray = cv2_module.cvtColor(roi, cv2_module.COLOR_BGR2GRAY)
                blur_kernel = max(1, int(getattr(config, "HOUGH_BLUR_KERNEL", 3)))
                if blur_kernel % 2 == 0:
                    blur_kernel += 1
                if blur_kernel > 1:
                    gray = cv2_module.GaussianBlur(gray, (blur_kernel, blur_kernel), 0)
                sobel_x = cv2_module.Sobel(gray, cv2_module.CV_32F, 1, 0, ksize=3)
                sobel_y = cv2_module.Sobel(gray, cv2_module.CV_32F, 0, 1, ksize=3)
    
                magnitude = cv2_module.magnitude(sobel_x, sobel_y)
                magnitude = cv2_module.convertScaleAbs(magnitude)
    
                _, edges = cv2_module.threshold(
                    magnitude,
                    config.LANE_THRESHOLD,
                    255,
                    cv2_module.THRESH_BINARY
                )
                if bool(getattr(config, "HOUGH_MORPH_CLOSE", True)):
                    kernel = morph_kernel
                    edges = cv2_module.morphologyEx(
                        edges,
                        cv2_module.MORPH_CLOSE,
                        kernel,
                        iterations=1
                    )
    
                if mask is not None:
                    edges = cv2_module.bitwise_and(edges, edges, mask=mask)
    
                legacy_method = bool(getattr(config, "old_method_default", old_method_default))
                lines = cv2_module.HoughLinesP(
                    edges,
                    1,
                    np_module.pi / 180,
                    threshold=int(getattr(config, "HOUGH_THRESHOLD", 20 if legacy_method else 15)),
                    minLineLength=max(1, int(getattr(config, "HOUGH_MIN_LINE_LENGTH", 5))),
                    maxLineGap=max(0, int(getattr(config, "HOUGH_MAX_LINE_GAP", 5 if legacy_method else 20))),
                )
                return edges, lines
