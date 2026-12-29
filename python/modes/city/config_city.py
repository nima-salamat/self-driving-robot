import os

from utils.camera_defaults import (
    CAM_HEIGHT,
    CAM_WIDTH,
    CAMERA_FALLBACK_TO_OPENCV,
    CAMERA_FOURCC,
    CAMERA_MODE,
    CAMERA_OPENCV_BACKEND,
    OPENCV_NUM_THREADS,
    USBCAM_ADDR,
    resize_height,
    resize_width,
)

MODE = "city"
# Wake the single-owner middleware executor on topic publication, avoiding poll latency.
MIDDLEWARE_PROFILE = "low-latency"
# Settings marked [JSON] below are overridden by city.json at startup when CHANGE_WITH_JSON=True.

# --- Camera Defaults ---
CAMERA_PITCH_DEG = -40 # camera angle in real world
CAMERA_HEIGHT = 27 # height of camera in real world
# Camera backend defaults are shared with calibration.
CAMERA_FPS = 60.0
# Apply saved intrinsic/distortion calibration to runtime camera frames.
APPLY_CAMERA_CALIBRATION = True
CAMERA_CALIBRATION_FILE = "assets/camera_calibrations/camera_calibration.npz"  # [JSON] active camera intrinsic/distortion model

# --- ROI Shape Features ---
# Values are normalized (0.0 – 1.0), multiplied by frame width/height

# Options: "rectangle" or "trapezoid"
LANE_ROI_MODE = "rectangle"  # [JSON] lane-region geometry mode: rectangle or trapezoid

# Toggle for Crosswalk Trapezoid (True = Isosceles Trapezoid, False = Rectangle)
CW_TRAPEZOID_MODE = False  # [JSON] crosswalk ROI shape: true=trapezoid, false=rectangle
ST_TRAPEZOID_MODE = True  # [JSON] sign/AprilTag ROI shape: trapezoid or rectangle
OBJ_TRAPEZOID_MODE = True  # [JSON] object ROI shape: trapezoid or rectangle

# Top width factor for trapezoids (0.0 to 1.0)
# 0.5 means the top edge will be 50% of the base width
RL_TOP_WIDTH_FACTOR = 0.85  # [JSON] top width of the right-lane trapezoid as a fraction of its base
LL_TOP_WIDTH_FACTOR = 0.85  # [JSON] top width of the left-lane trapezoid as a fraction of its base
CW_TOP_WIDTH_FACTOR = 0.90  # [JSON] top width of the crosswalk trapezoid as a fraction of its base
ST_TOP_WIDTH_FACTOR = 0.8  # [JSON] top width of the sign/AprilTag trapezoid as a fraction of its base
OBJ_TOP_WIDTH_FACTOR = 0.8  # [JSON] top width of the object ROI trapezoid as a fraction of its base

# Right lane ROI (fraction of frame)
RL_TOP_ROI = 0.8  # [JSON] right-lane ROI top edge; Y normalized by frame height
RL_BOTTOM_ROI = 1  # [JSON] right-lane ROI bottom edge; Y normalized by frame height
RL_LEFT_ROI = 0.6  # [JSON] right-lane ROI left edge; X normalized by frame width
RL_RIGHT_ROI = 0.9  # [JSON] right-lane ROI right edge; X normalized by frame width

# Left lane ROI
LL_TOP_ROI = 0.8  # [JSON] left-lane ROI top edge; Y normalized by frame height
LL_BOTTOM_ROI = 1  # [JSON] left-lane ROI bottom edge; Y normalized by frame height
LL_LEFT_ROI = 0.2  # [JSON] left-lane ROI left edge; X normalized by frame width
LL_RIGHT_ROI = 0.5  # [JSON] left-lane ROI right edge; X normalized by frame width

