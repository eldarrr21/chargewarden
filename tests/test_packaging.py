"""Run the install scripts against a temporary folder with fake system commands."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from chargewarden import __version__, daemon

PROJECT = Path(__file__).parents[1]
PACKAGING = PROJECT / "packaging"

# Every fake writes its name and arguments to the log.
FAKE = """#!/bin/sh
echo "{name} $*" >> "{log}"
{body}
"""


@unittest.skipIf(os.geteuid() == 0, "never run the scripts as root in a test")
class ScriptCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / "log"
        self.lib = self.root / "usr/local/lib/chargewarden"
        self.bin = self.root / "usr/local/bin/chargewarden"
        self.units = self.root / "etc/systemd/system"
        self.config = self.root / "etc/chargewarden"
        self.state = self.root / "var/lib/chargewarden"
        self.marker = self.root / "run/chargewarden-update"
        for folder in (self.lib.parent, self.bin.parent, self.units, self.config,
                       self.root / "bin", self.root / "run", self.root / "var/lib",
                       self.root / "project/packaging"):
            folder.mkdir(parents=True)
        (self.config / "config.toml").write_text("min = 60\n")
        (self.root / "project/src").symlink_to(PROJECT / "src")
        self.package = self.root / "usr/lib/chargewarden"
        for file in [*PACKAGING.glob("*.*"), PACKAGING / "chargewarden",
                     *(PACKAGING / "deb").iterdir()]:
            text = file.read_text()
            if file.suffix == ".sh" or file.parent.name == "deb":
                for path in ("/usr/local/", "/usr/lib/", "/etc/", "/run/", "/var/",
                             "/usr/bin/python3"):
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


class ScriptTest(ScriptCase):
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

    def test_other_laptops_do_not_need_acpi_call(self):
        self.fake("modprobe", "exit 1")
        result = self.run_script("install.sh")
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_install_keeps_a_limit_in_the_kernel_files(self):
        self.run_script("install.sh")
        self.fake("systemctl", f'[ -e "{self.marker}" ] && echo "marked $1" >> "{self.log}"')
        self.run_script("install.sh")
        self.assertIn("marked stop", self.calls)
        self.assertFalse(self.marker.exists())

    def test_install_changes_nothing_if_a_check_fails(self):
        for name, body, path in (
            ("id", "echo 1000", None),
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
        self.assertIn("hash -r", result.stdout)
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

    def test_scripts_leave_an_installed_package_alone(self):
        self.package.mkdir(parents=True)
        for script in ("install.sh", "uninstall.sh"):
            with self.subTest(script):
                result = self.run_script(script)
                self.assertEqual(result.returncode, 1)
                self.assertIn("apt remove", result.stderr)
                self.assertEqual(self.calls, ["id -u"])


class MaintainerScriptTest(ScriptCase):
    def setUp(self):
        super().setUp()
        (self.root / "run/systemd/system").mkdir(parents=True)
        self.fake("deb-systemd-helper")
        self.fake("deb-systemd-invoke")

    def test_preinst_refuses_next_to_install_sh(self):
        self.assertEqual(self.run_script("preinst", "install").returncode, 0)
        self.run_script("install.sh")
        for action in ("install", "upgrade"):
            result = self.run_script("preinst", action)
            self.assertEqual(result.returncode, 1)
            self.assertIn("uninstall.sh", result.stderr)
        self.run_script("uninstall.sh")
        self.assertEqual(self.run_script("preinst", "install").returncode, 0)

    def test_postinst_starts_the_service_and_tolerates_a_failure(self):
        for body in ("", "exit 1"):
            self.fake("deb-systemd-invoke", body)
            result = self.run_script("postinst", "configure")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.calls[-2:], [
                "deb-systemd-invoke start chargewarden.service",
                "python3 -B -m chargewarden.daemon --check",
            ])
            self.assertFalse(self.marker.exists())

    def test_the_service_starts_before_the_marker_of_an_update_is_gone(self):
        self.fake("deb-systemd-invoke", f'[ -e "{self.marker}" ] && echo marked >> "{self.log}"')
        self.run_script("prerm", "upgrade")
        self.assertIn("marked", self.calls)
        self.run_script("postinst", "configure")
        self.assertIn("marked", self.calls)
        self.assertFalse(self.marker.exists())

    def test_removing_is_not_an_update(self):
        self.run_script("prerm", "remove")
        self.assertFalse(self.marker.exists())

    def test_prerm_allows_charging(self):
        stop = "deb-systemd-invoke stop chargewarden.service"
        release = "python3 -B -m chargewarden.daemon --release"
        self.assertEqual(self.run_script("prerm", "upgrade").returncode, 0)
        self.assertEqual(self.calls, [stop])
        for body in ("", "exit 1"):
            self.fake("python3", body, self.python)
            result = self.run_script("prerm", "remove")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.calls, [stop, "modprobe acpi_call", release])
            self.assertEqual("reconnect the charger" in result.stderr, bool(body))

    def test_purge_keeps_settings_that_install_sh_still_uses(self):
        self.state.mkdir()
        (self.state / "charge_types.json").write_text("{}")
        self.run_script("postrm", "remove")
        self.assertTrue(self.config.exists() and self.state.exists())
        self.lib.mkdir()
        self.run_script("postrm", "purge")
        self.assertTrue(self.config.exists())
        self.lib.rmdir()
        self.run_script("postrm", "purge")
        self.assertFalse(self.config.exists() or self.state.exists())
        self.state.mkdir()
        self.run_script("postrm", "remove")  # empty
        self.assertFalse(self.state.exists())


@unittest.skipUnless(shutil.which("dpkg-deb"), "needs dpkg-deb")
class DebTest(unittest.TestCase):
    def test_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([PACKAGING / "build-deb.sh", tmp], check=True,
                           capture_output=True, timeout=60)
            deb = Path(tmp) / f"chargewarden_{__version__}_all.deb"
            depends = subprocess.run(["dpkg-deb", "-f", deb, "Depends"], check=True,
                                     capture_output=True, text=True).stdout
            self.assertNotIn("acpi-call", depends)  # only the HP backend needs it
            root = Path(tmp) / "root"
            subprocess.run(["dpkg-deb", "-x", deb, root], check=True)
            files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
            modules = {f"usr/lib/chargewarden/{p.relative_to(PROJECT / 'src')}"
                       for p in (PROJECT / "src").rglob("*.py")}
            uuid = json.loads((PROJECT / "extension/metadata.json").read_text())["uuid"]
            extension = {f"usr/share/gnome-shell/extensions/{uuid}/"
                         f"{p.relative_to(PROJECT / 'extension')}"
                         for p in (PROJECT / "extension").rglob("*") if p.is_file()}
            self.assertEqual(files, modules | extension | {
                "usr/bin/chargewarden",
                "usr/lib/systemd/system/chargewarden.service",
                "usr/lib/systemd/system/chargewarden-resume.service",
                "usr/share/doc/chargewarden/README.md",
                "usr/share/doc/chargewarden/copyright",
            })
            for file in files - {"usr/share/doc/chargewarden/README.md"}:
                self.assertNotIn("/usr/local", (root / file).read_text(), file)
            self.assertTrue(os.access(root / "usr/bin/chargewarden", os.X_OK))

    def test_versions_match(self):
        project = tomllib.loads((PROJECT / "pyproject.toml").read_text())["project"]
        self.assertEqual(project["version"], __version__)


class UnitFileTest(unittest.TestCase):
    def test_service(self):
        lines = (PACKAGING / "chargewarden.service").read_text().splitlines()
        for line in (
            "After=modprobe@acpi_call.service",
            "Wants=modprobe@acpi_call.service",
            "ExecStopPost=/usr/bin/python3 -m chargewarden.daemon --after-stop",
            "ExecCondition=/usr/bin/python3 -m chargewarden.daemon --check",
            "StateDirectory=chargewarden",
            "Restart=on-failure",
            f"RestartPreventExitStatus={daemon.EXIT_UNSUPPORTED} {daemon.EXIT_NO_DRIVER}",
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
