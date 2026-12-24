import tempfile
import unittest
from pathlib import Path
from unittest import mock

from chargewarden import config
from chargewarden.config import Settings
from chargewarden.policy import Limits


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.toml"

    def test_missing_file_or_key_means_default(self):
        self.assertEqual(config.load(self.path), Settings(Limits(75, 80), True))
        self.path.write_text("max = 90\n")
        self.assertEqual(config.load(self.path), Settings(Limits(75, 90), True))

    def test_save_and_load(self):
        for settings in (Settings(Limits(40, 60)), Settings(Limits(50, 100), False)):
            config.save(settings, self.path)
            self.assertEqual(config.load(self.path), settings)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o644)

    def test_invalid_files(self):
        for text in (
            "min = 78\nmax = 80", "min = 'a'", "min = true", "maximum = 80",
            "[limits]\nmin = 60", "enabled = 1", "enabled = 'off'", "min = ", "\0",
        ):
            with self.subTest(text=text):
                self.path.write_text(text)
                with self.assertRaises(config.ConfigError):
                    config.load(self.path)
        self.path.write_bytes(b"\xff\xfe")
        with self.assertRaises(config.ConfigError):
            config.load(self.path)

    def test_failed_save_keeps_the_old_file(self):
        config.save(Settings(Limits(40, 60)), self.path)
        with mock.patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            config.save(Settings(Limits(50, 70)), self.path)
        self.assertEqual(config.load(self.path), Settings(Limits(40, 60)))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
