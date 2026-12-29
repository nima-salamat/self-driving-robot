"""Versioned, opt-in execution topology for physical robot workers.

The config intentionally excludes controller, PID, STOP policy and serial
ownership. Those components remain owned by the mode's main thread/process.
"""
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import tempfile


RUNTIME_EXECUTION_SCHEMA_VERSION = 1
DEFAULT_RUNTIME_EXECUTION_PATH = (
    Path(__file__).resolve().parents[1] / "runtime-execution.json"
)
_VALID_CAMERA_BACKENDS = {"in-process", "process"}
_VALID_SIGN_BACKENDS = {"thread", "process"}
_MAX_SIGN_INTRA_OP_THREADS = 64


@dataclass(frozen=True)
class RuntimeExecutionConfig:
    """Immutable worker-backend selections loaded independently of mode JSON."""

    schema_version: int = RUNTIME_EXECUTION_SCHEMA_VERSION
    camera_backend: str = "in-process"
    sign_backend: str = "thread"
    sign_intra_op_threads: int = 1

    def __post_init__(self):
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != RUNTIME_EXECUTION_SCHEMA_VERSION
        ):
            raise ValueError(
                f"schema_version must be {RUNTIME_EXECUTION_SCHEMA_VERSION}"
            )
        if self.camera_backend not in _VALID_CAMERA_BACKENDS:
            raise ValueError(
                "camera_backend must be one of: in-process, process"
            )
        if self.sign_backend not in _VALID_SIGN_BACKENDS:
            raise ValueError("sign_backend must be one of: thread, process")
        if (
            isinstance(self.sign_intra_op_threads, bool)
            or not isinstance(self.sign_intra_op_threads, int)
            or not 1 <= self.sign_intra_op_threads <= _MAX_SIGN_INTRA_OP_THREADS
        ):
            raise ValueError(
                "sign_intra_op_threads must be an integer from 1 to "
                f"{_MAX_SIGN_INTRA_OP_THREADS}"
            )

    @classmethod
    def from_mapping(cls, value):
        if not isinstance(value, dict):
            raise ValueError("runtime execution config must be a JSON object")
        allowed = {
            "schema_version",
            "camera_backend",
            "sign_backend",
            "sign_intra_op_threads",
        }
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(
                "unknown runtime execution config key(s): "
                + ", ".join(sorted(str(key) for key in unknown))
            )
        if "schema_version" not in value:
            raise ValueError("runtime execution config requires schema_version")
        try:
            return cls(**value)
        except TypeError as exc:
            raise ValueError(f"invalid runtime execution config: {exc}") from None

    def to_mapping(self):
        return {
            "schema_version": self.schema_version,
            "camera_backend": self.camera_backend,
            "sign_backend": self.sign_backend,
            "sign_intra_op_threads": self.sign_intra_op_threads,
        }

    def with_cli_args(self, args):
        """Apply explicit CLI choices over the saved runtime profile."""
        camera_backend = self.camera_backend
        sign_backend = self.sign_backend

        # --process-pool is the umbrella opt-in for all supported
        # process-isolated perception workers: camera capture, sign inference,
        # and (when enabled detectors exist) the auxiliary detector pool.
        # Lane perception and actuator/control ownership intentionally remain
        # serial in the main runtime.
        if (
            bool(getattr(args, "multiprocess", False))
            or bool(getattr(args, "process_pool", False))
        ):
            camera_backend = "process"
            sign_backend = "process"
        else:
            if bool(getattr(args, "multiprocess_camera", False)):
                camera_backend = "process"

        selected_camera = getattr(args, "camera_execution", None)
        selected_sign = getattr(args, "sign_execution", None)
        if selected_camera is not None:
            camera_backend = selected_camera
        if selected_sign is not None:
            sign_backend = selected_sign

        sign_threads = getattr(args, "sign_intra_op_threads", None)
        if sign_threads is not None:
            if sign_backend != "process":
                raise ValueError(
                    "--sign-intra-op-threads requires sign_backend='process' "
                    "(select --sign-execution process, --process-pool, or --multiprocess)"
                )
            if (
                isinstance(sign_threads, bool)
                or not isinstance(sign_threads, int)
                or not 1 <= sign_threads <= _MAX_SIGN_INTRA_OP_THREADS
            ):
                raise ValueError(
                    "--sign-intra-op-threads must be an integer from 1 to "
                    f"{_MAX_SIGN_INTRA_OP_THREADS}"
                )
            threads = sign_threads
        elif sign_backend == "process" and self.sign_backend != "process":
            threads = 1
        else:
            threads = self.sign_intra_op_threads

        return replace(
            self,
            camera_backend=camera_backend,
            sign_backend=sign_backend,
            sign_intra_op_threads=threads,
        )

    def validate_for_mode(self, mode):
        normalized = str(mode or "").strip().lower()
        physical = normalized in {"city", "race"}
        if not physical and (
            self.camera_backend == "process" or self.sign_backend == "process"
        ):
            raise ValueError(
                "process camera/sign backends are currently supported only in "
                "physical city/race modes; simulator adapters remain unchanged"
            )
        return self

    def apply_to(self, config):
        """Publish the resolved topology to existing adapter selection points."""
        config.RUNTIME_EXECUTION_CONFIG = self
        config.MULTIPROCESS_CAMERA = self.camera_backend == "process"
        config.MULTIPROCESS_SIGN_DETECTOR = self.sign_backend == "process"
        config.MULTIPROCESS_SIGN_INTRA_OP_THREADS = (
            self.sign_intra_op_threads if self.sign_backend == "process" else None
        )


