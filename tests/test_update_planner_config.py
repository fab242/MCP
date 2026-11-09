import tempfile
import unittest
from pathlib import Path

from tools.update_planner.config import (
    ConfigurationError, load_projects, validate_internal_url, validate_token)

GOOD = """
[projects.delivery]
target = "ha_integration"

[projects.lyrics]
target = "unraid_container"
container = "flex-lyrics-aligner"
"""


class ConfigTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "projects.toml"
            path.write_text(text)
            return load_projects(path)

    def test_valid_list(self):
        projects = self.load(GOOD)
        self.assertEqual("ha_integration", projects["delivery"].target)
        self.assertIsNone(projects["delivery"].container)
        self.assertEqual("flex-lyrics-aligner", projects["lyrics"].container)

    def test_rejections(self):
        bad = [
            "",
            GOOD + "\n[other]\nx = 1\n",
            '[projects.a]\ntarget = "nope"\n',
            '[projects.a]\ntarget = "ha_card"\ncontainer = "x"\n',
            '[projects.a]\ntarget = "unraid_container"\n',
            '[projects.a]\ntarget = "unraid_container"\ncontainer = "../x"\n',
            '[projects.a]\ntarget = "unraid_container"\ncontainer = "x"\nextra = 1\n',
            '[projects."bad name"]\ntarget = "ha_card"\n',
            '[projects.a]\ntarget = "ha_card"\nrepository = "fab242/x"\n',
            'projects = "x"\n',
            "this is not toml",
        ]
        for text in bad:
            with self.subTest(text=text[:40]), self.assertRaises(ConfigurationError):
                self.load(text)

    def test_example_file_is_loadable(self):
        example = Path(__file__).resolve().parents[1] / "config" / "update-planner-projects.example.toml"
        projects = load_projects(example)
        self.assertEqual({"delivery", "flex-lyrics-aligner"}, set(projects))

    def test_missing_file_is_a_configuration_error(self):
        with self.assertRaises(ConfigurationError):
            load_projects("/nonexistent/projects.toml")

    def test_internal_urls(self):
        self.assertEqual("http://bridge:8765", validate_internal_url("http://bridge:8765", path=""))
        self.assertEqual("http://unraid-readonly-mcp:3000/mcp",
                         validate_internal_url("http://unraid-readonly-mcp:3000/mcp", path="/mcp"))
        for url, path in (("https://bridge:8765", ""), ("http://u:p@bridge:8765", ""),
                          ("http://bridge:8765/x", ""), ("http://bridge:8765?a=1", ""),
                          ("http://bridge:8765#f", ""), ("http://bridge:99999", ""),
                          ("http://:8765", ""), ("http://h:3000/other", "/mcp"), (None, ""), ("x" * 300, "")):
            with self.subTest(url=url), self.assertRaises(ConfigurationError):
                validate_internal_url(url, path=path)

    def test_tokens(self):
        self.assertEqual("t" * 20, validate_token("t" * 20))
        for token in ("short", "t" * 19, "t" * 513, "has space in the token ok ok", None, 5):
            with self.subTest(token=token), self.assertRaises(ConfigurationError):
                validate_token(token)
        with self.assertRaises(ConfigurationError):
            validate_token("t" * 31, minimum=32)


if __name__ == "__main__":
    unittest.main()
