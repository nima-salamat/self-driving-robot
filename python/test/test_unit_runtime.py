class ArduinoPreflightTests(unittest.TestCase):
    def test_preflight_enumerates_port_without_opening_or_resetting_board(self):
        config = types.SimpleNamespace(
            WITHOUT_ARDUINO=False,
            SERIAL_PORT="/dev/ttyUSB0",
        )
        fake_port = types.SimpleNamespace(device="/dev/ttyUSB0")
        with patch("serial.tools.list_ports.comports", return_value=[fake_port]), patch(
            "serial.Serial"
        ) as serial_open:
            report = PreflightReport()
            _check_arduino(report, config)

        serial_open.assert_not_called()
        port_check = next(check for check in report.checks if check.name == "Arduino serial port")
        self.assertTrue(port_check.ok)
        self.assertIn("was not opened", port_check.detail)
        firmware_check = next(check for check in report.checks if check.name == "Arduino firmware")
        self.assertFalse(firmware_check.critical)
        self.assertIn("does not read back", firmware_check.detail)
        self.assertTrue(report.ok)




class StreamPreflightSecurityTests(unittest.TestCase):
    def test_preflight_fails_for_remote_bind_without_credentials(self):
        config = types.SimpleNamespace(STREAM=True, STREAM_HOST="0.0.0.0")
        with patch("stream.auth_api.load_stream_credentials", return_value=(None, None)):
            report = PreflightReport()
            _check_stream_security(report, config)