def load_runtime_execution_config(path=None):
    """Load the independent v1 runtime file; absence preserves safe defaults."""
    target = Path(path) if path is not None else DEFAULT_RUNTIME_EXECUTION_PATH
    if not target.exists():
        return RuntimeExecutionConfig()
    try:
        with target.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not read {target}: {exc}") from None
    return RuntimeExecutionConfig.from_mapping(payload)


def save_runtime_execution_config(config, path=None):
    """Atomically persist a validated runtime profile (never stores secrets)."""
    if not isinstance(config, RuntimeExecutionConfig):
        raise TypeError("config must be RuntimeExecutionConfig")
    target = Path(path) if path is not None else DEFAULT_RUNTIME_EXECUTION_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".runtime-execution-", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(config.to_mapping(), handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def build_execution_capabilities(
    mode,
    runtime_config=None,
    *,
    platform_name=None,
    middleware_executor="cooperative",
):
    """Return a Stream-friendly capability/health contract for the topology."""
    options = runtime_config or RuntimeExecutionConfig()
    normalized = str(mode or "").strip().lower()
    physical = normalized in {"city", "race"}
    platform_name = platform_name or os.name
    process_modes = ["process"] if physical else []

    return {
        "schema_version": 1,
        "mode": normalized,
        "platform": platform_name,
        "restart_required": True,
        "components": {
            "camera_capture": {
                "selected_backend": options.camera_backend,
                "available_backends": ["in-process", *process_modes],
                "experimental": options.camera_backend == "process",
                "restart_required": True,
                "reason": None if physical else "process backend is unavailable in simulator modes",
                "frame_transport": (
                    "shared-memory latest-frame slot"
                    if options.camera_backend == "process"
                    else "in-process frame handoff"
                ),
            },
            "sign_inference": {
                "selected_backend": options.sign_backend,
                "available_backends": ["thread", *process_modes],
                "experimental": options.sign_backend == "process",
                "restart_required": True,
                "reason": None if physical else "process backend is unavailable in simulator modes",
                "intra_op_threads": (
                    options.sign_intra_op_threads
                    if options.sign_backend == "process"
                    else None
                ),
            },
            "lane_perception": {
                "selected_backend": "thread",
                "available_backends": ["thread"],
                "configurable": False,
                "reason": "stateful latest-frame lane worker remains serial",
            },
            "middleware_executor": {
                "selected_backend": middleware_executor or "cooperative",
                "available_backends": ["cooperative", "event-wakeup"],
                "callbacks_concurrent": False,
                "reason": "event-wakeup changes dispatcher wakeup, not callback ownership",
            },
            "control": {
                "owner": "mode-main",
                "configurable": False,
                "reason": "PID, motion decisions and STOP policy stay single-owner",
            },
            "arduino_serial": {
                "owner": "mode-main",
                "configurable": False,
                "reason": "serial writes and emergency-stop sequencing stay single-owner",
            },
        },
    }


def apply_runtime_execution_cli_overrides(config, args):
    """Resolve saved topology + CLI overrides, then update legacy adapter flags."""
    base = getattr(config, "RUNTIME_EXECUTION_CONFIG", None)
    if base is None:
        base = RuntimeExecutionConfig()
    if not isinstance(base, RuntimeExecutionConfig):
        raise ValueError("RUNTIME_EXECUTION_CONFIG must be a RuntimeExecutionConfig")

    mode = str(getattr(args, "mode", getattr(config, "MODE", "city")) or "").lower()
    physical_mode = mode in {"city", "race"}
    if physical_mode:
        selected_base = base
    else:
        # A profile saved for City/Race is global to the application, but its
        # Process backends cannot be consumed by simulator adapters. Keep the
        # profile intact for the next physical run and use safe simulator
        # defaults unless the user explicitly requests an unsupported Process.
        explicit_process = (
            bool(getattr(args, "multiprocess", False))
            or bool(getattr(args, "process_pool", False))
            or bool(getattr(args, "multiprocess_camera", False))
            or getattr(args, "camera_execution", None) == "process"
            or getattr(args, "sign_execution", None) == "process"
        )
        if explicit_process:
            raise ValueError(
                "process camera/sign backends are currently supported only in "
                "physical city/race modes; simulator adapters remain unchanged"
            )
        selected_base = RuntimeExecutionConfig()

    resolved = selected_base.with_cli_args(args).validate_for_mode(mode)
    resolved.apply_to(config)
    config.RUNTIME_EXECUTION_CAPABILITIES = build_execution_capabilities(
        mode,
        resolved,
        middleware_executor=getattr(config, "MIDDLEWARE_EXECUTOR", "cooperative"),
    )
    return resolved
