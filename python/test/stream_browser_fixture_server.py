"""Hardware-free local server for the Stream browser smoke test."""
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from flask import render_template, request

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

# These credentials must remain empty in the isolated, localhost-only fixture.
os.environ["STREAM_USERNAME"] = ""
os.environ["STREAM_PASSWORD"] = ""

import stream
from stream import WebStreamer


def main():
    port = int(os.environ.get("STREAM_BROWSER_TEST_PORT", "41982"))
    tmp = tempfile.TemporaryDirectory(prefix="stream-browser-test-")
    stream.BASE_DIR = tmp.name
    output_dir = str(Path(tmp.name) / "output")
    os.makedirs(output_dir, exist_ok=True)
    config = SimpleNamespace(
        MODE="city",
        STREAM=True,
        STREAM_ALLOW_CONTROL=True,
        STREAM_HOST="127.0.0.1",
        STREAM_PORT=port,
        RECORD_VIDEO=False,
        OUTPUT_DIR=output_dir,
        USE_BEV=False,
        USE_ML_LANE_DETECTOR=False,
        CITY_LANE_DETECTOR="default",
        RUN_LVL="STOP",
        WITHOUT_ARDUINO=True,
        SEND_AUTOMATIC_ARDUINO_COMMANDS=False,
        debug_frames_list=[np.zeros((240, 320, 3), dtype=np.uint8)],
        stream_frame_seq=1,
    )
    streamer = WebStreamer(config)
    app = streamer.app

    @app.get("/__test/stream")
    def stream_mode_fixture():
        mode = request.args.get("mode", "city").strip().lower()
        if mode not in ("city", "race"):
            return "Unsupported mode", 400
        previous_mode = config.MODE
        try:
            config.MODE = mode
            return streamer.index()
        finally:
            config.MODE = previous_mode

    @app.get("/__test/simulator-editor")
    def simulator_editor_fixture():
        backend = request.args.get("backend", "avis")
        if backend not in ("avis", "carla"):
            return "Unsupported simulator backend", 400
        profile = request.args.get("profile", "city")
        if profile not in ("city", "race"):
            return "Unsupported simulator profile", 400
        caps = {
            "simulator_backend": backend,
            "vision_profile": profile,
            "supports_lane_roi": True,
            "supports_lidar": backend == "carla",
            "supports_range_sensors": True,
        }
        return render_template(
            "simulator_editor.html", mode=profile, caps=caps, auth_enabled=False
        )
    print(f"STREAM_BROWSER_TEST_READY:{port}", flush=True)
    try:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)
    finally:
        tmp.cleanup()

if __name__ == "__main__":
    main()