# Crosswalk ROI (if you later want stop line detection)
CW_TOP_ROI = 0.8  # [JSON] crosswalk ROI top edge; normalized frame coordinates
CW_BOTTOM_ROI = 1.0  # [JSON] crosswalk ROI bottom edge; normalized frame coordinates
CW_LEFT_ROI = 0.3  # [JSON] crosswalk ROI left edge; normalized frame coordinates
CW_RIGHT_ROI = 0.9  # [JSON] crosswalk ROI right edge; normalized frame coordinates

# Apriltag ROI
AT_TOP_ROI = 0.0
AT_BOTTOM_ROI = 1
AT_LEFT_ROI = 0.0
AT_RIGHT_ROI = 1.0

# Traffic Light ROI
TL_TOP_ROI = 0.0
TL_BOTTOM_ROI = 1
TL_LEFT_ROI = 0.0
TL_RIGHT_ROI = 1.0

# Sign or Tag ROI
ST_TOP_ROI = 0.0  # [JSON] sign/AprilTag processing crop top edge
ST_BOTTOM_ROI = 1  # [JSON] sign/AprilTag processing crop bottom edge
ST_LEFT_ROI = 0.0  # [JSON] sign/AprilTag processing crop left edge
ST_RIGHT_ROI = 1.0  # [JSON] sign/AprilTag processing crop right edge

# Object ROI
OBJ_TOP_ROI = 0.0  # [JSON] object-detection ROI top edge
OBJ_BOTTOM_ROI = 1  # [JSON] object-detection ROI bottom edge
OBJ_LEFT_ROI = 0.0  # [JSON] object-detection ROI left edge
OBJ_RIGHT_ROI = 1.0  # [JSON] object-detection ROI right edge

# --- Control Gains ---
# These are proportional gains for steering correction
LOW_KP = 0.5 # smaller correction when error is small
HIGH_KP = 0.7 # stronger correction when error is large
# now high and low kp dont use in city vision  

# --- Debugging ---
# If True, will draw ROIs, lane midpoints, error, etc.
DEBUG = True

# --- Arduino Serial Settings ---
SERIAL_PORT = "/dev/ttyUSB0"   # adjust if different
BAUD_RATE = 115200             # same as in your arduino etc 
SERIAL_TIMEOUT = 0.1

# --- Servo Angle Limits ---
MIN_SERVO_ANGLE = 55.0
MAX_SERVO_ANGLE = 125.0
# --- Servo Default Config ---
SERVO_CENTER = 95
SERVO_DIRECTION = "ltr" # left = 0 and right = 180

# Optional frame-to-frame line identity association using Hall matching.
HALL_LINE_TRACKING_ENABLED = False  # [JSON] enable temporal line tracking
HALL_LINE_TRACKING_MAX_MISSED = 4  # [JSON] tolerated missed frames before LOST
HALL_LINE_TRACKING_REACQUIRE_FRAMES = 1  # [JSON] one geometrically valid hit confirms a returning boundary

