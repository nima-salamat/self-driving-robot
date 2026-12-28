# Stream frontend source layout

The Stream UI is split by responsibility while preserving the runtime contracts used by the dashboard and simulator editor.

## Main Stream dashboard

- `templates/stream.html` is the document shell. It includes the SVG sprite once, then `partials/_workspace.html` composes separate header, camera/canvas and settings-dock partials; each right-dock panel is further isolated under `partials/panels/`.
- `templates/stream/partials/_icons.html` owns the shared SVG symbol sprite and the Jinja `icon()` macro. Import the macro into a template partial rather than copying SVG path markup into each control. Keep icons decorative; controls still need their own accessible text or label.
- `templates/stream/js/` contains focused workspace, modal, PID, maneuver, settings-search, shortcut and command-palette fragments for the Extensions IIFE. These are Jinja partials, not standalone browser scripts: preserve their include order and single shared IIFE in `_scripts.html`.
- `static/stream-ui.js` loads before the dashboard runtime and exposes `window.StreamUI`: a reusable dialog stack with focus restoration, keyboard focus containment and Escape/backdrop handling, plus toast and async confirmation helpers. Existing Stream functions should call these shared helpers rather than adding new one-off popup implementations.
- `static/css/stream-ui.css` is the shared visual layer for SVG sizing, City/Race identity, toasts, dialogs and focus-visible states. Page-specific layout remains in the other ordered stylesheets.
- `static/stream.css` is the compatibility stylesheet manifest. It imports the ordered layers from `static/css/`.
- `static/css/stream-responsive-panels.css` owns tablet/mobile drawer behavior, touch sizing, settings-center navigation and shared panel/dialog refinements; keep these rules out of the core component styles.
- `static/css/stream-quick-tools.css` owns the left quick-tool rail, its fixed hit targets, and the short-viewport layout that keeps the Event Console from covering the final tool button.
- `static/css/stream-mobile-overlays.css` owns the Event Console tools popup, pinned mobile header actions and responsive styling for the custom safety confirmation dialog.
- `static/css/stream-design-system.css` is the final visual layer for workspace panels, editor settings forms, stream performance controls and shared responsive surfaces.
- Stream display FPS is a per-workspace browser request interval stored in the workspace file; JPEG quality is a per-mode display preference stored under `stream.jpeg_quality` in `<mode>_ui.json`. Neither setting changes the camera sensor FPS or robot motion-control configuration.
- The Stream settings drawer breakpoint is shared by `static/stream-runtime.js` and `templates/stream/js/_docks.js`; update both when the tablet breakpoint changes.
- The global dashboard runtime is loaded in order: state helpers, core, camera loop, overlays, controls, and runtime. These are classic scripts and intentionally share the page's global lexical environment; do not add `async` or `type="module"` without migrating those contracts first. `stream-ui.js` is loaded before them.
- `stream-auth.js` centralizes the optional 401-to-login redirect. `stream-workbench.js` remains the final dashboard enhancement layer.

## Simulator workbench

- `templates/simulator_editor.html` is the shell. Its semantic HTML is in `templates/simulator/partials/`.
- Simulator JavaScript fragments live in `templates/simulator/js/` and are included inside one IIFE so AVIS and CARLA helpers retain their shared lexical state.
- Shared simulator styling is in `static/css/simulator-base.css`; backend-specific styling is loaded from `simulator-avis.css` or `simulator-carla.css`.
- `static/css/simulator-responsive.css` provides the shared tablet/mobile settings drawer and camera-studio layout for both backends. `templates/simulator/js/_responsive_layout.js` owns the drawer state and keyboard behavior inside the simulator IIFE.
- The standalone login page uses `static/css/stream-login-responsive.css` so viewport-safe-area and touch-target rules stay separate from its base presentation.
- CARLA scene and camera-placement JavaScript is included only for the CARLA backend. The document also exposes backend/profile classes (`simulator-editor--avis`, `simulator-editor--carla`, `simulator-profile--city`, `simulator-profile--race`) for future focused customization.

## Verification

Run the browser smoke test and state helper tests with:

```bash
node --test python/test/test_stream_state.test.js
node python/test/test_stream_browser.test.js
```

The dedicated Stream UI design-system smoke test and the broader Stream/simulator smoke test are configured to run even when the separate hardware-free Python unit suite has known failures, so UI regressions remain independently visible. The Python test workflow also compiles all Python modules and checks all static JavaScript files.

## Python Stream modules

- `workspace_api.py` owns layout and workspace-profile persistence separately from runtime configuration snapshots and validation.
