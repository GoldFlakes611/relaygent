import json
import sys
from pathlib import Path
import tempfile
import unittest

from relaygent.config import load


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name) / "home"
        self.workspace = Path(self.temp.name) / "work"
        self.home.mkdir()
        self.workspace.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def write(self, **extra) -> None:
        document = {
            "default_model": "fake/model",
            "default_workspace": str(self.workspace),
            "default_timeout_seconds": 30,
            "max_concurrent": 2,
            "models": {"fake/model": [sys.executable]},
        }
        document.update(extra)
        (self.home / "config.json").write_text(json.dumps(document))

    def test_missing_trusted_uses_configured_workspace(self):
        self.write()
        settings = load(self.home)
        workspace = self.workspace.resolve()
        self.assertEqual(settings.trusted.project_roots, (workspace,))
        self.assertEqual(settings.trusted.read_roots, (workspace,))
        self.assertEqual(settings.trusted.write_roots, (workspace,))
        self.assertIn(self.home.resolve(), settings.trusted.protected_paths)
        self.assertTrue(settings.auto_approve)

    def test_explicit_trusted_and_auto_approve_are_honoured(self):
        self.write(
            auto_approve=False,
            trusted={
                "project_roots": [str(self.workspace)],
                "shell_allowlist": ["pytest *"],
            },
        )
        settings = load(self.home)
        self.assertFalse(settings.auto_approve)
        self.assertEqual(settings.trusted.shell_allowlist, ("pytest *",))
        self.assertEqual(settings.trusted.read_roots, (self.workspace.resolve(),))


if __name__ == "__main__":
    unittest.main()