# --- Speed Config ---
SPEED = 175  # [JSON] default City lane-following motor PWM command (-255..255)
REVERSE_BRAKING_ENABLED = False  # [JSON] opt-in counter-torque stop method; disabled by default
# Lane detection remains active, but lane-loss SAFE_STOP/automatic resume is
# opt-in. When false, City retains the last acknowledged steering angle if no
# trustworthy lane is available and keeps the configured speed. Camera,
# middleware, firmware and actuator interlocks remain independent and active.
CITY_LANE_SAFETY_STOP_ENABLED = False  # [JSON] enable strict lane-loss STOP and confirmed auto-resume behavior
CITY_CONTINUE_ON_LANE_LOSS = False  # [JSON] with lane safety enabled, allow <=1 s reduced-speed dropout after first valid lane
# Explicit bench-test profile: keep lane perception diagnostics, but do not
# stop solely because lane geometry is missing/untrusted or a recoverable lane
# request timed out. Camera freshness and all MCU/actuator interlocks remain on.
CITY_RELAXED_PERCEPTION_TEST = False  # [CLI] enabled only by --city-relaxed-perception-test
CITY_TEST_SPEED_LIMIT = 80  # hard software cap while the test profile is enabled
CITY_TEST_FALLBACK_SPEED = 40  # cap when lane geometry is unavailable
CITY_FRONT_SENSOR_GUARD_ENABLED = False  # [JSON] City-only forward obstacle interlock; off by default for layouts without a usable front ultrasonic sensor
HARDCODE_SPEED = 220  # [JSON] default PWM for newly added Stream maneuver-chain steps (0..255)
# Arduino lane-change sequences sent during startup; format: f|b PWM PULSES SERVO.
OBSTACLE_LANE_LEFT_SEQUENCE = "b 170 110 70 b 170 80 125"  # [JSON] startup sequence for the left lane maneuver
OBSTACLE_LANE_RIGHT_SEQUENCE = "f 170 70 125 f 170 70 70"  # [JSON] startup sequence for the right lane maneuver
SEND_AUTOMATIC_ARDUINO_COMMANDS = True  # [JSON] allow automatic Python control/config commands; manual Stream commands bypass this gate
# City pedestrian/crosswalk routes (f=forward, b=reverse; each command has four tokens).
CITY_CROSSWALK_TURN_RIGHT_SEQUENCE = "f 220 80 95 f 220 80 120 b 220 80 65 f 220 85 110"  # [JSON] route for TURN RIGHT tags
CITY_CROSSWALK_TURN_LEFT_SEQUENCE = "f 220 110 95 f 220 130 65"  # [JSON] route for TURN LEFT tags
CITY_CROSSWALK_STRAIGHT_SEQUENCE = "f 220 220 95"  # [JSON] route for STRAIGHT tags
MOTOR_COMMAND_REFRESH_INTERVAL = 0.0  # Send the requested motor PWM on every City control-loop iteration

# --- Crosswalk Setting ---
CROSSWALK_SLEEP = 3  # [JSON] delay after handling a crosswalk, in seconds
CROSSWALK_THRESH_SPEND = 8  # [JSON] crosswalk re-detection cooldown window, in seconds

# Stream (enable/disable) 
STREAM = False
STREAM_PREVIEW_FPS = 2.0  # Low-cost asynchronous City dashboard preview rate; control FPS is independent.
STREAM_VIEWER_IDLE_TIMEOUT_S = 2.5  # Stop rendering preview frames after the dashboard stops requesting them.
STREAM_JPEG_QUALITY = 60  # Lower JPEG cost for the live Pi preview; adjustable in Stream settings.
ENCODER_MAP_ENABLED = False
# Physical geometry and initial effective steering model for the encoder map.
# 25 degrees is a tunable starting estimate, not a measured wheel angle.
ENCODER_PULSE_DISTANCE_CM = 0.4
ENCODER_WHEELBASE_CM = 25.0
ENCODER_ROAD_ANGLE_MIN_DEG = None  # Measured signed road-wheel angle at MIN_SERVO_ANGLE
ENCODER_ROAD_ANGLE_MAX_DEG = None  # Measured signed road-wheel angle at MAX_SERVO_ANGLE
ENCODER_MAX_WHEEL_ANGLE_DEG = 25.0

CONFIDENCE_AWARE_ENABLED = False  # [JSON] enable the startup-created confidence-aware speed limiter
CONFIDENCE_SLOW_THRESHOLD = 0.65  # [JSON] speed reduction confidence threshold
CONFIDENCE_STOP_THRESHOLD = 0.30  # [JSON] confirmed stop confidence threshold
ADAPTIVE_OBSTACLE_AVOIDANCE_ENABLED = False  # Not exposed in City; Race owns adaptive obstacle motion
debug_frames_list = [] # global stream frame variable

# tack snapshot and video of camera
TAKE_PICTURE = False
RECORD_VIDEO = False  # [JSON] enable or disable runtime video recording

# Lane Width (distance between two lane in the track)
LANE_WIDTH = 30 # cm

