import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from utils.arduino_firmware import (
    ArduinoFirmwareUploadError,
    MEGA2560_FQBN,
    _resolve_cli,
    upload_arduino_firmware,
)
from utils.parser import parse_args


class ArduinoFirmwareUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        sketch = self.root / "arduino" / "main"
        libraries = self.root / "arduino" / "libraries"
        sketch.mkdir(parents=True)
        libraries.mkdir(parents=True)
        (sketch / "main.ino").write_text("void setup() {}\n", encoding="utf-8")
        (libraries / "Encoder.zip").write_bytes(b"test")
        (libraries / "PulseQueue.zip").write_bytes(b"test")
        self.config = types.SimpleNamespace(
            MODE="city",
            WITHOUT_ARDUINO=False,
            SERIAL_PORT="/dev/ttyUSB0",
        )
        self.port = types.SimpleNamespace(device="/dev/ttyUSB0")

    @staticmethod
    def completed(stdout=""):
        return subprocess.CompletedProcess(
            args=["arduino-cli"], returncode=0, stdout=stdout, stderr=""
        )

    @patch("serial.tools.list_ports.comports")
    def test_builds_uploads_and_verifies_only_the_configured_mega_port(self, comports):
        comports.return_value = [self.port]
        runner = Mock(side_effect=[
            self.completed("ID              Installed  Latest  Name\narduino:avr   1.8.6"),
            self.completed(
                "Name        Installed  Available  Location\n"
                "Servo       1.2.2      1.2.2      user\n"
                "Encoder     1.4.4      1.4.4      user\n"
                "PulseQueue  1.0.0      1.0.0      user"
            ),
            self.completed("Sketch uses 20% of program storage space."),
        ])

        uploaded_port = upload_arduino_firmware(
            self.config,
            cli_path="/usr/bin/arduino-cli",
            project_root=self.root,
            runner=runner,
        )

        self.assertEqual(uploaded_port, "/dev/ttyUSB0")
        self.assertEqual(runner.call_count, 3)
        upload_command = runner.call_args.args[0]
        self.assertEqual(upload_command[1], "compile")
        self.assertEqual(upload_command[upload_command.index("--fqbn") + 1], MEGA2560_FQBN)
        self.assertIn("--upload", upload_command)
        self.assertIn("--verify", upload_command)
        self.assertEqual(upload_command[upload_command.index("--port") + 1], "/dev/ttyUSB0")
        self.assertEqual(upload_command[-1], str(self.root / "arduino" / "main"))

    @patch("serial.tools.list_ports.comports", return_value=[])
    def test_refuses_to_upload_when_the_configured_port_is_not_present(self, _comports):
        runner = Mock()
        with self.assertRaisesRegex(ArduinoFirmwareUploadError, "was not detected"):
            upload_arduino_firmware(
                self.config,
                cli_path="/usr/bin/arduino-cli",
                project_root=self.root,
                runner=runner,
            )
        runner.assert_not_called()

    @patch("serial.tools.list_ports.comports")
    def test_installs_missing_core_and_bundled_libraries_before_upload(self, comports):
        comports.return_value = [self.port]
        runner = Mock(side_effect=[
            self.completed("ID Installed Latest Name\n"),
            self.completed("Updated package index."),
            self.completed("Installed arduino:avr."),
            self.completed("No libraries installed."),
            self.completed("Updated library index."),
            self.completed("Installed Servo."),
            self.completed(""),
            self.completed("Installed Encoder."),
            self.completed("Installed PulseQueue."),
            self.completed("Upload complete."),
        ])

        upload_arduino_firmware(
            self.config,
            cli_path="/usr/bin/arduino-cli",
            project_root=self.root,
            runner=runner,
        )

        commands = [call.args[0][1:] for call in runner.call_args_list]
        self.assertIn(["core", "install", "arduino:avr"], commands)
        self.assertIn(["lib", "install", "--no-overwrite", "Servo"], commands)
        self.assertTrue(any("Encoder.zip" in " ".join(command) for command in commands))
        self.assertTrue(any("PulseQueue.zip" in " ".join(command) for command in commands))
        self.assertEqual(commands[-1][0], "compile")

    def test_rejects_simulator_and_without_arduino_runs(self):
        self.config.MODE = "avis"
        with self.assertRaisesRegex(ArduinoFirmwareUploadError, "City/Race"):
            upload_arduino_firmware(
                self.config,
                cli_path="/usr/bin/arduino-cli",
                project_root=self.root,
            )

        self.config.MODE = "city"
        self.config.WITHOUT_ARDUINO = True
        with self.assertRaisesRegex(ArduinoFirmwareUploadError, "disabled"):
            upload_arduino_firmware(
                self.config,
                cli_path="/usr/bin/arduino-cli",
                project_root=self.root,
            )

    def test_cli_flag_is_opt_in(self):
        args = parse_args(["--mode", "city", "--upload-arduino"])
        self.assertTrue(args.upload_arduino)
        self.assertFalse(parse_args(["--mode", "city"]).upload_arduino)

    @patch("utils.arduino_firmware.shutil.which")
    def test_explicit_cli_executable_is_used_without_path_lookup(self, which):
        self.assertEqual(_resolve_cli("arduino-cli-test-double"), "arduino-cli-test-double")
        which.assert_not_called()


if __name__ == "__main__":
    unittest.main()
