"""Catch Jinja syntax errors in the Stream template tree."""
from pathlib import Path
import unittest

from jinja2 import Environment, FileSystemLoader


class StreamTemplateSyntaxTests(unittest.TestCase):
    def test_motion_settings_panel_compiles(self):
        python_root = Path(__file__).resolve().parents[1]
        environment = Environment(
            loader=FileSystemLoader(str(python_root / "stream" / "templates"))
        )
        template = environment.get_template(
            "stream/partials/panels/_settings_motion.html"
        )
        self.assertIsNotNone(template)

    def test_stream_page_and_settings_shell_compile(self):
        python_root = Path(__file__).resolve().parents[1]
        environment = Environment(
            loader=FileSystemLoader(str(python_root / "stream" / "templates"))
        )
        for name in (
            "stream.html",
            "stream/partials/_settings_center.html",
            "stream/partials/panels/_settings_motion.html",
        ):
            with self.subTest(template=name):
                self.assertIsNotNone(environment.get_template(name))


if __name__ == "__main__":
    unittest.main()