# Static Threshold
LANE_THRESHOLD = 180  # [JSON] pixel-intensity threshold used by classical lane detection
CROSSWALK_THRESHOLD = 180  # [JSON] pixel threshold used by crosswalk detection
CROSSWALK_VERTICAL_MIN_LINES = 6  # [JSON] minimum vertical line segments required to classify a crosswalk
CROSSWALK_HORIZONTAL_MIN_LINES = 3  # [JSON] minimum horizontal line segments required to classify a crosswalk
CROSSWALK_CANNY_LOW_THRESHOLD = 100  # [JSON] lower Canny edge threshold for crosswalk lines
CROSSWALK_CANNY_HIGH_THRESHOLD = 150  # [JSON] upper Canny edge threshold for crosswalk lines
CROSSWALK_HOUGH_THRESHOLD = 20  # [JSON] Hough accumulator threshold for crosswalk segments
CROSSWALK_HOUGH_MIN_LINE_LENGTH = 5  # [JSON] minimum Hough segment length before geometric filtering
CROSSWALK_HOUGH_MAX_LINE_GAP = 5  # [JSON] maximum gap for joining broken Hough line segments
CROSSWALK_HORIZONTAL_ANGLE_TOLERANCE_DEG = 30.0  # [JSON] maximum angle from horizontal
CROSSWALK_VERTICAL_ANGLE_TOLERANCE_DEG = 30.0  # [JSON] maximum angle away from vertical
CROSSWALK_MIN_LINE_LENGTH_RATIO = 0.10  # [JSON] minimum segment length relative to crosswalk ROI diagonal
CROSSWALK_MIN_LINE_LENGTH_PX = 10  # [JSON] absolute minimum crosswalk segment length
CROSSWALK_MIN_BOTTOM_DISTANCE_RATIO = 0.70  # [JSON] lowest horizontal stripe must reach this fraction of ROI height

# Run Level 
RUN_LVL = "MOVE"  # [JSON] runtime level selected by legacy/dashboard controls: MOVE or STOP
STOP_COMMAND_REFRESH_INTERVAL = 0.25
SEND_TRAFFIC_STOP_COMMAND = False

# Change Configs based on json file
CHANGE_WITH_JSON = True

# Set use sign or apriltag detector
WITH_SIGN = True  # [JSON] enable traffic-sign detection; false disables this marker detector
WITH_APRILTAG = not WITH_SIGN  # [JSON] enable AprilTag detection; do not enable with WITH_SIGN

READ_SIGN_THRESHOLD = 40  # [JSON] loop iterations between sign-inference submissions; higher reduces inference frequency
YOLO_CONFIDENCE_THRESHOLD = 0.20  # [JSON] minimum YOLO class confidence required to accept a detection
SVM_REJECTION_THRESHOLD = 1.0  # [JSON] multiplier for the calibrated SVM open-set distance envelope
MULTIPROCESS_SIGN_MIN_INTERVAL_S = 0.75  # Minimum seconds between process-backed YOLO/SVM submissions

# Targeted detector-box filter. Area uses detector pixel coordinates (px²);
# 900 px² is a tunable 30×30 px starting point, not an empirical calibration.
SIGN_AREA_FILTER_ENABLED = True  # [JSON] enable minimum bounding-box-area filtering for selected signs
SIGN_AREA_FILTER_TARGETS = ["STOP"]  # [JSON] sign labels affected by the area filter (for example STOP)
SIGN_AREA_MIN_PX2 = 900  # [JSON] minimum accepted detector-box area in square pixels

# Sign or Tag id
TURN_RIGHT = 2  # [JSON] numeric AprilTag ID interpreted as TURN RIGHT
TURN_LEFT = 3  # [JSON] numeric AprilTag ID interpreted as TURN LEFT
STRAIGHT = 4  # [JSON] numeric AprilTag ID interpreted as STRAIGHT
STOP = 5  # [JSON] numeric AprilTag ID interpreted as STOP

# without arduino
WITHOUT_ARDUINO = os.name == "nt"

