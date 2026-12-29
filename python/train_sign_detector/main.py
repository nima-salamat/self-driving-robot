"""Train the sign classifier and replay it through the production detector."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np


PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

from train_sign_detector.classification import train_and_evaluate
from traffic_sign_detector.svm_detector import TrafficSignDetector


PACKAGE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = PACKAGE_DIR / "output"


def process_video(args):
    dataset_path = (
        args.dataset if args.dataset is not None else PACKAGE_DIR / "dataset"
    )
    model = train_and_evaluate(
        retrain=args.train,
        dataset_path=dataset_path,
    )
    if model is None:
        print("[ERROR] No compatible traffic-sign model is available.")
        return 2

    detector = TrafficSignDetector()
    if detector.model is None:
        print("[ERROR] Runtime detector could not load the trained model.")
        return 2

    capture = cv2.VideoCapture(args.file_name)
    if not capture.isOpened():
        print(f"[ERROR] Could not open video source: {args.file_name}")
        capture.release()
        return 2

    fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    if not np.isfinite(fps) or fps <= 0.0:
        fps = 30.0

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_video = OUTPUT_DIR / "output.avi"
    output_text = OUTPUT_DIR / "Output.txt"
    writer = None
    frame_index = 0
    current_sign = None
    events = []

    print(
        f"[INFO] Running {detector.model_type or 'unknown'} detector "
        f"with feature contract {detector.feature_version}..."
    )

    try:
        with output_text.open("w", encoding="utf-8") as report:
            while True:
                success, frame = capture.read()
                if not success:
                    break
                if frame is None or frame.size == 0:
                    continue

                frame = cv2.resize(
                    frame,
                    (args.width, args.height),
                    interpolation=cv2.INTER_AREA,
                )
                debug_frame = frame.copy()
                result = detector.process_frame(frame, debug_frame=debug_frame)

                detections = result.get("detections") or []
                primary = result.get("coordinate")
                sign_type = int(result.get("sign_type", -1))
                if sign_type > 0 and primary is not None:
                    if sign_type != current_sign:
                        (x1, y1), (x2, y2) = primary
                        events.append(
                            [frame_index, sign_type, x1, y1, x2, y2]
                        )
                    current_sign = sign_type
                else:
                    current_sign = None

                binary = result.get("binary_mask")
                if binary is None or binary.shape[:2] != frame.shape[:2]:
                    binary = np.zeros(frame.shape[:2], dtype=np.uint8)
                binary_view = cv2.cvtColor(binary, cv2.COLOR_GRAY2BGR)
                combined = np.hstack((debug_frame, binary_view))

                if writer is None:
                    writer = cv2.VideoWriter(
                        str(output_video),
                        cv2.VideoWriter_fourcc(*"XVID"),
                        fps,
                        (combined.shape[1], combined.shape[0]),
                    )
                    if not writer.isOpened():
                        raise RuntimeError(
                            f"Could not create output video: {output_video}"
                        )

                writer.write(combined)
                cv2.imshow("Traffic Sign Detection", combined)
                frame_index += 1
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break

            report.write(f"{len(events)}\n")
            for event in events:
                report.write(" ".join(str(value) for value in event) + "\n")
    finally:
        capture.release()
        if writer is not None:
            writer.release()
        cv2.destroyAllWindows()

    print(
        f"[INFO] Processed {frame_index} frames; "
        f"recorded {len(events)} sign transitions."
    )
    print(f"[INFO] Video: {output_video}")
    print(f"[INFO] Events: {output_text}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Train and replay the shared traffic-sign detector."
    )
    parser.add_argument(
        "--file_name",
        default="video.mp4",
        help="Path to input video or camera index (use --camera for index 0).",
    )
    parser.add_argument(
        "--camera",
        action="store_true",
        help="Read from camera index 0 instead of a video file.",
    )
    parser.add_argument(
        "--train",
        action="store_true",
        help="Train a new SVM and write its metadata and evaluation report.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=None,
        help="Dataset directory; defaults to train_sign_detector/dataset.",
    )
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    args = parser.parse_args(argv)

    if args.camera:
        args.file_name = 0
    if args.width < 32 or args.height < 32:
        parser.error("--width and --height must both be at least 32 pixels")

    return process_video(args)


if __name__ == "__main__":
    raise SystemExit(main())
