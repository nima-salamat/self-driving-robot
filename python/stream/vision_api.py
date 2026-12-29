"""Safe Stream endpoints for vision tuning, stage previews and diagnostic export."""
import base64
import importlib
import io
import json
import logging
import math
import re
import sys as _sys
import time
import zipfile
from types import SimpleNamespace

import cv2
import numpy as np
from flask import jsonify, request, send_file
from . import _config_transaction

_stream_module = _sys.modules[__package__]
logger = logging.getLogger(__name__)

COMMON_DEFAULTS = {
    "OLD_METHOD": False,
    "LANE_THRESHOLD": 180, "HOUGH_THRESHOLD": 15, "HOUGH_MIN_LINE_LENGTH": 5,
    "HOUGH_MAX_LINE_GAP": 20, "HOUGH_BLUR_KERNEL": 3, "HOUGH_MORPH_CLOSE": True,
    "SIGN_AREA_FILTER_ENABLED": True, "SIGN_AREA_FILTER_TARGETS": ["STOP"], "SIGN_AREA_MIN_PX2": 900,
    "SVM_TEMPORAL_TRACKING_ENABLED": False,
    "HALL_LINE_TRACKING_ENABLED": False, "HALL_LINE_TRACKING_MAX_MISSED": 4,
    "HALL_LINE_TRACKING_REACQUIRE_FRAMES": 1,
}
BLSF_DEFAULTS = {
    "BLSF_RANDOM_SEED": (42, 0, 1000000, int),
    "BLSF_MIN_SEGMENT_LENGTH": (17.0, 1.0, 500.0, float),
    "BLSF_ANGLE_LIMIT_DEG": (35.0, 1.0, 89.0, float),
    "BLSF_STRAIGHT_BAND_DEG": (5.0, 0.0, 30.0, float),
    "BLSF_MIN_ANGLE_VOTE": (20.0, 0.0, 100000.0, float),
    "BLSF_MEDIAN_KERNEL": (9, 3, 31, int),
    "BLSF_LOCAL_THRESHOLD": (15, 0, 255, int),
    "BLSF_NUM_WINDOWS": (9, 3, 40, int),
    "BLSF_WINDOW_WIDTH_FACTOR": (0.40, 0.05, 1.0, float),
    "BLSF_RANSAC_ITERATIONS": (80, 1, 1000, int),
    "BLSF_RANSAC_INLIER_THRESHOLD": (6.0, 0.1, 100.0, float),
    "BLSF_MIN_FIT_POINTS": (12, 3, 10000, int),
    "BLSF_DEFAULT_LANE_WIDTH": (0.40, 0.05, 1.0, float),
    "BLSF_FALLBACK_HALF_LANE_WIDTH": (0.20, 0.05, 0.5, float),
    "BLSF_STEERING_KP": (0.45, 0.0, 5.0, float),
    "BLSF_STEERING_SMOOTHING": (0.70, 0.0, 1.0, float),
    "BLSF_NO_LANE_STEERING": (150, 0, 180, int),
}
INTEGER_RANGES = {
    "LANE_THRESHOLD": (0, 255), "HOUGH_THRESHOLD": (1, 255),
    "HOUGH_MIN_LINE_LENGTH": (1, 500), "HOUGH_MAX_LINE_GAP": (0, 100),
    "HOUGH_BLUR_KERNEL": (1, 15),
    "HALL_LINE_TRACKING_MAX_MISSED": (1, 12),
    "HALL_LINE_TRACKING_REACQUIRE_FRAMES": (1, 10),
}
RESTART_ONLY = {
    "CITY_LANE_DETECTOR",
    "USE_ML_LANE_DETECTOR",
    "SVM_TEMPORAL_TRACKING_ENABLED",
}