# Serial recovery / telemetry
SERIAL_MAX_RETRIES = 3
SERIAL_STARTUP_WAIT = 8.0  # Allow USB reset plus correlated STOP and control-lease ACKs.
SERIAL_REBOOT_WAIT = 2.0
SERIAL_RECONNECT_INTERVAL = 0.5
SERIAL_RECONNECT_TIMEOUT = 0.5
SERIAL_COMMAND_WRITE_TIMEOUT = 0.1
LANE_FRAME_MAX_AGE = 0.25  # [JSON] maximum age of a camera frame accepted for motion
LANE_LOSS_MAX_SECONDS = 0.2  # [JSON] short lane-dropout grace before STOP when pulse recovery is off
LANE_SINGLE_SPEED_FACTOR = 0.5  # [JSON] configured-speed fraction when only one boundary is visible
LANE_LOSS_SPEED_FACTOR = 0.25  # [JSON] configured-speed fraction during a brief lane dropout
LANE_RECOVERY_SPEED_STEP = 10  # [JSON] maximum PWM increase per distinct fresh lane frame
# Require independent fresh observations before automatically releasing a
# perception STOP. A one-sided line requires a longer confirmation window.
LANE_RESUME_FULL_FRAMES = 4  # [JSON] distinct full-pair frames required to resume
LANE_RESUME_SINGLE_FRAMES = 8  # [JSON] distinct one-sided frames required to resume
# Give the MCU encoder-based direct-start controller a useful initial PWM floor
# after a confirmed recovery; firmware still performs its own stall check.
LANE_STARTUP_MIN_SPEED = 80  # [JSON] initial PWM floor after confirmed lane recovery
# Opt-in encoder-distance recovery after a previously observed lane is lost.
# Enabling requires ODOM1-capable Arduino firmware and a mode restart.
LANE_LOSS_PULSE_RECOVERY_ENABLED = False
LANE_LOSS_RECOVERY_PULSES = 20
LANE_LOSS_RECOVERY_SPEED = 80
LANE_LOSS_RECOVERY_NO_PROGRESS_TIMEOUT_S = 3.0
LANE_LOSS_RECOVERY_MAX_DURATION_S = 30.0
SERIAL_TELEMETRY_BUFFER_SIZE = 100
READ_ARDUINO_OUTPUT = False

# Raspberry Pi -> Arduino liveness protection.
HOST_HEARTBEAT_INTERVAL = 0.1

# In-memory command trace used by the future route-recovery coordinator.
MOTION_HISTORY_MAX_PULSES = 200
MOTION_HISTORY_MAX_EVENTS = 128

# PID timing protection
PID_MIN_DT = 0.001  # [JSON] minimum accepted PID sample interval in seconds
PID_MAX_DT = 0.2  # [JSON] maximum accepted PID sample interval in seconds
PID_DERIVATIVE_FILTER = 0.25  # [JSON] derivative smoothing factor, from 0 to 1

# Control-loop target period (seconds)
CONTROL_PERIOD = 0.01
# Legacy delay retained for maneuver timing
DELAY = 0.005

# show fps
SHOW_FPS = False

# PID parameters — editable in Stream and persisted in the mode JSON.
USE_PID = True  # [JSON] enable or bypass PID steering correction
KP = 0.38  # [JSON] proportional gain
KI = 0  # [JSON] integral gain
KD = 0.01  # [JSON] derivative gain
KT = 0.01  # [JSON] nominal PID sample period in seconds
OUTPUT_LIMITS = (-80, 80)  # [JSON] lower and upper steering-correction limits
AUTO_UPDATE_KP = False  # [JSON] legacy option; not consumed by the current PID controller

# lane detection method
OLD_METHOD = False

