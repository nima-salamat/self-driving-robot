# Dataset Collection, Model Training and Calibration

## Keep datasets separate

The project separates the canonical sign training dataset, browser-labelled sign crops, diagnostic full-frame captures and calibration material.

| Data | Location |
|---|---|
| Canonical sign training dataset | \`python/train_sign_detector/dataset/\` |
| Browser-labelled sign crops | \`python/train_sign_detector/collected_dataset/\` |
| Legacy full-frame collector output | \`python/train_sign_detector/collected_dataset/\` (unmarked PNGs, excluded from classifier training) |
| Dataset Connector capture storage | \`python/assets/dataset_connector/\` |
| Exported Connector archive | \`dataset.zip\` downloaded through the Connector UI |
| Camera calibration artifact | Configured by the active profile's \`CAMERA_CALIBRATION_FILE\` |

Do not let a collector or experiment overwrite the canonical training data. Back up a dataset before changing labels, directory organization or training splits.

## Traffic-sign browser workspace

The browser workspace provides a live camera view and a crop-selection canvas. Draw a rectangle around a sign, choose its class, then add capture context before saving. The save request carries the exact displayed frame sequence so the crop is taken from the frame that was selected rather than a later camera frame.

Launch it from the repository's \`python/\` directory:

\`\`\`bash
cd python
python -m train_sign_detector.workspace --host 127.0.0.1 --port 5052 --camera-mode picam --fps 20
\`\`\`

Open [http://127.0.0.1:5052](http://127.0.0.1:5052). For a USB camera, use \`--camera-mode webcam --camera-index 0\`; \`--width\`, \`--height\` and \`--fps\` can be used to tune capture. \`--dataset\` changes the output directory.

The capture form stores the class ID, optional crop padding, technique tag (natural, hard negative, far range, motion blur, partial occlusion or oblique view), lighting, view angle and note in a JSON sidecar. The gallery can browse all samples or individual class folders in Folders, Large, Details and List views, with search, pagination, preview and delete. In Large, List and Details views, use the selection checkboxes or Ctrl/Cmd-click to toggle individual samples; Shift-click selects a contiguous range. **Select all matching** and Ctrl+A select all results matching the current folder and search, including results on other pages. **Review move list** opens a destination-class picker and a preview queue showing every selected crop before the operation. Moving keeps the original image bytes, relocates the file into the destination class folder, gives it a destination-class filename, and updates `label_id`, `label` and `filename` in its JSON sidecar while preserving capture notes and other metadata. Legacy full-frame files remain excluded from classifier training after a move. Samples already in the chosen destination are left unchanged. The move is validated as a batch and blocked while training is running. **Review delete list** opens a confirmation queue with each selected crop's thumbnail, filename, class and size; remove any unwanted entry before confirming. Bulk deletion removes the image and its JSON metadata sidecar. Use **Dataset Home** to return from a class folder to the dataset root.
 
The same page also includes:
 
- **Train SVM**: starts training in a background worker, so the camera page remains responsive. The status panel reports the training result and held-out accuracy. The trainer requires at least two classes and at least three unique images per class for its stratified evaluation.
- **Directional rotation augmentation**: an optional checkbox synthesizes turn-arrow classes from existing crops during training. STRAIGHT crops rotate 90° clockwise into TURN RIGHT and 90° counterclockwise into TURN LEFT; TURN LEFT and TURN RIGHT crops rotate 180° into the opposite turn class. The generated crops are labelled with their destination class and are never written into the collected dataset. Enable this only for crops where rotating the entire sign is semantically valid; leave it off for symbols or text that must remain upright.
- **Test Mode**: runs the loaded production traffic-sign detector against the same camera stream and displays the annotated live frame, including detected class boxes, the detection count and processing FPS. Stop Test Mode to return to the raw camera image and resume crop selection.
 
The test preview reuses the already-open camera producer; it does not open a second camera device. It uses the detector's colour-proposal and HOG/HSV classification pipeline, so it tests the same detection path used by the runtime. Test Mode also shows candidate diagnostics: raw SVM label, accepted/rejected state, nearest training class, class-envelope distance/limit and proposal geometry. Green boxes are accepted detections; amber boxes are rejected candidates. A reviewed candidate can be saved using Save as ERROR; this stores the exact candidate crop as a class-0 hard negative with its source frame/session and prediction/rejection metadata. Do not save an actual traffic sign as ERROR.

Newly trained SVMs include an open-set rejection sidecar named svm_model.xml.rejection.npz. The gate compares a candidate's HOG/HSV feature vector with class-conditional nearest neighbours from the labelled dataset. A candidate is rejected when its nearest class disagrees with the SVM or its distance is outside that class's calibrated envelope. The displayed distance ratio is a novelty diagnostic, not a probability or confidence score. Older models without this sidecar remain loadable for compatibility, but Test Mode reports that rejection is unavailable until the SVM is retrained.

The validation split keeps captures from the same workspace session and source frame together. SVM hyperparameters are selected from original training captures before lighting or directional augmentation is applied, preventing transformed copies of one crop from leaking into separate tuning folds. Directional variants are produced only from the training partition; the open-set rejection calibrator also receives the generated directional examples so runtime decisions can accept those synthetic classes. Legacy samples without session/frame metadata cannot be grouped retrospectively.
Images are written as colour PNG crops into numeric class folders, compatible with the trainer's directory-label contract:

| ID | Class |
|---:|---|
| 0 | ERROR (background / hard negative) |
| 1 | STOP |
| 2 | TURN RIGHT |
| 3 | TURN LEFT |
| 4 | STRAIGHT |
| 5 | PARK |

The browser workspace binds to loopback by default, but remote binding is allowed directly. For example, to listen on every network interface:

```bash
python -m train_sign_detector.workspace --host 0.0.0.0 --port 5052 --camera-mode picam --fps 30
```

**Security:** this service has no built-in authentication or TLS. Any client that can reach the port can view the camera, add/delete/move dataset samples and start training. Use this only on a trusted network and restrict port 5052 with your firewall; do not expose it directly to the public internet. Same-origin checks remain enabled for browser state-changing requests.

## Legacy full-frame collector

The older OpenCV-window collector remains available for diagnostic full-frame capture:

\`\`\`bash
python python/train_sign_detector/dataset_collector.py --mode race
\`\`\`

It continues to write to \`python/train_sign_detector/collected_dataset/\` for backward compatibility. These images are complete camera frames, not labelled crops, and have no \`sample_type=traffic_sign_crop\` sidecar, so the browser-crop training loader deliberately skips them. Use the browser workspace for classifier samples.

## Train or evaluate from collected sign crops

Pass the browser workspace directory explicitly when training:

\`\`\`bash
python python/train_sign_detector/main.py --train --dataset python/train_sign_detector/collected_dataset --file_name video.mp4
\`\`\`

The loader requires the browser workspace's \`sample_type=traffic_sign_crop\` metadata for this specific directory, so legacy full frames cannot silently enter the classifier dataset. Exact duplicate image content is ignored; the same image assigned to two different class folders is rejected. Training performs a deterministic, capture-frame-grouped stratified holdout evaluation, then refits the deployed SVM on all eligible samples. It writes feature/model metadata and a JSON report beside the model in \`python/assets/\`.

The runtime SVM detector uses the same feature-extraction function and feature-version metadata as the trainer. Training applies deterministic dark/bright gamma variants (0.72 and 1.38) to the training partition only; the optional directional-rotation setting follows the same train-only rule. Held-out evaluation samples remain unaugmented, avoiding transformed copies leaking between train and test. Unversioned checked-in Random Trees assets retain the legacy feature contract until a new SVM is explicitly trained. OpenCV multi-class SVM scores are not calibrated probabilities. The runtime keeps confidence unset and exposes the separate open-set novelty distance/threshold as a diagnostic instead.

## Dataset Connector web workspace

Launch from the repository's \`python/\` directory:

\`\`\`bash
cd python
python -m dataset_connector --host 127.0.0.1 --port 5051 --camera-mode picam --fps 30
\`\`\`

The Connector provides a live camera view, responsive image gallery, capture/preview/delete/clear operations and a downloadable ZIP. A validated \`camera_calibration.npz\` file can be used for calibrated preview, but applying calibration to the preview does not overwrite the captured source images.

The service has no built-in authentication or TLS. Non-loopback binding is refused by default. For a trusted, isolated LAN only, explicitly acknowledge the exposure:

\`\`\`bash
DATASET_CONNECTOR_ALLOW_UNAUTHENTICATED_REMOTE=1 python -m dataset_connector --host 0.0.0.0 --port 5051 --camera-mode picam --fps 30
\`\`\`

Prefer an SSH tunnel, which keeps the service bound to loopback. A reverse proxy must add authentication and be configured to pass the original scheme and host through a trusted WSGI proxy boundary before browser writes are enabled; this project does not trust forwarded headers by default. The opt-in itself adds no authentication or encryption; restrict direct LAN access with a firewall.

## Camera calibration

The calibration package lives under \`python/calibration/\`. It includes image capture, solving and an optional camera-calibration web service. The calibration artifact's exact path is a configurable value; check the selected mode's \`CAMERA_CALIBRATION_FILE\` rather than assuming every checkout uses the same asset location.

The calibration Stream can be launched from the \`python/\` directory:

\`\`\`bash
cd python
python -m calibration.stream --host 127.0.0.1
\`\`\`

The service can capture/clear images, change camera FPS and start calibration. It has no built-in authentication or TLS. Non-loopback binding is refused by default. For a trusted, isolated LAN only, explicitly acknowledge the exposure:

\`\`\`bash
CALIBRATION_STREAM_ALLOW_UNAUTHENTICATED_REMOTE=1 python -m calibration.stream --host 0.0.0.0
\`\`\`

Prefer an SSH tunnel, which keeps the service bound to loopback. A reverse proxy must add authentication and pass the original scheme and host through a trusted WSGI proxy boundary before browser writes are enabled; forwarded headers are not trusted by default. The opt-in itself adds no authentication or encryption; restrict direct LAN access with a firewall.

Calibration workflow:

1. Capture checkerboard images covering the expected operating field of view, distance and tilt.
2. Run the calibration solver and inspect its reported result.
3. Save the artifact at a controlled location and update the active mode config if necessary.
4. Enable the calibration option and check the live undistorted frame.
5. Validate lane ROIs/BEV against the calibrated image; calibration can change apparent geometry and may require retuning.
6. Keep the original captures and artifact so changes can be reproduced.

## Offline lane tuning

Use the Tkinter lane tuning tool with saved PNGs; it does not open the camera or connect to Arduino:

\`\`\`bash
cd python
python tools/lane_tuning_gui.py
\`\`\`

The tool can inspect the original frame, raw Hough candidates, selected lane candidates and edge maps. It exposes threshold/Hough settings, blur/preprocessing, morphology, BEV transform, lane ROI geometry and trapezoid widths. **Save preset to mode JSON** merges values into \`race.json\` or \`city.json\` and creates a sibling \`.bak\` backup first.

The input PNG is resized to configured runtime dimensions by default. Turn that option off to inspect original dimensions. After saving a preset, inspect the diff and validate on more than one frame before a physical run.


## Stream sign-detection thresholds

The Stream Settings panel exposes separate thresholds for the active sign model in both City and Race modes:

- `YOLO_CONFIDENCE_THRESHOLD` (0.00–1.00, default `0.20`) is YOLO's minimum class-confidence score. Increasing it filters more low-score detections.
- `SVM_REJECTION_THRESHOLD` (0.25–2.00, default `1.00`) scales the calibrated SVM open-set distance envelope. `1.00` uses the learned per-class boundary; lower values are stricter, while higher values are more permissive. It is not a probability score and has an effect only when the loaded SVM model has valid open-set calibration.

Both values are stored in the mode profile (`city.json` or `race.json`) and are read when each sign-inference request is submitted, so changing them takes effect on subsequent frames without restarting the detector. In Race STOP monitoring, YOLO must satisfy both the global YOLO threshold and the Race STOP threshold; SVM relies on its calibrated open-set acceptance instead of a nonexistent confidence probability.