class StreamVisionMixin:
    def _vision_mode_module(self):
        name = "modes.city.config_city" if self._mode_slug() == "city" else "modes.race.config_race"
        try:
            return importlib.import_module(name)
        except Exception:
            return self.config

    def _vision_setting_names(self):
        names = list(COMMON_DEFAULTS)
        return names + (["CITY_LANE_DETECTOR", "SIGN_DETECTOR_METHOD"] + list(BLSF_DEFAULTS) if self._mode_slug() == "city" else ["USE_ML_LANE_DETECTOR"])

    def _vision_tuning_snapshot(self):
        module, result = self._vision_mode_module(), {}
        for name, default in COMMON_DEFAULTS.items():
            value = getattr(module, name, getattr(self.config, name, default))
            if name in {
                "OLD_METHOD",
                "HOUGH_MORPH_CLOSE",
                "SIGN_AREA_FILTER_ENABLED",
                "SVM_TEMPORAL_TRACKING_ENABLED",
                "HALL_LINE_TRACKING_ENABLED",
            }:
                result[name] = bool(value)
            elif name == "HALL_LINE_TRACKING_MAX_MISSED":
                try:
                    result[name] = int(value)
                except (TypeError, ValueError, OverflowError):
                    result[name] = 4
            elif name == "HALL_LINE_TRACKING_REACQUIRE_FRAMES":
                try:
                    result[name] = int(value)
                except (TypeError, ValueError, OverflowError):
                    result[name] = 1
            elif name == "SIGN_AREA_FILTER_TARGETS":
                result[name] = list(value) if isinstance(value, (list, tuple)) else list(default)
            else:
                try:
                    number = float(value)
                    result[name] = int(number) if number.is_integer() else number
                except (TypeError, ValueError):
                    result[name] = default
        if self._mode_slug() == "city":
            name = getattr(module, "CITY_LANE_DETECTOR", getattr(self.config, "CITY_LANE_DETECTOR", "default"))
            result["CITY_LANE_DETECTOR"] = name if name in {"default", "blsf-beta"} else "default"
            sign_method = str(getattr(
                module, "SIGN_DETECTOR_METHOD",
                getattr(self.config, "SIGN_DETECTOR_METHOD", "yolo"),
            )).lower()
            result["SIGN_DETECTOR_METHOD"] = (
                sign_method if sign_method in {"svm", "yolo"} else "yolo"
            )
            for name, spec in BLSF_DEFAULTS.items():
                try:
                    number = float(getattr(module, name, getattr(self.config, name, spec[0])))
                    result[name] = int(number) if spec[3] is int else number
                except (TypeError, ValueError):
                    result[name] = spec[0]
        else:
            result["USE_ML_LANE_DETECTOR"] = bool(getattr(module, "USE_ML_LANE_DETECTOR", getattr(self.config, "USE_ML_LANE_DETECTOR", False)))
        return result

    def _normalize_vision_settings(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("vision settings must be a JSON object")
        unknown = sorted(set(payload) - set(self._vision_setting_names()))
        if unknown:
            raise ValueError("unknown vision setting(s): " + ", ".join(unknown))
        clean = {}
        for name, value in payload.items():
            if name in INTEGER_RANGES:
                if isinstance(value, bool):
                    raise ValueError(name + " must be an integer")
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(name + " must be an integer") from None
                low, high = INTEGER_RANGES[name]
                if not math.isfinite(number) or not number.is_integer() or not low <= number <= high:
                    raise ValueError(f"{name} must be an integer between {low} and {high}")
                if name == "HOUGH_BLUR_KERNEL" and number != 1 and number % 2 == 0:
                    raise ValueError("HOUGH_BLUR_KERNEL must be 1 or an odd integer")
                clean[name] = int(number)
            elif name in {
                "OLD_METHOD",
                "HOUGH_MORPH_CLOSE",
                "SIGN_AREA_FILTER_ENABLED",
                "SVM_TEMPORAL_TRACKING_ENABLED",
                "USE_ML_LANE_DETECTOR",
                "HALL_LINE_TRACKING_ENABLED",
            }:
                if not isinstance(value, bool):
                    raise ValueError(name + " must be boolean")
                clean[name] = value
            elif name == "HALL_LINE_TRACKING_MAX_MISSED":
                if isinstance(value, bool):
                    raise ValueError(name + " must be an integer")
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(name + " must be an integer") from None
                if not math.isfinite(number) or not number.is_integer() or not 1 <= number <= 12:
                    raise ValueError(name + " must be an integer between 1 and 12")
                clean[name] = int(number)
            elif name == "SIGN_AREA_FILTER_TARGETS":
                from traffic_sign_detector.area_filter import validate_sign_area_filter
                validate_sign_area_filter(name, value)
                clean[name] = list(value)
            elif name == "SIGN_AREA_MIN_PX2":
                if isinstance(value, bool):
                    raise ValueError(name + " must be numeric")
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(name + " must be numeric") from None
                if not math.isfinite(number) or not 0 <= number <= 10000000:
                    raise ValueError(name + " must be between 0 and 10000000 px²")
                clean[name] = int(number) if number.is_integer() else number
            elif name == "CITY_LANE_DETECTOR":
                if self._mode_slug() != "city" or value not in {"default", "blsf-beta"}:
                    raise ValueError("City lane detector must be default or blsf-beta")
                clean[name] = value
            elif name == "SIGN_DETECTOR_METHOD":
                method = str(value).strip().lower() if isinstance(value, str) else ""
                if self._mode_slug() != "city" or method not in {"svm", "yolo"}:
                    raise ValueError("SIGN_DETECTOR_METHOD must be svm or yolo in City mode")
                clean[name] = method
            elif name in BLSF_DEFAULTS:
                default, low, high, converter = BLSF_DEFAULTS[name]
                if isinstance(value, bool):
                    raise ValueError(name + " must be numeric")
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(name + " must be numeric") from None
                if not math.isfinite(number) or not low <= number <= high:
                    raise ValueError(f"{name} must be between {low} and {high}")
                if converter is int and not number.is_integer():
                    raise ValueError(name + " must be an integer")
                if name == "BLSF_MEDIAN_KERNEL" and (int(number) < 3 or int(number) % 2 == 0):
                    raise ValueError("BLSF_MEDIAN_KERNEL must be an odd integer of at least 3")
                clean[name] = converter(number)
        return clean

    @_config_transaction
    def _apply_vision_settings(self, settings, persist=True):
        clean = self._normalize_vision_settings(settings)
        module, filename = self._vision_mode_module(), self.config_filename()
        old = {key: getattr(module, key, getattr(self.config, key, None)) for key in clean}
        previous_file = None
        live_sign_detector = False
        sign_detector_pending = False
        runtime = getattr(module, "runtime_robot", None)
        runtime_method_changed = False
        try:
            if persist:
                with open(filename, "r", encoding="utf-8") as handle:
                    previous_file = json.load(handle)
                if not isinstance(previous_file, dict):
                    raise ValueError("mode configuration must be a JSON object")

            requested_method = clean.get("SIGN_DETECTOR_METHOD")
            previous_method = old.get("SIGN_DETECTOR_METHOD")
            if (
                requested_method is not None
                and requested_method != previous_method
                and runtime is not None
            ):
                switch = getattr(runtime, "set_sign_detector_method", None)
                if callable(switch):
                    outcome = switch(requested_method)
                    runtime_method_changed = bool(
                        isinstance(outcome, dict) and outcome.get("changed")
                    )
                    live_sign_detector = bool(
                        isinstance(outcome, dict) and outcome.get("active")
                    )
                    sign_detector_pending = not live_sign_detector

            for key, value in clean.items():
                setattr(module, key, value)
                if module is not self.config:
                    try:
                        setattr(self.config, key, value)
                    except Exception:
                        pass
            if persist:
                updated = dict(previous_file)
                updated.update(clean)
                self._write_json_atomic(filename, updated)
        except Exception:
            for key, value in old.items():
                try:
                    setattr(module, key, value)
                    setattr(self.config, key, value)
                except Exception:
                    logger.exception("Could not roll back vision setting %s", key)
            if runtime_method_changed and runtime is not None:
                try:
                    runtime.set_sign_detector_method(previous_method or "yolo")
                except Exception:
                    logger.exception(
                        "Could not roll back live sign detector after settings failure"
                    )
            raise

        current = self._vision_tuning_snapshot()
        active = current.get("CITY_LANE_DETECTOR", "default") if self._mode_slug() == "city" else ("ml" if current.get("USE_ML_LANE_DETECTOR") else "default")
        changed = [key for key, value in clean.items() if old.get(key) != value]
        sign_method = str(current.get("SIGN_DETECTOR_METHOD", "yolo")).lower()
        restart = [
            key for key in changed
            if key in RESTART_ONLY
            and not (key == "SVM_TEMPORAL_TRACKING_ENABLED" and sign_method != "svm")
        ]
        inactive = (
            ["SVM_TEMPORAL_TRACKING_ENABLED"]
            if "SVM_TEMPORAL_TRACKING_ENABLED" in changed and sign_method != "svm"
            else []
        )
        if active == "blsf-beta":
            restart.extend(key for key in changed if key in BLSF_DEFAULTS)
        return {
            "settings": current,
            "changed": changed,
            "restart_required": sorted(set(restart)),
            "inactive_settings": inactive,
            "live_hough_settings": active == "default" and any(key in changed for key in ("OLD_METHOD","LANE_THRESHOLD","HOUGH_THRESHOLD","HOUGH_MIN_LINE_LENGTH","HOUGH_MAX_LINE_GAP","HOUGH_BLUR_KERNEL","HOUGH_MORPH_CLOSE")),
            "live_line_tracking_settings": any(key in changed for key in ("HALL_LINE_TRACKING_ENABLED", "HALL_LINE_TRACKING_MAX_MISSED", "HALL_LINE_TRACKING_REACQUIRE_FRAMES")),
            "live_sign_detector": live_sign_detector,
            "sign_detector_pending": sign_detector_pending,
            "run_level": str(getattr(self.config, "RUN_LVL", "UNKNOWN")),
        }

    def vision_tuning_api(self):
        if request.method == "GET":
            mode = self._mode_slug()
            return jsonify(mode=mode, settings=self._vision_tuning_snapshot(), controls_enabled=self._control_allowed(),
                run_level=str(getattr(self.config, "RUN_LVL", "UNKNOWN")),
                lane_detector_options=["default","blsf-beta"] if mode == "city" else ["default","ml"],
                setting_semantics={"BLSF":"BLSF caches constructor parameters; process restart required when active.",
                    "detector":"City SVM/YOLO sign inference is replaced live at a safe worker boundary. The previous worker remains active while the replacement initializes; restart is not required.",
                    "LANE_METHOD":"OLD_METHOD=false uses Sobel gradient magnitude + Hough; true uses legacy grayscale threshold + Canny + Hough. This setting is read on every frame when Classical/Hough is active.",
                    "HOUGH":"Classical Hough reads these settings while processing frames.",
                    "SVM_TEMPORAL_TRACKING":"Applied only when SIGN_DETECTOR_METHOD is svm. It is passed to the SVM worker at startup; YOLO does not use this option and a restart is required after changes.",
                    "HALL_LINE_TRACKING":"Hall matching, the missed-frame limit and the reacquisition-frame count are read live by the City/Race Hough processor."})
        if not self._control_allowed():
            return self._control_denied()
        body = request.get_json(silent=True) or {}
        try:
            return jsonify(success=True, **self._apply_vision_settings(body.get("settings", body), persist=True))
        except (TypeError, ValueError) as exc:
            return jsonify(success=False, message=str(exc)), 400
        except Exception:
            logger.exception("Failed to apply Stream vision settings")
            return jsonify(success=False, message="vision settings could not be persisted"), 500

    @staticmethod
    def _data_url_bytes(value, limit=6*1024*1024):
        if not isinstance(value, str) or len(value) > limit*2:
            raise ValueError("image payload is missing or too large")
        match = re.fullmatch(r"data:image/(?:jpeg|png);base64,([A-Za-z0-9+/=]+)", value)
        if not match:
            raise ValueError("image must be a JPEG or PNG data URL")
        try:
            decoded = base64.b64decode(match.group(1), validate=True)
        except (ValueError, base64.binascii.Error):
            raise ValueError("image payload is invalid") from None
        if not decoded or len(decoded) > limit:
            raise ValueError("image payload is empty or too large")
        return decoded

    @staticmethod
    def _stage_data_url(image, max_width=900):
        if image is None:
            return None
        if len(image.shape) == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        if image.shape[1] > max_width:
            scale = max_width / float(image.shape[1])
            image = cv2.resize(image, (max_width, max(1,int(round(image.shape[0]*scale))),), interpolation=cv2.INTER_AREA)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY,72])
        return "data:image/jpeg;base64,"+base64.b64encode(encoded.tobytes()).decode("ascii") if ok else None

    def vision_preview_api(self):
        body = request.get_json(silent=True) or {}
        try:
            raw = cv2.imdecode(np.frombuffer(self._data_url_bytes(body.get("image")),dtype=np.uint8),cv2.IMREAD_COLOR)
            if raw is None or raw.size == 0:
                raise ValueError("frame could not be decoded")
            if raw.shape[1] > 1280:
                scale=1280.0/raw.shape[1]
                raw=cv2.resize(raw,(1280,max(1,int(round(raw.shape[0]*scale)))),interpolation=cv2.INTER_AREA)
            module=self._vision_mode_module()
            settings=self._vision_tuning_snapshot()
            if body.get("settings"):
                settings.update(self._normalize_vision_settings(body["settings"]))
            cfg=SimpleNamespace(**{**{k:v for k,v in vars(module).items() if k.isidentifier()},**settings})
            detector_name=settings.get("CITY_LANE_DETECTOR","default") if self._mode_slug()=="city" else ("ml" if settings.get("USE_ML_LANE_DETECTOR") else "default")
            stages={"input":raw}
            summary={"mode":self._mode_slug(),"pipeline":detector_name,
                "lane_edge_method": (
                    "legacy_threshold_canny" if bool(settings.get("OLD_METHOD", False))
                    else "sobel_gradient_hough"
                ) if detector_name == "default" else None,
                "lane_threshold": int(settings.get("LANE_THRESHOLD", 180)),
                "frame_width":int(raw.shape[1]),"frame_height":int(raw.shape[0]),
                "motion_commands_sent":False}
            if detector_name=="blsf-beta" and self._mode_slug()=="city":
                from vision.blsf_lane.detector import BLSFLaneDetector
                detector=BLSFLaneDetector(cfg)
                bev=detector._bev(raw.copy());weighted=detector._weighted_gray(bev)
                thresholded=detector._median_local_threshold(weighted);segments=detector._segments(thresholded)
                band,votes=detector._blsf_band(segments);binary=detector._blsf_binary(thresholded,segments,band)
                ls,rs,hist=detector._seeds(binary)
                lane_width=max(1.0,float(rs-ls)) if ls is not None and rs is not None else raw.shape[1]*float(settings.get("BLSF_DEFAULT_LANE_WIDTH",.4))
                ww=float(settings.get("BLSF_WINDOW_WIDTH_FACTOR",.4))*lane_width
                left_model=detector._ransac_parabola(detector._track(binary,ls,ww))
                right_model=detector._ransac_parabola(detector._track(binary,rs,ww))
                candidates=bev.copy();filtered=np.zeros_like(bev)
                for x1,y1,x2,y2,_length,angle in segments:
                    cv2.line(candidates,(int(x1),int(y1)),(int(x2),int(y2)),(60,220,90),1,cv2.LINE_AA)
                    if band is not None and band[0]<=angle<=band[1]:
                        cv2.line(filtered,(int(x1),int(y1)),(int(x2),int(y2)),(255,150,30),1,cv2.LINE_AA)
                selected=bev.copy();fit_count=0
                for model,color in ((left_model,(255,100,30)),(right_model,(30,180,255))):
                    if model is None: continue
                    fit_count+=1;points=[]
                    for y in range(0,bev.shape[0],4):
                        x=int(round(float(np.polyval(model,y))))
                        if 0<=x<bev.shape[1]:points.append((x,y))
                    for start,end in zip(points,points[1:]):cv2.line(selected,start,end,color,3,cv2.LINE_AA)
                stages.update({"bev":bev,"weighted_gray":weighted,"local_threshold":thresholded,"binary":binary,"candidates":candidates,"angle_filtered_segments":filtered,"selected_lane_fits":selected})
                summary.update({"candidate_segments":len(segments),"selected_angle_band":band,"angle_votes":[round(float(v),2) for v in votes],
                    "left_fit":left_model is not None,"right_fit":right_model is not None,"selected_lane_boundaries":fit_count,
                    "no_lane_reason":"No segments survived angle/length filters." if not segments else "No angle band met its vote threshold." if band is None else "No curve fit met RANSAC requirements." if not fit_count else None,
                    "preview_note":"BLSF stages run on this submitted frame only; no control function is called."})
            else:
                working=raw.copy()
                if bool(getattr(cfg,"USE_BEV",False)):
                    h,w=working.shape[:2]
                    src=np.float32([[w*float(getattr(cfg,"BEV_SRC_TL_X",.35)),h*float(getattr(cfg,"BEV_SRC_TL_Y",.6))],[w*float(getattr(cfg,"BEV_SRC_TR_X",.65)),h*float(getattr(cfg,"BEV_SRC_TR_Y",.6))],[w*float(getattr(cfg,"BEV_SRC_BR_X",1)),h*float(getattr(cfg,"BEV_SRC_BR_Y",1))],[w*float(getattr(cfg,"BEV_SRC_BL_X",0)),h*float(getattr(cfg,"BEV_SRC_BL_Y",1))]])
                    working=cv2.warpPerspective(working,cv2.getPerspectiveTransform(src,np.float32([[0,0],[w,0],[w,h],[0,h]])),(w,h))
                stages["bev"]=working
                height,width=working.shape[:2]
                candidates=working.copy();edge_views={};counts={};selected_side={}
                legacy=bool(getattr(cfg,"OLD_METHOD",False))
                threshold=int(settings.get("LANE_THRESHOLD",180));blur=int(settings.get("HOUGH_BLUR_KERNEL",3))
                votes=int(settings.get("HOUGH_THRESHOLD",15));min_len=int(settings.get("HOUGH_MIN_LINE_LENGTH",5))
                max_gap=int(settings.get("HOUGH_MAX_LINE_GAP",20));morph=bool(settings.get("HOUGH_MORPH_CLOSE",True))
                for side,tk,bk,lk,rk in (("left","LL_TOP_ROI","LL_BOTTOM_ROI","LL_LEFT_ROI","LL_RIGHT_ROI"),("right","RL_TOP_ROI","RL_BOTTOM_ROI","RL_LEFT_ROI","RL_RIGHT_ROI")):
                    top=max(0,min(height-1,int(float(getattr(cfg,tk,.4))*height)));bottom=max(top+1,min(height,int(float(getattr(cfg,bk,1))*height)))
                    left=max(0,min(width-1,int(float(getattr(cfg,lk,0))*width)));right=max(left+1,min(width,int(float(getattr(cfg,rk,1))*width)))
                    roi=working[top:bottom,left:right].copy();gray=cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY)
                    if legacy:
                        _,processed=cv2.threshold(gray,threshold,255,cv2.THRESH_BINARY);edges=cv2.Canny(processed,100,150)
                    else:
                        if blur>1:
                            blur=blur if blur%2 else blur+1
                            gray=cv2.GaussianBlur(gray,(blur,blur),0)
                        gx=cv2.Sobel(gray,cv2.CV_32F,1,0,ksize=3);gy=cv2.Sobel(gray,cv2.CV_32F,0,1,ksize=3)
                        magnitude=cv2.convertScaleAbs(cv2.magnitude(gx,gy));_,edges=cv2.threshold(magnitude,threshold,255,cv2.THRESH_BINARY)
                        if morph:edges=cv2.morphologyEx(edges,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8),iterations=1)
                    if str(getattr(cfg,"LANE_ROI_MODE","rectangle"))=="trapezoid":
                        rh,rw=edges.shape[:2];factor=float(getattr(cfg,"LL_TOP_WIDTH_FACTOR" if side=="left" else "RL_TOP_WIDTH_FACTOR",.5))
                        poly=np.array([[rw-int(rw*factor),0],[rw,0],[rw,rh],[0,rh]],np.int32) if side=="left" else np.array([[0,0],[int(rw*factor),0],[rw,rh],[0,rh]],np.int32)
                        mask=np.zeros_like(edges);cv2.fillPoly(mask,[poly],255);edges=cv2.bitwise_and(edges,edges,mask=mask)
                    lines=cv2.HoughLinesP(edges,1,np.pi/180,threshold=votes,minLineLength=max(1,min_len),maxLineGap=max(0,max_gap))
                    rows=[] if lines is None else [np.asarray(line).reshape(-1,4)[0] for line in lines]
                    counts[side]=len(rows);edge_views["left_edges" if side=="left" else "right_edges"]=edges
                    best=None;best_score=-1.0
                    for line in rows:
                        x1,y1,x2,y2=map(float,line);length=math.hypot(x2-x1,y2-y1)
                        xmid=(x1+x2)/2;ymid=(y1+y2)/2;angle=abs(math.degrees(math.atan((y2-y1)/(x2-x1+1e-9))))
                        diagonal=max(1,math.hypot(roi.shape[1],roi.shape[0]))
                        score=.25*min(length/diagonal,1)+.45*max(0,min(1,(1-xmid/max(1,roi.shape[1])) if side=="right" else xmid/max(1,roi.shape[1])))+.1*min(ymid/max(1,roi.shape[0]),1)+.2*math.exp(-((angle-90)**2)/(2*25**2))
                        cv2.line(candidates,(left+int(x1),top+int(y1)),(left+int(x2),top+int(y2)),(65,225,100),1,cv2.LINE_AA)
                        if score>best_score:best_score,best=score,line
                    if best is not None:
                        x1,y1,x2,y2=map(int,best);color=(255,100,30) if side=="left" else (30,165,255)
                        cv2.line(candidates,(left+x1,top+y1),(left+x2,top+y2),color,3,cv2.LINE_AA);selected_side[side]=True
                    else:selected_side[side]=False
                stages.update(edge_views);stages["candidates"]=candidates
                summary.update({"candidate_count_left":counts.get("left",0),"candidate_count_right":counts.get("right",0),
                    "selected_candidate_left":selected_side.get("left",False),"selected_candidate_right":selected_side.get("right",False),
                    "no_lane_reason":"No Hough segments passed the active preprocessing/ROI settings." if not any(counts.values()) else None,
                    "preview_note":"Green = Hough candidates; blue/amber = top-scoring candidate per ROI; preview only."})
                if detector_name=="ml":summary["preview_note"]="Reference Hough diagnostics only; the Race ML runtime is not invoked here."
            return jsonify(success=True,stages={name:self._stage_data_url(img) for name,img in stages.items() if img is not None},summary=summary)
        except (TypeError,ValueError) as exc:
            return jsonify(success=False,message=str(exc)),400
        except Exception:
            logger.exception("Vision preview failed")
            return jsonify(success=False,message="could not analyze this frame"),500

    @staticmethod
    def _live_json_value(value, depth=0):
        if depth > 5:
            return None
        if isinstance(value, np.generic):
            return value.item()
        if isinstance(value, np.ndarray):
            if value.size <= 120:
                return value.tolist()
            return {"shape": list(value.shape), "dtype": str(value.dtype)}
        if isinstance(value, dict):
            return {str(key): StreamVisionMixin._live_json_value(item, depth + 1)
                    for key, item in list(value.items())[:80]}
        if isinstance(value, (tuple, list)):
            return [StreamVisionMixin._live_json_value(item, depth + 1) for item in value[:120]]
        if isinstance(value, (str, bool, int, float)) or value is None:
            if isinstance(value, float) and not math.isfinite(value):
                return None
            return value
        return str(value)[:160]

    def live_vision_debug_api(self):
        """Expose actual latest runtime debug stages; this endpoint never re-runs perception."""
        lock = getattr(self.config, "stream_vision_debug_lock", None)
        if lock is None:
            snapshot = getattr(self.config, "stream_vision_debug_snapshot", None)
        else:
            with lock:
                snapshot = getattr(self.config, "stream_vision_debug_snapshot", None)
        if not isinstance(snapshot, dict):
            return jsonify(success=True, available=False, reason="The active mode has not published a detector result yet.", stages=[])
        debug = snapshot.get("debug") if isinstance(snapshot.get("debug"), dict) else None
        try:
            age_ms = max(0.0, (time.monotonic() - float(snapshot.get("monotonic_at", time.monotonic()))) * 1000.0)
        except (TypeError, ValueError, OverflowError):
            age_ms = None
        result = snapshot.get("result", {}) if isinstance(snapshot.get("result"), dict) else {}
        stale_after_ms = 1500.0
        freshness = "unknown" if age_ms is None else ("stale" if age_ms > stale_after_ms else "fresh")
        summary = {
            "mode": snapshot.get("mode", self._mode_slug()),
            "captured_at": snapshot.get("timestamp"),
            "age_ms": age_ms,
            "freshness": freshness,
            "stale_after_ms": stale_after_ms,
            "result": self._live_json_value(result),
        }
        if not debug:
            summary["no_lane_reason"] = "The live detector reported lane_type=none." if result.get("lane_type") == "none" else None
            return jsonify(success=True, available=False,
                           reason="The runtime result is available, but this detector did not publish intermediate images. Enable Stream/DEBUG or use snapshot preview.",
                           summary=summary, stages=[])
        stage_images = {}
        for key, value in debug.items():
            if isinstance(value, np.ndarray) and value.ndim in (2, 3) and value.size:
                stage_images[str(key)] = value
        combined = debug.get("combined")
        draw_data = debug.get("draw_data")
        if isinstance(combined, np.ndarray) and combined.size and isinstance(draw_data, dict):
            try:
                from visualization.lane_debug_overlay import render_lane_debug_overlay
                annotated = render_lane_debug_overlay(combined, draw_data, self.config, steering_angle=result.get('steering_angle'))
                if isinstance(annotated, np.ndarray) and annotated.size:
                    stage_images["annotated"] = annotated
            except Exception:
                logger.debug("Could not render live geometry overlay", exc_info=True)
        segments = debug.get("segments")
        if isinstance(segments, (tuple, list)) and isinstance(combined, np.ndarray) and combined.ndim == 3:
            candidates = combined.copy()
            filtered = combined.copy()
            band = debug.get("selected_angle_band")
            for item in segments[:1500]:
                try:
                    coords = np.asarray(item, dtype=np.float64).reshape(-1)
                    if coords.size < 4 or not np.all(np.isfinite(coords[:4])):
                        continue
                    p1 = (int(round(coords[0])), int(round(coords[1])))
                    p2 = (int(round(coords[2])), int(round(coords[3])))
                    cv2.line(candidates, p1, p2, (60, 220, 90), 1, cv2.LINE_AA)
                    angle = float(coords[5]) if coords.size >= 6 else None
                    if band is not None and angle is not None and float(band[0]) <= angle <= float(band[1]):
                        cv2.line(filtered, p1, p2, (255, 150, 30), 2, cv2.LINE_AA)
                except (TypeError, ValueError, OverflowError, IndexError):
                    continue
            stage_images["candidates"] = candidates
            if band is not None:
                stage_images["angle_filtered_segments"] = filtered
        elif isinstance(combined, np.ndarray) and isinstance(draw_data, dict):
            line_sets = draw_data.get("lines", {})
            if isinstance(line_sets, dict) and any(value is not None for value in line_sets.values()):
                candidates = combined.copy()
                offsets = draw_data.get("line_offsets", {})
                for side, color in (("LL", (255, 100, 30)), ("RL", (30, 165, 255)), ("CW", (0, 220, 220))):
                    rows = line_sets.get(side)
                    offset = offsets.get(side, (0, 0))
                    if rows is None:
                        continue
                    try:
                        ox, oy = int(offset[0]), int(offset[1])
                    except (TypeError, ValueError, IndexError):
                        ox, oy = 0, 0
                    for line in list(rows)[:800]:
                        try:
                            coords = np.asarray(line, dtype=np.float64).reshape(-1)
                            if coords.size < 4 or not np.all(np.isfinite(coords[:4])):
                                continue
                            p1 = (int(round(coords[0] + ox)), int(round(coords[1] + oy)))
                            p2 = (int(round(coords[2] + ox)), int(round(coords[3] + oy)))
                            cv2.line(candidates, p1, p2, color, 1, cv2.LINE_AA)
                        except (TypeError, ValueError, OverflowError):
                            continue
                stage_images["candidates"] = candidates
        line_counts = {}
        if isinstance(draw_data, dict):
            lines = draw_data.get("lines", {})
            if isinstance(lines, dict):
                for key, value in lines.items():
                    try:
                        line_counts[str(key)] = 0 if value is None else len(value)
                    except TypeError:
                        line_counts[str(key)] = 0
            summary["geometry"] = self._live_json_value({key: draw_data[key] for key in (
                "kind", "frame_width", "frame_height", "roi_bounds", "midpoints",
                "frame_center_x", "lane_center_x", "lane_center_offset_px", "lane_type",
                "crosswalk", "lane_error") if key in draw_data})
        summary["debug_kind"] = draw_data.get("kind") if isinstance(draw_data, dict) else None
        summary["line_counts"] = line_counts
        summary["candidate_segments"] = len(segments) if isinstance(segments, (tuple, list)) else sum(line_counts.values())
        summary["no_lane_reason"] = ("The live detector reported lane_type=none; inspect the stage images and ROI/candidate counts." if result.get("lane_type") == "none" else None)
        stages = sorted(stage_images)
        requested_stage = str(request.args.get("stage", "annotated")).strip()
        stage = requested_stage if requested_stage in stage_images else ("annotated" if "annotated" in stage_images else (stages[0] if stages else None))
        if stage is None:
            return jsonify(success=True, available=False, reason="A live result exists, but no image-shaped debug stages were published.", summary=summary, stages=stages)
        return jsonify(success=True, available=True, stage=stage, requested_stage_available=(requested_stage == stage),
                       stages=stages, stage_image=self._stage_data_url(stage_images[stage]), summary=summary,
                       source="actual runtime perception result; this endpoint does not re-run the detector")

    def diagnostic_bundle_api(self):
        max_request_bytes = 40 * 1024 * 1024
        if request.content_length is not None and request.content_length > max_request_bytes:
            return jsonify(success=False, message="diagnostic request exceeds the 40 MiB limit"), 413

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(success=False, message="request body must be a JSON object"), 400
        include_frame = body.get("include_frame", bool(body.get("frame")))
        include_stages = body.get("include_stages", bool(body.get("stages")))
        if not isinstance(include_frame, bool) or not isinstance(include_stages, bool):
            return jsonify(success=False, message="include_frame and include_stages must be booleans"), 400

        def validate_image(value, limit, field_name):
            payload = self._data_url_bytes(value, limit=limit)
            decoded = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
            if decoded is None or decoded.size == 0:
                raise ValueError(field_name + " must contain a decodable JPEG or PNG image")
            if decoded.shape[0] > 8192 or decoded.shape[1] > 8192:
                raise ValueError(field_name + " dimensions must not exceed 8192 by 8192 pixels")
            extension = ".png" if value.startswith("data:image/png;") else ".jpg"
            return payload, extension

        frame_payload = None
        stage_payloads = []
        try:
            if include_frame:
                frame_payload = validate_image(body.get("frame"), 3 * 1024 * 1024, "frame")

            if include_stages:
                stages = body.get("stages", {})
                if not isinstance(stages, dict):
                    raise ValueError("stages must be a JSON object when include_stages is enabled")
                if len(stages) > 12:
                    raise ValueError("at most 12 Vision stage images may be included")
                for name, value in stages.items():
                    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_-]{1,48}", name):
                        raise ValueError("Vision stage names must use 1-48 lowercase letters, digits, underscores or hyphens")
                    payload, extension = validate_image(value, 2 * 1024 * 1024, "Vision stage " + name)
                    stage_payloads.append((name, payload, extension))

            timestamp = time.time()
            snapshot = {
                "created_at": timestamp,
                "mode": self._mode_slug(),
                "run_level": str(getattr(self.config, "RUN_LVL", "UNKNOWN")),
                "config": self._full_config_snapshot(),
                "vision": self._vision_tuning_snapshot(),
            }
            lock = getattr(self.config, "stream_vision_debug_lock", None)
            if lock is None:
                live = getattr(self.config, "stream_vision_debug_snapshot", None)
            else:
                with lock:
                    live = getattr(self.config, "stream_vision_debug_snapshot", None)
            if isinstance(live, dict):
                live_debug = live.get("debug") if isinstance(live.get("debug"), dict) else {}
                live_result = live.get("result", {}) if isinstance(live.get("result"), dict) else {}
                monotonic_at = live.get("monotonic_at")
                try:
                    result_age_ms = max(0.0, (time.monotonic() - float(monotonic_at)) * 1000.0)
                except (TypeError, ValueError, OverflowError):
                    result_age_ms = None
                snapshot["live_vision"] = {
                    "timestamp": live.get("timestamp"),
                    "mode": live.get("mode"),
                    "result_age_ms": result_age_ms,
                    "result": self._live_json_value(live_result),
                    "debug_available": bool(live_debug),
                    "stages": sorted(
                        key for key, value in live_debug.items()
                        if isinstance(value, np.ndarray) and value.ndim in (2, 3)
                    ),
                }
            else:
                snapshot["live_vision"] = {"available": False}
            try:
                health = self.health()
                snapshot["health"] = health.get_json(silent=True) if hasattr(health, "get_json") else None
            except Exception:
                snapshot["health"] = {"available": False}
            workspace = self._read_json_file(self._state_filename("workspace"), {"workspace": {}, "profiles": {}})
            snapshot["workspace"] = workspace.get("workspace", {})
            snapshot["workspace_profiles"] = sorted((workspace.get("profiles") or {}).keys())
            snapshot["recent_logs"] = [
                {
                    "timestamp": value.get("timestamp"),
                    "level": value.get("level"),
                    "logger": value.get("logger"),
                    "message": _stream_module._redact_log_message(value.get("message", "")),
                }
                for value in list(_stream_module._STREAM_LOGS)[-200:]
            ]
            snapshot["export_options"] = {
                "camera_frame_included": frame_payload is not None,
                "vision_stage_images_included": [name for name, _payload, _extension in stage_payloads],
                "images_omitted": frame_payload is None and not stage_payloads,
                "log_redaction": "best-effort; inspect logs and configuration before sharing",
            }

            out = io.BytesIO()
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("diagnostic.json", json.dumps(snapshot, ensure_ascii=False, indent=2, default=str))
                if frame_payload is not None:
                    payload, extension = frame_payload
                    archive.writestr("current_frame" + extension, payload)
                for name, payload, extension in stage_payloads:
                    archive.writestr("vision_stages/" + name + extension, payload)
            out.seek(0)
            return send_file(
                out,
                mimetype="application/zip",
                as_attachment=True,
                download_name=f"stream-diagnostics-{self._mode_slug()}-{int(timestamp)}.zip",
            )
        except (TypeError, ValueError) as exc:
            return jsonify(success=False, message=str(exc)), 400
        except Exception:
            logger.exception("Could not create Stream diagnostic bundle")
            return jsonify(success=False, message="diagnostic bundle creation failed"), 500


def register_vision_routes(app,streamer):
    app.add_url_rule("/api/vision/tuning","vision_tuning_api",streamer.vision_tuning_api,methods=["GET","POST"])
    app.add_url_rule("/api/vision/preview","vision_preview_api",streamer.vision_preview_api,methods=["POST"])
    app.add_url_rule("/api/vision/live","live_vision_debug_api",streamer.live_vision_debug_api,methods=["GET"])
    app.add_url_rule("/api/diagnostics/bundle","diagnostic_bundle_api",streamer.diagnostic_bundle_api,methods=["POST"])