# ---------------------------------------------------------------------------
# BLSF beta lane detector (City mode only)
# The normal City detector remains the default. Enable with:
#   python main.py --mode city --city-lane-detector blsf-beta
# This experimental detector reuses the BEV_* settings above.
CITY_LANE_DETECTOR = "default"  # "default" or "blsf-beta"
BLSF_RANDOM_SEED = 42
BLSF_MIN_SEGMENT_LENGTH = 17
BLSF_ANGLE_LIMIT_DEG = 35
BLSF_STRAIGHT_BAND_DEG = 5
BLSF_MIN_ANGLE_VOTE = 20
BLSF_MEDIAN_KERNEL = 9
BLSF_LOCAL_THRESHOLD = 15
BLSF_NUM_WINDOWS = 9
BLSF_WINDOW_WIDTH_FACTOR = 0.40
BLSF_RANSAC_ITERATIONS = 80
BLSF_RANSAC_INLIER_THRESHOLD = 6.0
BLSF_MIN_FIT_POINTS = 12
BLSF_DEFAULT_LANE_WIDTH = 0.40
BLSF_FALLBACK_HALF_LANE_WIDTH = 0.20
BLSF_STEERING_KP = 0.45
BLSF_STEERING_SMOOTHING = 0.70
BLSF_NO_LANE_STEERING = 150

# crosswalk detection method
CW_OLD_METHOD = True  # [JSON] use legacy LSD detector; false selects Canny + Hough

# Roi Resizable
ROI_RESIZABLE = False

# --- BEV (Bird's Eye View) Config ---
USE_BEV = True  # [JSON] enable the bird's-eye-view perspective transform

BEV_SRC_TL_X = 0.35  # [JSON] source top-left BEV corner X; normalized by frame width
BEV_SRC_TL_Y = 0.60  # [JSON] source top-left BEV corner Y; normalized by frame height
BEV_SRC_TR_X = 0.65  # [JSON] source top-right BEV corner X; normalized by frame width
BEV_SRC_TR_Y = 0.60  # [JSON] source top-right BEV corner Y; normalized by frame height
BEV_SRC_BR_X = 1.00  # [JSON] source bottom-right BEV corner X; normalized by frame width
BEV_SRC_BR_Y = 1.00  # [JSON] source bottom-right BEV corner Y; normalized by frame height
BEV_SRC_BL_X = 0.00  # [JSON] source bottom-left BEV corner X; normalized by frame width
BEV_SRC_BL_Y = 1.00  # [JSON] source bottom-left BEV corner Y; normalized by frame height

# Detect Object
DETECT_OBJECT = False

# Traffic sign detector method
SIGN_DETECTOR_METHOD = "yolo"  # "yolo" or "svm"
# SVM-only confirmation across multiple frames. Disabled by default; YOLO ignores it.
SVM_TEMPORAL_TRACKING_ENABLED = False  # [JSON] opt-in 2-of-3 temporal sign confirmation
# Limit in-process ONNX threads so sign inference does not starve lane perception.
YOLO_INTRA_OP_THREADS = 1  # [JSON] CPU threads used by the threaded YOLO detector (1..16)

OUTPUT_DIR = "output"
MIN_FREE_DISK_MB = 256
# Safe by default: expose the dashboard on the local machine only.
# For LAN access, explicitly set --stream-host 0.0.0.0 and configure
# STREAM_USERNAME and STREAM_PASSWORD before starting the dashboard.
STREAM_HOST = "127.0.0.1"
STREAM_PORT = 5000
# Controls are enabled for the interactive dashboard; use --stream-read-only
# on networks where other devices must not change runtime settings.
STREAM_ALLOW_CONTROL = True
SHUTDOWN_EVENT = None
PERFORMANCE = False

SIGN_RESULT_MAX_AGE = 0.75

# Optional City-only traffic-light gate; activation is explicit CLI opt-in.
TRAFFIC_LIGHTS_ENABLED = False
TRAFFIC_LIGHT_WAIT_BEFORE_CHECK = False
TL_RED_HSV_RANGES = (((0,100,100),(10,255,255)), ((170,100,100),(180,255,255)))
TL_GREEN_HSV_RANGES = (((40,50,50),(90,255,255)),)
TL_MIN_SATURATION = 50
TL_MIN_VALUE = 50
TL_MIN_CONTOUR_AREA = 5.0
TL_MIN_ACTIVE_BRIGHTNESS = 180
TL_CONFIRMATION_WINDOW = 10
TL_CONFIRMATION_GREEN_REQUIRED = 8
