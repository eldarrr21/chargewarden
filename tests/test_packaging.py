"""Run the install scripts against a temporary folder with fake system commands."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from chargewarden import daemon

PROJECT = Path(__file__).parents[1]
PACKAGING = PROJECT / "packaging"

# Every fake writes its name and arguments to the log.
FAKE = """#!/bin/sh
echo "{name} $*" >> "{log}"
{body}
"""


@unittest.skipIf(os.geteuid() == 0, "never run the scripts as root in a test")
class ScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "log"
        self.lib = self.root / "usr/local/lib/chargewarden"
        self.bin = self.root / "usr/local/bin/chargewarden"
        self.units = self.root / "etc/systemd/system"
        self.config = self.root / "etc/chargewarden"
        for folder in (self.lib.parent, self.bin.parent, self.units, self.config,
                       self.root / "bin", self.root / "project/packaging"):
            folder.mkdir(parents=True)
        (self.config / "config.toml").write_text("min = 60\n")
        (self.root / "project/src").symlink_to(PROJECT / "src")
        for file in PACKAGING.iterdir():
            text = file.read_text()
            if file.suffix == ".sh":
                for path in ("/usr/local/", "/etc/", "/run/", "/usr/bin/python3"):
                    text = text.replace(f"={path}", f"={self.root}{path}")
            copy = self.root / "project/packaging" / file.name
            copy.write_text(text)
            copy.chmod(0o755)
        self.python = self.root / "usr/bin/python3"
        self.python.parent.mkdir()
        self.fake("id", "echo 0")
        self.fake("systemctl")
        self.fake("modprobe")
        self.fake("pgrep", "exit 1")
        self.fake("python3", path=self.python)

    def fake(self, name, body="", path=None):
        path = path or self.root / "bin" / name
        path.write_text(FAKE.format(name=name, log=self.log, body=body))
        path.chmod(0o755)

    def run_script(self, name, *args):
        self.log.write_text("")
        result = subprocess.run(
            [self.root / "project/packaging" / name, *args],
            env={"PATH": f"{self.root}/bin:/usr/bin:/bin"},
            capture_output=True, text=True, timeout=30,
        )
        self.calls = self.log.read_text().splitlines()
        return result

    def test_install_and_update(self):
        for _ in range(2):
            result = self.run_script("install.sh")
            self.assertEqual(result.returncode, 0, result.stderr)
            installed = {p.relative_to(self.lib) for p in self.lib.rglob("*.py")}
            source = {p.relative_to(PROJECT / "src")
                      for p in (PROJECT / "src").rglob("*.py")}
            self.assertEqual(installed, source)
            self.assertTrue(os.access(self.bin, os.X_OK))
            self.assertEqual(self.calls[-1], "systemctl start chargewarden.service")
        self.assertIn("systemctl stop chargewarden.service", self.calls)
        self.assertEqual((self.config / "config.toml").read_text(), "min = 60\n")

    def test_install_changes_nothing_if_a_check_fails(self):
        for name, body, path in (
            ("id", "echo 1000", None),
            ("modprobe", "exit 1", None),
            ("python3", "exit 1", self.python),
        ):
            with self.subTest(name):
                self.setUp()
                self.fake(name, body, self.python if path else None)
                self.assertEqual(self.run_script("install.sh").returncode, 1)
                self.assertFalse(self.lib.exists())
                self.assertFalse([c for c in self.calls if c.startswith("systemctl")])

    def test_uninstall_allows_charging_before_removing_files(self):
        self.run_script("install.sh")
        self.fake("python3", f'[ -d "{self.lib}" ]', self.python)
        result = self.run_script("uninstall.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        stop = self.calls.index("systemctl disable --now chargewarden.service")
        release = self.calls.index("python3 -B -m chargewarden.daemon --release")
        self.assertLess(stop, release)
        self.assertFalse(self.lib.exists() or self.bin.exists())
        self.assertEqual(list(self.units.iterdir()), [])
        self.assertTrue((self.config / "config.toml").exists())
        self.assertEqual(self.run_script("uninstall.sh").returncode, 0)  # again

    def test_uninstall_keeps_everything_if_charging_stays_stopped(self):
        self.run_script("install.sh")
        self.fake("python3", "exit 1", self.python)
        self.assertEqual(self.run_script("uninstall.sh").returncode, 1)
        self.assertTrue(self.lib.exists())
        self.assertTrue((self.units / "chargewarden.service").exists())
        self.assertEqual(self.run_script("uninstall.sh", "--force").returncode, 0)
        self.assertFalse(self.lib.exists())


class UnitFileTest(unittest.TestCase):
    def test_service(self):
        lines = (PACKAGING / "chargewarden.service").read_text().splitlines()
        for line in (
            "After=modprobe@acpi_call.service",
            "Wants=modprobe@acpi_call.service",
            "ExecStopPost=/usr/bin/python3 -m chargewarden.daemon --release",
            "Restart=on-failure",
            f"RestartPreventExitStatus={daemon.EXIT_UNSUPPORTED}",
            "RestrictAddressFamilies=AF_UNIX AF_NETLINK",
            "WantedBy=multi-user.target",
        ):
            self.assertIn(line, lines)
        for line in lines:  # these would block /proc/acpi/call or kernel events
            self.assertFalse(
                line.startswith(("ProtectKernelTunables", "ProcSubset", "PrivateNetwork"))
            )

    def test_command_finds_the_installed_package(self):
        text = (PACKAGING / "chargewarden").read_text()
        self.assertIn('"/usr/local/lib/chargewarden"', text)
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "chargewarden"
            script.write_text(
                text.replace("/usr/local/lib/chargewarden", str(PROJECT / "src"))
            )
            result = subprocess.run(
                [sys.executable, "-I", "-B", script, "--version"],
                capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
