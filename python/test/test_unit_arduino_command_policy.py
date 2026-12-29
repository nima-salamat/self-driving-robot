import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PYTHON_ROOT = Path(__file__).resolve().parents[1]
if str(PYTHON_ROOT) not in sys.path:
    sys.path.insert(0, str(PYTHON_ROOT))

import stream
from arduino.arduino_connection import ArduinoConnection
from modes.city import config_city
from modes.race import config_race
from stream import WebStreamer


class _FakeSerial:
    is_open = True

    def __init__(self):
        self.writes = []
        self.closed = False

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def flush(self):
        pass

    def close(self):
        self.closed = True
        self.is_open = False


class _FakeArduinoConnection:
    connected = True
    enabled = True

    def __init__(self):
        self.commands = []
        self.automatic_commands_enabled = False

    def send_custom_command(self, command):
        self.commands.append(command)
        return True

    def set_automatic_commands_enabled(self, enabled):
        self.automatic_commands_enabled = bool(enabled)

    def telemetry_status(self, limit=50):
        return {
            "state": "CONNECTED",
            "connected": True,
            "lines": [],
            "error": None,
        }


class ArduinoCommandPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base_dir_patch = patch.object(stream, "BASE_DIR", self.tmp.name)
        base_dir_patch.start()
        self.addCleanup(base_dir_patch.stop)
        env_patch = patch.dict(os.environ, {"STREAM_USERNAME": "", "STREAM_PASSWORD": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def make_streamer(self, connection=None, *, controls=True, mode="city"):
        config = types.SimpleNamespace(
            MODE=mode,
            STREAM=True,
            STREAM_ALLOW_CONTROL=controls,
            RECORD_VIDEO=False,
            USE_BEV=False,
            USE_ML_LANE_DETECTOR=False,
            CITY_LANE_DETECTOR="default",
            debug_frames_list=[],
            stream_frame_seq=0,
            OUTPUT_DIR="output",
            SEND_AUTOMATIC_ARDUINO_COMMANDS=False,
            READ_ARDUINO_OUTPUT=True,
            WITHOUT_ARDUINO=False,
        )
        if connection is not None:
            config.arduino_connection = connection
        return WebStreamer(config), config

    def test_firmware_hardcode_status_covers_the_entire_queued_pulse_owner(self):
        firmware = (
            PYTHON_ROOT.parent / "arduino" / "main" / "main.ino"
        ).read_text(encoding="utf-8")
        self.assertIn("const bool pulseMotionOwned", firmware)
        self.assertIn("movingByPulses || isPulsePaused || pulseStartupRetryPending", firmware)
        self.assertIn("hardcodeSequenceActive || queue.count() > 0", firmware)
        self.assertIn("Serial.print(pulseMotionOwned ? 1 : 0);", firmware)

    def test_python_defaults_and_json_defaults_match_in_both_modes(self):
        for config, json_name in (
            (config_city, "city.json"),
            (config_race, "race.json"),
        ):
            with self.subTest(mode=config.MODE):
                self.assertIs(config.SEND_AUTOMATIC_ARDUINO_COMMANDS, True)
                with (PYTHON_ROOT / json_name).open(encoding="utf-8") as handle:
                    saved = json.load(handle)
                self.assertIs(saved["SEND_AUTOMATIC_ARDUINO_COMMANDS"], True)

    def test_city_front_sensor_guard_is_disabled_by_default(self):
        self.assertIs(config_city.CITY_FRONT_SENSOR_GUARD_ENABLED, False)
        self.assertIn("CITY_FRONT_SENSOR_GUARD_ENABLED", stream.CITY_ONLY_ADVANCED_VARS)
        self.assertTrue(getattr(config_race, "CITY_FRONT_SENSOR_GUARD_ENABLED", True))

    def test_automatic_commands_are_suppressed_but_custom_commands_bypass_gate(self):
        connection = ArduinoConnection(enabled=False, automatic_commands_enabled=False)
        serial = _FakeSerial()
        connection.enabled = True
        connection._state = connection.CONNECTED
        connection.serial_connection = serial
        try:
            with patch.object(connection, "_ensure_reader_started", return_value=None):
                self.assertFalse(connection.send_command("servo 90\n"))
                self.assertEqual(serial.writes, [])
                self.assertTrue(connection.send_custom_command("servo 90\n"))
                self.assertEqual(serial.writes, [b"servo 90\n"])
                connection.set_automatic_commands_enabled(True)
                self.assertTrue(connection.send_command("servo 91\n"))
                self.assertEqual(serial.writes, [b"servo 90\n", b"servo 91\n"])
        finally:
            connection.enabled = False
            connection.close()

    def test_front_sensor_guard_configuration_uses_correlated_ack_path(self):
        connection = ArduinoConnection(
            enabled=False,
            automatic_commands_enabled=False,
        )
        try:
            with patch.object(
                connection,
                "_send_confirmed_command",
                return_value=True,
            ) as send_confirmed:
                self.assertTrue(connection.configure_front_sensor_guard(False))
                send_confirmed.assert_called_once_with(
                    "front sensor gate off", "FRONT_SENSOR_GATE_OFF", 0.75
                )
                send_confirmed.reset_mock()
                self.assertTrue(connection.configure_front_sensor_guard(True))
                send_confirmed.assert_called_once_with(
                    "front sensor gate on", "FRONT_SENSOR_GATE_ON", 0.75
                )
        finally:
            connection.close()

    def test_custom_command_endpoint_bypasses_policy_and_sends_one_line(self):
        connection = _FakeArduinoConnection()
        streamer, config = self.make_streamer(connection)
        client = streamer.app.test_client()

        response = client.post("/api/arduino-command", json={"command": "servo 95"})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["delivery_status"], "transmitted_unconfirmed")
        self.assertFalse(payload["device_acknowledged"])
        self.assertFalse(payload["execution_confirmed"])
        self.assertEqual(connection.commands, ["servo 95\n"])
        self.assertFalse(config.SEND_AUTOMATIC_ARDUINO_COMMANDS)

    def test_custom_command_endpoint_rejects_multiline_and_read_only_mode(self):
        connection = _FakeArduinoConnection()
        streamer, config = self.make_streamer(connection)
        client = streamer.app.test_client()

        bad = client.post("/api/arduino-command", json={"command": "servo 95\nstop"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(connection.commands, [])

        config.STREAM_ALLOW_CONTROL = False
        denied = client.post("/api/arduino-command", json={"command": "servo 95"})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(connection.commands, [])

    def test_software_stop_allows_non_motion_arduino_maintenance_but_blocks_motion(self):
        connection = _FakeArduinoConnection()
        streamer, config = self.make_streamer(connection)
        config.RUN_LVL = "STOP"
        client = streamer.app.test_client()

        allowed = (
            "status",
            "heartbeat",
            "stop",
            "motor 0",
            "pwm 0",
            "rpm",
            "lane manual",
            "lane stop",
            "set left f 120 50 95",
            "set right b 120 50 95",
            "save",
            "encoder telemetry on",
            "encoder telemetry off",
            "clear leds",
        )
        for command in allowed:
            with self.subTest(command=command):
                response = client.post("/api/arduino-command", json={"command": command})
                self.assertEqual(response.status_code, 200, response.get_json())
                payload = response.get_json()
                self.assertTrue(payload["success"])
                self.assertTrue(payload["safe_while_stopped"])
                self.assertFalse(payload["safety_blocked"])
                self.assertEqual(payload["command"], command)

        blocked = (
            "motor 120",
            "pwm 120",
            "servo 95",
            "f 120 50 95",
            "resume",
            "motion enable",
            "lane auto",
            "lane adaptive 20",
            "lane adaptive release",
            "watchdog reset",
            "pulse fault reset",
            "front sensor reset",
            "unknown command",
        )
        sent_before_blocked = len(connection.commands)
        for command in blocked:
            with self.subTest(command=command):
                response = client.post("/api/arduino-command", json={"command": command})
                self.assertEqual(response.status_code, 409, response.get_json())
                payload = response.get_json()
                self.assertFalse(payload["success"])
                self.assertTrue(payload["safety_blocked"])
                self.assertEqual(payload["delivery_status"], "not_sent")
        self.assertEqual(len(connection.commands), sent_before_blocked)

    def test_stopped_mode_rejects_malformed_eeprom_route_updates(self):
        connection = _FakeArduinoConnection()
        streamer, config = self.make_streamer(connection)
        config.RUN_LVL = "STOP"
        client = streamer.app.test_client()

        invalid_routes = (
            "set left f 120 50",              # incomplete four-token group
            "set right f 300 50 95",          # PWM outside firmware range
            "set left f 120 0 95",            # zero encoder pulses
            "set right f 120 50 180",         # servo outside firmware range
            "set left x 120 50 95",           # invalid direction
            "set left " + ("f 120 50 95 " * 7),  # EEPROM buffer overflow
        )
        for command in invalid_routes:
            with self.subTest(command=command):
                response = client.post("/api/arduino-command", json={"command": command})
                self.assertEqual(response.status_code, 409, response.get_json())
                self.assertTrue(response.get_json()["safety_blocked"])
        self.assertEqual(connection.commands, [])

    def test_arduino_status_exposes_current_automatic_command_policy(self):
        connection = _FakeArduinoConnection()
        streamer, _ = self.make_streamer(connection)
        result = streamer.app.test_client().get("/api/arduino-output")
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.get_json()["automatic_commands_enabled"])

    def test_arduino_status_reports_without_arduino_mode_and_blocks_manual_send(self):
        connection = _FakeArduinoConnection()
        streamer, config = self.make_streamer(connection)
        config.WITHOUT_ARDUINO = True
        client = streamer.app.test_client()

        payload = client.get("/api/arduino-output").get_json()
        self.assertTrue(payload["without_arduino"])
        self.assertFalse(payload["hardware_available"])
        self.assertFalse(payload["connected"])
        self.assertEqual(payload["state"], "DISABLED")

        denied = client.post("/api/arduino-command", json={"command": "servo 95"})
        self.assertEqual(denied.status_code, 409)
        self.assertIn("--without-arduino", denied.get_json()["message"])
        self.assertEqual(connection.commands, [])

    def test_arduino_status_reports_connected_hardware(self):
        streamer, config = self.make_streamer(_FakeArduinoConnection())
        payload = streamer.app.test_client().get("/api/arduino-output").get_json()
        self.assertFalse(payload["without_arduino"])
        self.assertTrue(payload["hardware_available"])
        self.assertTrue(payload["connected"])

    def test_stopped_mode_maintenance_policy_is_documented_for_terminal_suggestions(self):
        terminal_js = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "js" / "_command_terminal.js"
        ).read_text(encoding="utf-8")
        for command in (
            "status", "stop", "heartbeat", "motor 0", "pwm 0", "rpm", "lane manual",
            "lane stop", "set left", "set right", "save",
            "encoder telemetry on", "encoder telemetry off",
        ):
            self.assertIn("'" + command + "'", terminal_js)

    def test_command_terminal_has_one_inline_editable_shell_prompt(self):
        template = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "partials" / "_command_terminal.html"
        ).read_text(encoding="utf-8")
        javascript = (
            PYTHON_ROOT / "stream" / "templates" / "stream" / "js" / "_command_terminal.js"
        ).read_text(encoding="utf-8")
        stylesheet = (
            PYTHON_ROOT / "stream" / "static" / "css" / "stream-command-terminal.css"
        ).read_text(encoding="utf-8")

        output_start = template.index('id="ext_terminal_output"')
        form_start = template.index('id="ext_terminal_form"')
        output_end = template.index('</div>', form_start)
        self.assertLess(output_start, form_start)
        self.assertLess(form_start, output_end)
        self.assertIn('class="terminal-entry terminal-active-command-line"', template)
        self.assertIn('id="ext_terminal_prompt" class="terminal-command-prompt"', template)
        self.assertIn('id="ext_terminal_input"', template)
        self.assertNotIn('terminal-run-button', template)
        self.assertNotIn('placeholder="robot.status"', template)
        self.assertIn('streamTerminalInsertOutputNode(output,node)', javascript)
        self.assertIn('output.insertBefore(node,activePrompt)', javascript)
        self.assertIn('function streamTerminalClearOutput()', javascript)
        self.assertIn('output.appendChild(activePrompt)', javascript)
        self.assertIn('streamTerminalClearOutput();return;', javascript)
        self.assertIn('.terminal-entry.terminal-active-command-line{', stylesheet)
        self.assertIn('.terminal-active-command-line .terminal-input-wrap input{', stylesheet)
        self.assertIn('background:transparent', stylesheet)
        self.assertEqual(javascript.count("function installCommandTerminal()"), 1)
        self.assertEqual(javascript.count("async function streamTerminalExecute(line)"), 1)
        self.assertNotIn("row.append(prompt,command);", javascript.split("function installCommandTerminal()")[1])
        suggestions_start = template.index('id="ext_terminal_suggestions"')
        self.assertLess(output_start, suggestions_start)
        self.assertLess(suggestions_start, form_start)
        self.assertIn("function streamTerminalInterruptInput()", javascript)
        self.assertIn("function streamTerminalRenderPrompt(node,mode)", javascript)
        self.assertIn("terminal-prompt-user", template)
        self.assertIn("terminal-prompt-host", stylesheet)
        self.assertIn("if(target!==card&&target!==streamTerminalElement('ext_terminal_output'))return;", javascript)
        self.assertIn("const outputSelection=!!(pageSelection&&!pageSelection.isCollapsed&&String(pageSelection));", javascript)
        self.assertIn("if(inputSelection||outputSelection)return;", javascript)
        self.assertIn("function streamTerminalPrintHelp(entries,query)", javascript)
        self.assertIn("terminal-help-command", javascript)
        self.assertIn(".terminal-output-help{", stylesheet)
        self.assertIn("input::selection{", stylesheet)
        self.assertIn("event.ctrlKey&&event.code==='KeyC'", javascript)
        self.assertIn("streamTerminalPrompt('')", javascript)
        self.assertIn("streamTerminalCycleCompletion(event.shiftKey)", javascript)
        self.assertIn("streamTerminalCycleCompletion(false)", javascript)
        self.assertIn("event.key==='ArrowRight'", javascript)
        self.assertIn("function streamTerminalApplyCompletion(", javascript)
        self.assertIn("index:reverse?candidates.length-1:0", javascript)
        self.assertNotIn("async function streamTerminalCycleCompletion", javascript)
        self.assertIn("streamTerminalResetCompletionCycle();", javascript)
        self.assertIn("const oldest=first===suggestions?first.nextElementSibling:first;", javascript)
        self.assertIn(".terminal-token-command{", stylesheet)
        self.assertIn(".terminal-token-command-unknown{", stylesheet)
        self.assertIn("visibility:visible", stylesheet)
        self.assertIn("position:absolute!important", stylesheet)
        self.assertIn("card.addEventListener('click'", javascript)
        self.assertIn("target.closest(", javascript)
        self.assertIn('[contenteditable="true"]', javascript)
        self.assertIn("streamTerminalSuggestionsOpen=true;", javascript)
        self.assertIn("Loading suggestions…", javascript)
        self.assertIn("No suggestions available.", javascript)
        self.assertIn("Suggestions are taking too long.", javascript)
        self.assertIn("},1800);", javascript)
        self.assertIn("},2000);", javascript)
        self.assertIn("streamTerminalSuggestionRenderToken++;", javascript)
        self.assertIn("event.key==='Escape'", javascript)
        self.assertIn("if(streamTerminalSuggestionsOpen)streamTerminalHideSuggestions();", javascript)
        self.assertNotIn("else closeCommandTerminal();return;", javascript)
        self.assertIn("streamTerminalCompletionValues(query,false)", javascript)
        self.assertIn(".terminal-suggestion-empty.is-loading", stylesheet)
        self.assertIn(".terminal-suggestion-empty.is-error", stylesheet)
        self.assertIn('<kbd>Esc</kbd> hide help', template)
        self.assertNotIn('<kbd>Esc</kbd> close', template)
        self.assertIn("function streamTerminalPositionSuggestions()", javascript)
        self.assertIn("streamTerminalMeasureContext.measureText(prefix).width", javascript)
        self.assertIn("input.selectionStart", javascript)
        self.assertIn("host.style.left=left+'px'", javascript)
        self.assertIn("host.style.top=top+'px'", javascript)
        self.assertIn("host.dataset.anchor='caret'", javascript)
        self.assertIn("input.addEventListener('select'", javascript)
        self.assertIn("input.addEventListener('keyup'", javascript)
        self.assertIn("['ArrowLeft','ArrowRight','Home','End']", javascript)
        self.assertIn("window.addEventListener('resize'", javascript)
        self.assertIn(".terminal-output{\n  position:relative;", stylesheet)
        self.assertIn("bottom:auto!important;", stylesheet)

        self.assertIn("host.style.maxHeight=Math.max(100,Math.min(280,Math.round(output.clientHeight*.42)))+'px';", javascript)
        self.assertIn(".terminal-suggestions{\n  display:grid!important;", stylesheet)
        self.assertIn("grid-template-columns:minmax(0,1fr)!important;", stylesheet)
        self.assertIn("overflow-y:auto;", stylesheet)
        self.assertIn("max-height:280px;", stylesheet)


    def test_terminal_contains_arduino_command_tab_and_telemetry_policy_button(self):
        template_root = PYTHON_ROOT / "stream" / "templates" / "stream" / "partials"
        template = "\\n".join(
            (template_root / filename).read_text(encoding="utf-8")
            for filename in ("_workspace_canvas.html", "_workspace_dock.html")
        )
        javascript = (PYTHON_ROOT / "stream" / "static" / "stream-runtime.js").read_text(encoding="utf-8")
        stylesheet = (PYTHON_ROOT / "stream" / "static" / "css" / "stream-panels.css").read_text(encoding="utf-8")
        telemetry_pos = template.index('<span>Arduino Telemetry</span>')
        policy_pos = template.index('id="arduino_auto_commands_enabled"')
        commands_pos = template.index('class="console-body console-command-body"')
        self.assertIn('data-console-tab="arduino-commands"', template)
        self.assertIn('type="button" id="arduino_auto_commands_enabled"', template)
        self.assertNotIn('type="checkbox" id="arduino_auto_commands_enabled"', template)
        self.assertLess(telemetry_pos, policy_pos)
        telemetry_end = template.index('</details>', telemetry_pos)
        self.assertLess(policy_pos, telemetry_end)
        self.assertEqual(template.count('id="arduino_auto_commands_enabled"'), 1)
        self.assertIn('id="arduino_hardware_notice"', template)
        self.assertIn('id="console_arduino_notice"', template)
        self.assertIn('id="arduino_commands_hardware_notice"', template)
        self.assertIn('id="arduino_custom_command"', template)
        self.assertNotIn('id="arduino_command_wait_ack"', template)
        self.assertNotIn("wait_for_ack", javascript)
        self.assertNotIn("acknowledged_not_executed", javascript)
        self.assertIn("/api/arduino-command", javascript)
        self.assertIn("SEND_AUTOMATIC_ARDUINO_COMMANDS", javascript)
        self.assertIn("policyToggle.addEventListener('click'", javascript)
        self.assertIn('.arduino-policy-toggle[aria-pressed="true"]', stylesheet)


if __name__ == "__main__":
    unittest.main()