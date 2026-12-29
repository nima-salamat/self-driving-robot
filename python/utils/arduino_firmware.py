"""Safe, explicit startup upload for the repository's Mega2560 firmware."""

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path


MEGA2560_FQBN = "arduino:avr:mega:cpu=atmega2560"


class ArduinoFirmwareUploadError(RuntimeError):
    """Raised when the firmware cannot be safely built or uploaded."""


def _result_text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _run_cli(cli, arguments, *, project_root, timeout, runner):
    command = [str(cli), *[str(item) for item in arguments]]
    print(f"[Arduino] $ {shlex.join(command)}", flush=True)
    try:
        completed = runner(
            command,
            cwd=str(project_root),
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        output = "\n".join(
            part for part in (_result_text(exc.stdout), _result_text(exc.stderr)) if part
        ).strip()
        detail = f" (exit code {exc.returncode})"
        if output:
            detail += f":\n{output}"
        raise ArduinoFirmwareUploadError(
            f"arduino-cli {' '.join(command[1:3])} failed{detail}"
        ) from None
    except subprocess.TimeoutExpired as exc:
        raise ArduinoFirmwareUploadError(
            f"arduino-cli {' '.join(command[1:3])} timed out after {timeout}s"
        ) from None
    except FileNotFoundError:
        raise ArduinoFirmwareUploadError(
            "arduino-cli could not be started. Install Arduino CLI and make it "
            "available on PATH, or set the ARDUINO_CLI environment variable."
        ) from None
    except OSError as exc:
        raise ArduinoFirmwareUploadError(
            f"Could not run arduino-cli: {type(exc).__name__}: {exc}"
        ) from None

    output = "\n".join(
        part for part in (_result_text(completed.stdout), _result_text(completed.stderr)) if part
    ).strip()
    if output:
        print(output, flush=True)
    return output


def _resolve_cli(cli_path=None):
    # An explicit value is also the test/integration injection point; let
    # subprocess report a missing executable with the normal actionable error.
    if cli_path is not None:
        return str(cli_path)

    configured = os.environ.get("ARDUINO_CLI")
    if configured:
        resolved = shutil.which(str(configured))
        if resolved:
            return resolved
        if Path(str(configured)).is_file():
            return str(Path(str(configured)).expanduser().resolve())
        raise ArduinoFirmwareUploadError(
            f"Arduino CLI was configured as {configured!r}, but that executable "
            "does not exist. Correct ARDUINO_CLI or install arduino-cli."
        )

    resolved = shutil.which("arduino-cli")
    if not resolved:
        raise ArduinoFirmwareUploadError(
            "arduino-cli was not found on PATH. Install Arduino CLI first, "
            "then retry with --upload-arduino."
        )
    return resolved


def _path_aliases(value):
    expanded = os.path.expanduser(str(value).strip())
    return {
        os.path.normcase(expanded),
        os.path.normcase(os.path.realpath(expanded)),
    }


def _resolve_serial_port(config, port_enumerator=None):
    configured_port = str(getattr(config, "SERIAL_PORT", "/dev/ttyUSB0")).strip()
    if not configured_port:
        raise ArduinoFirmwareUploadError(
            "SERIAL_PORT is empty; configure the Arduino Mega2560 serial device first."
        )

    if port_enumerator is None:
        try:
            from serial.tools import list_ports
        except Exception as exc:
            raise ArduinoFirmwareUploadError(
                f"pyserial port discovery is unavailable: {type(exc).__name__}: {exc}"
            ) from None
        port_enumerator = list_ports.comports

    try:
        available = list(port_enumerator())
    except Exception as exc:
        raise ArduinoFirmwareUploadError(
            f"Could not enumerate serial devices: {type(exc).__name__}: {exc}"
        ) from None

    expected = _path_aliases(configured_port)
    match = next(
        (
            item for item in available
            if expected & _path_aliases(getattr(item, "device", ""))
        ),
        None,
    )
    if match is None:
        found = ", ".join(
            str(getattr(item, "device", ""))
            for item in available
            if getattr(item, "device", None)
        ) or "none"
        raise ArduinoFirmwareUploadError(
            f"Configured Arduino port {configured_port!r} was not detected. "
            f"Available serial ports: {found}. Check SERIAL_PORT and the USB cable."
        )

    return str(match.device)


def _installed_library_names(output):
    names = set()
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        first = stripped.split()[0].strip("*")
        if first.casefold() in {"name", "library", "libraries", "no"}:
            continue
        if re.fullmatch(r"[A-Za-z0-9_+.-]+", first):
            names.add(first.casefold())
    return names


def _ensure_toolchain(cli, *, project_root, runner):
    """Install only missing AVR core/libraries; do not upgrade existing ones."""
    core_output = _run_cli(
        cli, ["core", "list"], project_root=project_root, timeout=60, runner=runner
    )
    if not re.search(r"(?m)^\s*arduino:avr(?:\s|$)", core_output):
        print("[Arduino] Installing the Arduino AVR board core (first-time setup).", flush=True)
        _run_cli(
            cli, ["core", "update-index"],
            project_root=project_root, timeout=240, runner=runner,
        )
        _run_cli(
            cli, ["core", "install", "arduino:avr"],
            project_root=project_root, timeout=900, runner=runner,
        )

    libraries_output = _run_cli(
        cli, ["lib", "list", "--all"],
        project_root=project_root, timeout=90, runner=runner,
    )
    installed = _installed_library_names(libraries_output)
    required = ("Servo", "Encoder", "PulseQueue")
    missing = [name for name in required if name.casefold() not in installed]
    if not missing:
        return

    print(
        "[Arduino] Installing missing sketch libraries: " + ", ".join(missing),
        flush=True,
    )
    _run_cli(
        cli, ["lib", "update-index"],
        project_root=project_root, timeout=240, runner=runner,
    )

    custom_libraries = {
        "Encoder": project_root / "arduino" / "libraries" / "Encoder.zip",
        "PulseQueue": project_root / "arduino" / "libraries" / "PulseQueue.zip",
    }
    missing_custom = [name for name in missing if name in custom_libraries]
    if missing_custom:
        _run_cli(
            cli,
            ["config", "set", "library.enable_unsafe_install", "true"],
            project_root=project_root,
            timeout=30,
            runner=runner,
        )

    for name in missing:
        if name == "Servo":
            _run_cli(
                cli, ["lib", "install", "--no-overwrite", "Servo"],
                project_root=project_root, timeout=600, runner=runner,
            )
            continue

        archive = custom_libraries[name]
        if not archive.is_file():
            raise ArduinoFirmwareUploadError(
                f"Required bundled Arduino library is missing: {archive}"
            )
        _run_cli(
            cli,
            ["lib", "install", "--no-overwrite", "--zip-path", str(archive)],
            project_root=project_root,
            timeout=600,
            runner=runner,
        )


def upload_arduino_firmware(
    config,
    *,
    cli_path=None,
    project_root=None,
    runner=None,
    port_enumerator=None,
):
    """Compile, upload and verify the sole supported Mega2560 firmware sketch.

    This must be called before RobotController is constructed so no Python
    serial worker owns the port while avrdude is programming the board.
    """
    if bool(getattr(config, "WITHOUT_ARDUINO", False)):
        raise ArduinoFirmwareUploadError(
            "Arduino upload was requested, but Arduino is disabled for this run."
        )

    mode = str(getattr(config, "MODE", "city")).lower()
    if mode not in {"city", "race"}:
        raise ArduinoFirmwareUploadError(
            "Automatic firmware upload is supported only in physical City/Race modes."
        )

    project_root = (
        Path(project_root).expanduser().resolve()
        if project_root is not None
        else Path(__file__).resolve().parents[2]
    )
    sketch_dir = project_root / "arduino" / "main"
    sketch_file = sketch_dir / "main.ino"
    if not sketch_file.is_file():
        raise ArduinoFirmwareUploadError(
            f"The supported firmware sketch was not found: {sketch_file}"
        )

    cli = _resolve_cli(cli_path)
    port = _resolve_serial_port(config, port_enumerator)
    command_runner = runner or subprocess.run

    print(
        f"[Arduino] Preparing Mega2560 firmware upload on {port}. "
        "The board will reset during programming.",
        flush=True,
    )
    _ensure_toolchain(cli, project_root=project_root, runner=command_runner)

    _run_cli(
        cli,
        [
            "compile",
            "--fqbn", MEGA2560_FQBN,
            "--upload",
            "--verify",
            "--port", port,
            str(sketch_dir),
        ],
        project_root=project_root,
        timeout=600,
        runner=command_runner,
    )

    print(
        f"[Arduino] Mega2560 firmware compiled, uploaded and verified on {port}.",
        flush=True,
    )
    return port
