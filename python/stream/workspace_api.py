"""Stream workspace layout and profile persistence endpoints."""
import sys as _sys

# Workspace persistence is separate from configuration snapshots and validation.
_stream_module = _sys.modules[__package__]
for _global_name, _global_value in vars(_stream_module).items():
    if not _global_name.startswith('__'):
        globals()[_global_name] = _global_value


class StreamWorkspaceMixin:
    def _workspace_default(self):
        return {"version": 2, "workspace": {}, "profiles": {}}

    def _sanitize_workspace(self, workspace):
        if not isinstance(workspace, dict):
            raise ValueError("workspace must be a JSON object")
        if len(json.dumps(workspace, ensure_ascii=False)) > 250000:
            raise ValueError("workspace data exceeds 250 KB")
        schema_version = workspace.get("schemaVersion", 1)
        if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version not in {1, 2}:
            raise ValueError(f"unsupported workspace schemaVersion: {schema_version!r}")
        # v1 workspaces are migrated through the same normalizer below. Older
        # visual-only ROI tools/shapes are already converted/removed there.
        clean = {"schemaVersion": 2}
        view = workspace.get("view", {})
        if not isinstance(view, dict):
            raise ValueError("view must be an object")
        clean_view = {}
        for key, minimum, maximum in (("zoom", 0.3, 4.0), ("panX", -100000.0, 100000.0), ("panY", -100000.0, 100000.0), ("rightPaneWidth", 250.0, 700.0)):
            if key in view:
                value = view[key]
                if isinstance(value, bool):
                    raise ValueError(f"view.{key} must be numeric")
                value = float(value)
                if not math.isfinite(value) or not minimum <= value <= maximum:
                    raise ValueError(f"view.{key} is out of range")
                clean_view[key] = value
        for key in ("grid", "snap", "crosshair", "showRuler", "overlays", "viewLocked"):
            if key in view:
                if not isinstance(view[key], bool):
                    raise ValueError(f"view.{key} must be boolean")
                clean_view[key] = view[key]
        if "crosshairPoint" in view:
            point = view["crosshairPoint"]
            if point is None:
                clean_view["crosshairPoint"] = None
            elif not isinstance(point, dict) or point.get("space") not in {"image", "canvas"}:
                raise ValueError("view.crosshairPoint must use image or canvas coordinates")
            else:
                space = point["space"]
                clean_point = {"space": space}
                minimum, maximum = (-1000000.0, 1000000.0) if space == "image" else (0.0, 1.0)
                for axis in ("u", "v"):
                    if isinstance(point.get(axis), bool):
                        raise ValueError(f"view.crosshairPoint.{axis} must be numeric")
                    try:
                        coordinate = float(point.get(axis))
                    except (TypeError, ValueError):
                        raise ValueError(f"view.crosshairPoint.{axis} must be numeric") from None
                    if not math.isfinite(coordinate) or not minimum <= coordinate <= maximum:
                        raise ValueError(f"view.crosshairPoint.{axis} is out of range for {space} coordinates")
                    clean_point[axis] = coordinate
                clean_view["crosshairPoint"] = clean_point
        if "gridMode" in view:
            if view["gridMode"] not in {"off", "grid", "dots"}:
                raise ValueError("view.gridMode must be off, grid, or dots")
            clean_view["gridMode"] = view["gridMode"]
        if "gridStyle" in view:
            if view["gridStyle"] not in {"grid", "dots"}:
                raise ValueError("view.gridStyle must be grid or dots")
            clean_view["gridStyle"] = view["gridStyle"]
        for key, minimum, maximum in (("gridSpacing", 0.025, 0.25), ("gridOpacity", 0.05, 1.0), ("gridThickness", 0.5, 3.0), ("gridDotSize", 1.0, 6.0), ("keyboardNudgePx", 1.0, 100.0), ("streamFps", 1.0, 8.3), ("mmPerSourcePixel", 0.0, 10000.0)):
            if key in view:
                if isinstance(view[key], bool):
                    raise ValueError(f"view.{key} must be numeric")
                value = float(view[key])
                if not math.isfinite(value) or not minimum <= value <= maximum:
                    raise ValueError(f"view.{key} is out of range")
                clean_view[key] = value
        if "gridColor" in view:
            color = view["gridColor"]
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError("view.gridColor must be a six-digit hex color")
            clean_view["gridColor"] = color.lower()
        if "tool" in view:
            tool = view["tool"]
            if tool in {"roi", "roi_rect", "roi_trapezoid"}:
                # Older workspaces persisted visual-only custom ROI drawing tools.
                clean_view["tool"] = "select"
            elif tool in {"select", "pan", "annotate", "ruler"}:
                clean_view["tool"] = tool
            else:
                raise ValueError("view.tool is invalid")
        clean["view"] = clean_view
        appearance = workspace.get("roiAppearance", {})
        if not isinstance(appearance, dict):
            raise ValueError("roiAppearance must be an object")
        clean_appearance = {}
        for key, minimum, maximum in (("labelFontSize", 6.0, 32.0), ("outlineThickness", 0.5, 6.0), ("handleSize", 4.0, 24.0)):
            if key in appearance:
                if isinstance(appearance[key], bool):
                    raise ValueError(f"roiAppearance.{key} must be numeric")
                value = float(appearance[key])
                if not math.isfinite(value) or not minimum <= value <= maximum:
                    raise ValueError(f"roiAppearance.{key} is out of range")
                clean_appearance[key] = value
        if "labelFontWeight" in appearance:
            weight = str(appearance["labelFontWeight"])
            if weight not in {"400", "500", "600", "700"}:
                raise ValueError("roiAppearance.labelFontWeight is invalid")
            clean_appearance["labelFontWeight"] = weight
        clean["roiAppearance"] = clean_appearance
        panels = workspace.get("panels", {})
        if not isinstance(panels, dict):
            raise ValueError("panels must be an object")
        clean_panels = {}
        for key, value in panels.items():
            if not isinstance(key, str) or not key.strip() or len(key) > 80:
                raise ValueError("panel keys must be non-empty strings of at most 80 characters")
            if not isinstance(value, bool):
                raise ValueError(f"panels.{key} must be boolean")
            clean_panels[key] = value
        clean["panels"] = clean_panels
        layers = workspace.get("layers", {})
        if not isinstance(layers, dict):
            raise ValueError("layers must be an object")
        clean_layers = {}
        for key, layer in layers.items():
            if key not in {"RL", "LL", "CW", "ST", "OBJ", "BEV", "ANNOTATIONS", "GRID"} or not isinstance(layer, dict):
                continue
            entry = {}
            if "visible" in layer:
                if not isinstance(layer["visible"], bool):
                    raise ValueError(f"layers.{key}.visible must be boolean")
                entry["visible"] = layer["visible"]
            if "opacity" in layer:
                if isinstance(layer["opacity"], bool):
                    raise ValueError(f"layers.{key}.opacity must be numeric")
                val = float(layer["opacity"])
                if not math.isfinite(val) or not 0 <= val <= 1:
                    raise ValueError(f"layers.{key}.opacity must be between 0 and 1")
                entry["opacity"] = val
            clean_layers[key] = entry
        clean["layers"] = clean_layers
        annotations = workspace.get("annotations", [])
        if not isinstance(annotations, list) or len(annotations) > 250:
            raise ValueError("annotations must be a list of at most 250 items")
        clean_annotations = []
        for item in annotations:
            if isinstance(item, dict) and item.get("kind") in {"roi", "roi_rect", "roi_trapezoid"}:
                # Migrate old preview-only shapes out of saved workspaces.
                continue
            if not isinstance(item, dict) or item.get("kind") not in {"marker", "note", "ruler"}:
                raise ValueError("annotation has an unsupported kind")
            space = item.get("space", "image")
            if space not in {"image", "canvas"}:
                raise ValueError("annotation space must be image or canvas")
            entry = {"kind": item["kind"]}
            if "space" in item:
                entry["space"] = space
            minimum, maximum = (-1000000.0, 1000000.0) if "space" in item and space == "image" else (0.0, 1.0)
            for key in ("u", "v", "u2", "v2"):
                if key in item:
                    if isinstance(item[key], bool):
                        raise ValueError("annotation coordinates must be numeric")
                    val = float(item[key])
                    if not math.isfinite(val) or not minimum <= val <= maximum:
                        raise ValueError("annotation coordinates are out of range for " + space + " coordinates")
                    entry[key] = val
            if "distancePx" in item:
                if isinstance(item["distancePx"], bool):
                    raise ValueError("annotation distance must be numeric")
                distance = float(item["distancePx"])
                if not math.isfinite(distance) or not 0 <= distance <= 1000000000:
                    raise ValueError("annotation distance is out of range")
                entry["distancePx"] = distance
            if "label" in item:
                entry["label"] = str(item["label"])[:80]
            if "color" in item and isinstance(item["color"], str) and re.fullmatch(r"#[0-9a-fA-F]{6}", item["color"]):
                entry["color"] = item["color"].lower()
            clean_annotations.append(entry)
        clean["annotations"] = clean_annotations
        return clean

    def workspace_api(self):
        # Serialize the complete read/validate/modify/write transaction. Atomic
        # replacement alone is insufficient: two concurrent saves could both
        # read the same old file and silently drop one another's updates.
        filename = self._state_filename("workspace")
        with _state_file_lock(filename):
            return self._workspace_api_locked(filename)

    def _workspace_api_locked(self, filename):
        data = self._read_json_file(filename, self._workspace_default())
        if not isinstance(data, dict):
            data = self._workspace_default()
        if not isinstance(data.get("profiles"), dict):
            data["profiles"] = {}
        stored_version = data.get("version", 1)
        version_supported = (
            isinstance(stored_version, int)
            and not isinstance(stored_version, bool)
            and stored_version in {1, 2}
        )
        stored_workspace = data.get("workspace", {})
        stored_workspace_schema = (
            stored_workspace.get("schemaVersion", 1)
            if isinstance(stored_workspace, dict)
            else 1
        )
        workspace_schema_supported = (
            isinstance(stored_workspace_schema, int)
            and not isinstance(stored_workspace_schema, bool)
            and stored_workspace_schema in {1, 2}
        )
        if request.method == "GET":
            migration_warning = None
            workspace = data.get("workspace", {})
            if not version_supported:
                migration_warning = (
                    f"Saved workspace file version {stored_version!r} is unsupported; "
                    "the data was left untouched and was not applied."
                )
                workspace = {}
            elif not workspace_schema_supported:
                migration_warning = (
                    f"Saved workspace schemaVersion {stored_workspace_schema!r} is unsupported; "
                    "the data was left untouched and was not applied."
                )
                workspace = {}
            elif workspace:
                try:
                    workspace = self._sanitize_workspace(workspace)
                except (TypeError, ValueError) as exc:
                    migration_warning = (
                        f"Saved workspace could not be migrated ({exc}); "
                        "the original data was left untouched and was not applied."
                    )
                    workspace = {}
            else:
                workspace = {}
            return jsonify(
                version=2,
                workspace_schema_version=2,
                workspace=workspace,
                profiles=sorted(data["profiles"].keys()),
                migration_warning=migration_warning,
            )
        if not version_supported:
            return jsonify(
                success=False,
                message=(
                    f"Unsupported workspace file version {stored_version!r}; "
                    "refusing to overwrite saved data."
                ),
            ), 409
        if not workspace_schema_supported:
            return jsonify(
                success=False,
                message=(
                    f"Unsupported saved workspace schemaVersion {stored_workspace_schema!r}; "
                    "refusing to overwrite saved data."
                ),
            ), 409
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(success=False, message="request body must be a JSON object"), 400
        action = str(body.get("action", "save_workspace"))
        if action == "save_workspace" and "workspace" not in body:
            return jsonify(success=False, message="request body must contain workspace"), 400
        try:
            if action == "save_workspace":
                data["workspace"] = self._sanitize_workspace(body["workspace"])
            elif action == "save_profile":
                name = str(body.get("name", "")).strip()
                if not name or len(name) > 48 or not re.fullmatch(r"[A-Za-z0-9 _.-]+", name):
                    raise ValueError("profile name must be 1-48 safe characters")
                data["profiles"][name] = self._sanitize_workspace(body.get("workspace", {}))
            elif action == "delete_profile":
                name = str(body.get("name", "")).strip()
                if name not in data["profiles"]:
                    return jsonify(success=False, message="profile not found"), 404
                del data["profiles"][name]
            elif action == "load_profile":
                name = str(body.get("name", "")).strip()
                if name not in data["profiles"]:
                    return jsonify(success=False, message="profile not found"), 404
                migrated = self._sanitize_workspace(data["profiles"][name])
                return jsonify(success=True, workspace=migrated, name=name, workspace_schema_version=2)
            else:
                return jsonify(success=False, message="unsupported workspace action"), 400
            data["version"] = 2
            self._write_json_atomic(filename, data)
            return jsonify(
                success=True,
                version=2,
                workspace_schema_version=2,
                workspace=data.get("workspace", {}),
                profiles=sorted(data["profiles"].keys()),
            )
        except (TypeError, ValueError) as exc:
            return jsonify(success=False, message=str(exc)), 400
        except Exception:
            logger.exception("Failed to persist dashboard workspace")
            return jsonify(success=False, message="workspace save failed"), 500


def register_workspace_routes(app, streamer):
    """Register workspace layout/profile persistence routes."""
    app.add_url_rule("/api/workspace", "workspace_api", streamer.workspace_api, methods=["GET","POST"])
