"""Use the extension in a separate, invisible GNOME Shell with fake hardware.

    python3 tests/extension/try_in_shell.py OUTPUT_DIR

Checks the menu in English and German and saves screenshots. Uses the GNOME Shell of this
computer. try_in_containers.sh runs it with other versions.
The shell gets an empty home folder and its own message buses, so it shows no personal
data and can't reach the real service.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).parents[2]
UUID = "chargewarden@eldarrr21.github.io"
DRIVER = "driver@chargewarden.test"
BUS_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>system</type><listen>unix:path={path}</listen>
<policy context="default"><allow send_destination="*" eavesdrop="true"/>
<allow eavesdrop="true"/><allow own="*"/><allow user="*"/></policy></busconfig>"""


def run_shell(language, steps, service=("--level", "87"), exit_status=None):
    """Return what the driver saw after each step.

    `service` are arguments for fake_service.py, None means that it isn't running.
    `exit_status` is what a fake systemd reports about the service.
    """
    processes = []
    # Helpers of the desktop may still write something while the folder is deleted.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        socket, output = tmp / "control.sock", tmp / "output.json"
        extensions = tmp / "home/.local/share/gnome-shell/extensions"
        (tmp / "runtime").mkdir(mode=0o700)
        shutil.copytree(PROJECT / "extension", extensions / UUID)
        shutil.copytree(PROJECT / "tests/extension/driver", extensions / DRIVER)
        client = extensions / UUID / "client.js"
        text = client.read_text()
        assert "/run/chargewarden/control.sock" in text
        client.write_text(text.replace("/run/chargewarden/control.sock", str(socket)))
        (tmp / "bus.conf").write_text(BUS_CONFIG.format(path=tmp / "bus"))

        env = {
            "PATH": "/usr/bin:/bin", "HOME": str(tmp / "home"),
            "XDG_RUNTIME_DIR": str(tmp / "runtime"),
            "LANG": "en_US.UTF-8", "LANGUAGE": language,
            "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={tmp / 'bus'}",
            "GSETTINGS_BACKEND": "keyfile", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME",
            "GNOME_SHELL_SESSION_MODE": "ubuntu", "LIBGL_ALWAYS_SOFTWARE": "1",
            "DRIVER_STEPS": json.dumps(steps), "DRIVER_OUTPUT": str(output),
            "PYTHONPATH": str(PROJECT / "src"), "PYTHONDONTWRITEBYTECODE": "1",
        }
        settings = tmp / "home/.config/glib-2.0/settings/keyfile"
        settings.parent.mkdir(parents=True)
        settings.write_text(
            f"[org/gnome/shell]\nenabled-extensions=['{UUID}', '{DRIVER}']\n"
            "welcome-dialog-last-shown-version='999'\n"
            "[org/gnome/desktop/interface]\ncolor-scheme='prefer-dark'\n"
            # The pointer starts in that corner, whose barrier can catch it.
            "enable-hot-corners=false\n"
        )

        def start(*command):
            processes.append(subprocess.Popen(
                command, env=env, stdout=log, stderr=log, start_new_session=True))
            return processes[-1]

        with (tmp / "log").open("w") as log:
            try:
                start("dbus-daemon", f"--config-file={tmp / 'bus.conf'}", "--nofork")
                time.sleep(0.5)
                if exit_status is not None:
                    start(sys.executable, PROJECT / "tests/extension/fake_systemd.py",
                          str(exit_status))
                if service is not None:
                    start(sys.executable, PROJECT / "tests/fake_service.py", socket,
                          *service)
                time.sleep(0.5)
                start("dbus-run-session", "--", "gnome-shell", "--headless",
                      "--wayland", "--no-x11", "--virtual-monitor", "1280x900")
                deadline = time.monotonic() + 90
                while not output.exists() and time.monotonic() < deadline:
                    time.sleep(0.2)
                time.sleep(0.2)
            finally:
                for process in reversed(processes):
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                wait_for_unmount(tmp)
        text = (tmp / "log").read_text(errors="replace")
        # The desktop icons (DING) complain about the empty home folder, and the shell
        # mentions it when the package is installed on this computer as well.
        # Other output can be mixed into such a line.
        harmless = ("DING", "already installed in", "will not be loaded")
        problems = [line for line in text.splitlines()
                    if any(word in line for word in (UUID, "ChargeWarden", "JS ERROR"))
                    and not any(word in line for word in harmless)]
        if not output.exists():
            raise SystemExit(f"GNOME Shell gave no result:\n{text[-6000:]}")
        result = json.loads(output.read_text())
        if "error" in result:
            raise SystemExit(result["error"])
        if problems:
            raise SystemExit("\n".join(problems))
        return result, text.count("set requested by")


def wait_for_unmount(folder):
    """Helpers of the desktop mount something there and need a moment to stop."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        mounts = [line.split()[1] for line in Path("/proc/self/mounts").open()]
        left = [mount for mount in mounts if mount.startswith(f"{folder}/")]
        if not left:
            return
        time.sleep(0.1)
    for mount in left:
        subprocess.run(["fusermount3", "-u", "-z", mount], check=False)


# Pixels below an open menu: up to the edge of the panel, or to the next row of tiles.
# check_space() compares both with GNOME's own Power Mode menu.
SPACE_LAST, SPACE_ROW = 19, 12


def check(name, seen, menu_open=True, space=SPACE_LAST, **expected):
    for key, value in expected.items():
        actual = seen[key]
        good = value in actual if key in ("message", "notes") else actual == value
        if not good:
            raise SystemExit(f"{name}: {key} is {actual!r}, expected {value!r}")
    if seen["ellipsized"] or seen["menuOpen"] != menu_open:
        raise SystemExit(f"{name}: a text is cut off or the menu is wrong: {seen}")
    if menu_open and seen["space"] != space:
        raise SystemExit(f"{name}: {seen['space']} px below the menu, not {space}")
    print("ok:", name)


def check_space():
    """The panel makes room for every line, also when the text changes."""
    for lang in ("en", "de"):
        for name, options, lines in (
            ("charging", ("--level", "62"), 1),
            ("full charge", ("--level", "62"), 2),
            ("above the limit", ("--level", "87"), {"en": 3, "de": 4}[lang]),
            ("on battery", ("--level", "78", "--on-battery", "--not-admin"), None),
        ):
            steps = [["power-mode", "below"], ["power-mode", "above"], ["open"]]
            if name == "full charge":
                steps.append(["preset", "full"])
            seen, _ = run_shell(lang, steps, options)
            for step, space in zip(seen, (SPACE_LAST, SPACE_ROW)):
                if step["reference"] != space:
                    raise SystemExit(f"Power Mode has {step['reference']} px, not {space}")
            if lines and seen[-1]["lines"] < lines:  # the exact number depends on the font
                raise SystemExit(f"{lang}, {name}: only {seen[-1]['lines']} lines")
            check(f"{lang}: space, {name}", seen[-1])

        # While the menu is open: other texts, and the slider disappears and comes back.
        steps = [["text", "\n".join(["x"] * lines)] for lines in (1, 4, 2, 3, 1)]
        steps += [["text", "word " * count] for count in (5, 12, 20, 28, 5)]
        steps += [["preset", id] for id in ("full", "full", "full", "long")]
        for place, space in (([], SPACE_LAST), ([["tile-below"]], SPACE_ROW)):
            seen, _ = run_shell(lang, [*place, ["open"], *steps])
            changes = seen[len(place) + 1:]
            if {step["lines"] for step in changes[5:10]} != {1, 2, 3, 4}:
                raise SystemExit("the texts do not have 1 to 4 lines")
            if [step["limit"] for step in changes[10:]] != [False, True, False, True]:
                raise SystemExit("the slider did not disappear and come back")
            for step in changes:
                check(f"{lang}: {space} px after {step['step'][:20]!r}", step, space=space)
                if step["spaces"] != [space]:  # in every frame
                    raise SystemExit(f"the space changed for a moment: {step['spaces']}")


def check_full_charge():
    """A second click cancels it, also with a limit that is not a preset."""
    seen, changes = run_shell("en", [
        ["open"], ["preset", "full"], ["wait", 2500], ["preset", "full"],
        ["wait", 2500], ["press", "KEY_space"], ["press", "KEY_space"],
    ], ("--level", "70", "--max", "73"))
    before, full, later, cancelled, refreshed, key_full, key_cancelled = seen
    normal = {"limit": True, "separator": True, "slider": "73%", "active": [],
              "subtitle": "Stops at 73%", "notes": "again at 68%"}
    charging = {"limit": False, "separator": False, "notes": "", "active": ["full"],
                "message": "the limit of 73% applies again"}
    check("a custom limit", before, **normal)
    check("full charge hides the slider", full, **charging)
    check("and keeps it hidden", later, **charging)
    check("a second click cancels the full charge", cancelled, **normal)
    check("and the service agrees", refreshed, **normal)
    check("the same with the keyboard", key_full, **charging, focus="full")
    check("and back", key_cancelled, **normal, focus="full")
    if changes:
        raise SystemExit("cancelling a full charge must not set limits")

    seen, _ = run_shell("en", [["open"], ["preset", "full"], ["panel"], ["open"]],
                        ("--level", "70", "--on-battery"))
    check("full charge on battery", seen[-1], limit=False, separator=True,
          message="when you connect", active=["full"])
    if "again at" in seen[-1]["notes"]:
        raise SystemExit("the line about charging again is still there")


def check_other_laptops(shot):
    """Laptops that keep the limit themselves, and those that can't."""
    normal = {"active": ["long"], "limit": True}
    for lang, only, untested, own, link in (
        ("en", "Your laptop only supports 80%, not 60%.", "Not tested yet",
         "Your laptop decides", "Tell us"),
        ("de", "Ihr Laptop unterstützt nur 80\u00a0%, nicht 60\u00a0%.",
         "noch nicht getestet", "Ihr Laptop entscheidet", "Melden"),
    ):
        seen, _ = run_shell(lang, [["open"], ["preset", "long"], ["wait", 2500],
                                   shot(f"other-laptop-{lang}"), ["preset", "everyday"],
                                   ["wait", 2500], ["link"]],
                            ("--laptop", "lg", "--level", "80"))
        check(f"{lang}: the laptop uses another limit", seen[3], message=only,
              notes=untested, **normal)
        check(f"{lang}: and decides when to charge again", seen[3], notes=own)
        if only in seen[5]["message"] or not (seen[5]["link"] or "").startswith(link):
            raise SystemExit(f"wrong for 80%: {seen[5]}")
        check(f"{lang}: the link closes the panel", seen[6], menu_open=False,
              opened="https://github.com/eldarrr21/chargewarden/issues/new"
              "?template=new-laptop.yml")
        for name, laptop, warning in (("TLP", "dell", "tlp"), ("GNOME", "thinkpad", "gnome")):
            seen, _ = run_shell(lang, [["open"], shot(f"warning-{warning}-{lang}")],
                                ("--laptop", laptop, "--warning", warning))
            check(f"{lang}: warning about {name}", seen[-1], message=name, notes="75")

    seen, _ = run_shell("en", [["open"], ["preset", "full"], ["wait", 2500],
                               ["preset", "full"], ["wait", 2500], ["panel"], ["tile"]],
                        ("--laptop", "thinkpad", "--level", "70", "--max", "73"))
    check("other laptop: full charge", seen[2], active=["full"], limit=False,
          message="the limit of 73% applies again")
    check("other laptop: cancelled", seen[4], limit=True, subtitle="Stops at 73%")
    check("other laptop: off", seen[6], menu_open=False, subtitle="Off", checked=False)


def check_colors():
    """A preset is grey only under the pointer or when chosen with the keyboard."""
    drag = ["drag", 0.667, 0.999]
    for name, path, last in (
        ("straight down", [("long", 0.5, 0.5), ("everyday", 0.5, 0.5),
                           ("full", 0.5, 0.5), ("slider", 0.667, 0.5)], "full"),
        ("out to the side", [("everyday", 0.5, 0.5), ("everyday", -0.3, 0.5),
                             ("slider", -0.3, 0.5), ("slider", 0.667, 0.5)], "everyday"),
        ("from below", [("menu", 0.5, 1.1), ("slider", 0.667, 0.5)], None),
    ):
        seen, _ = run_shell("en", [["open"], *(["move", *step] for step in path), drag,
                                   ["press", "KEY_Left"], ["wait", 500]],
                            ("--level", "80"))
        for (target, x, _), step in zip(path, seen[1:-3], strict=True):
            on = [target] if target in ("long", "everyday", "full") and x > 0 else []
            check(f"{name}: pointer at {target} {x}", step, colored=on, hovered=on)
        check(f"{name}: before the drag", seen[-4], focus=last)
        check(f"{name}: after the drag", seen[-3], colored=[], focus="slider",
              subtitle="Stops at 95%")
        check(f"{name}: the arrow keys move the slider", seen[-1], colored=[],
              focus="slider", slider="91%")

    # The pointer stays outside.
    seen, _ = run_shell("en", [
        ["open"], ["move", "menu", 0.5, 1.1], ["key", "KEY_Up"], ["press", "KEY_Up"],
        ["press", "KEY_space"], ["press", "KEY_Down"], ["press", "KEY_Down"],
    ], ("--level", "80"))
    for step, chosen, active in (
        (seen[2], "full", ["everyday"]), (seen[3], "everyday", ["everyday"]),
        (seen[4], "everyday", ["everyday"]), (seen[5], "full", ["everyday"]),
    ):
        check(f"keyboard: {step['step']}", step, colored=[chosen], focus=chosen,
              active=active)
    check("keyboard: back to the slider", seen[6], colored=[], focus="slider")


def main():
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)

    def shot(name):
        return ["shot", str(out / f"{name}.png")]

    for lang, stops, paused, above, again, off in (
        ("en", "Stops at {}%", "protected", "above your limit of 60%", "again at 55%",
         ("Off", "The limit is off")),
        ("de", "Stoppt bei {}\u00a0%", "geschützt", "Grenze von 60\u00a0%",
         "wieder ab 55\u00a0%", ("Aus", "Die Grenze ist aus")),
    ):
        seen, _ = run_shell(lang, [["open"], shot(f"menu-{lang}")], ("--level", "80"))
        check(f"{lang}: protected", seen[-1], message=paused, active=["everyday"],
              subtitle=stops.format(80), checked=True)
        seen, _ = run_shell(lang, [["open"], ["preset", "long"],
                                   shot(f"above-limit-{lang}")])
        check(f"{lang}: above the limit", seen[-1], message=above, notes=again,
              active=["long"], colored=[], subtitle=stops.format(60))
        seen, _ = run_shell(lang, [["open"], shot(f"off-{lang}")],
                            ("--level", "87", "--off"))
        check(f"{lang}: off", seen[-1], subtitle=off[0], message=off[1], notes="",
              active=[], checked=False)
        seen, _ = run_shell(lang, [["open"], ["preset", "full"], shot(f"full-{lang}")],
                            ("--level", "62", "--max", "73"))
        check(f"{lang}: full charge", seen[-1], message="73", active=["full"],
              limit=False, separator=False, notes="", colored=[])
        for name, options in (
            ("battery", {"service": ("--level", "78", "--on-battery", "--not-admin")}),
            ("not-running", {"service": None, "exit_status": 0}),
            ("unsupported", {"service": None, "exit_status": 3}),
            ("no-driver", {"service": None, "exit_status": 4}),
        ):
            seen, _ = run_shell(lang, [["open"], shot(f"{name}-{lang}")], **options)
            check(f"{lang}: {name}", seen[-1], controls=name == "battery",
                  checked=name == "battery", sensitive=name != "battery",
                  message={"unsupported": "ChargeWarden", "no-driver": "acpi-call-dkms"}
                  .get(name, ""))
            if bool(seen[-1]["link"]) != (name == "unsupported"):
                raise SystemExit(f"{name}: wrong link {seen[-1]['link']!r}")

    seen, changes = run_shell("en", [
        ["open"], ["drag", 0.667, 0.999], ["key", "KEY_Left"], ["wait", 1000],
        ["preset", "full"], ["preset", "everyday"], ["reenable"], ["open"],
    ])
    _, drag, key, pause, full, everyday, _, opened = seen
    check("one change per drag", drag, slider="95%", subtitle="Stops at 95%",
          notes="again at 90%", active=[], message="charger is connected"
          if "charger is connected" in drag["message"] else "Charging. It will stop")
    check("key", key, slider="91%")
    check("key: sent after a pause", pause, slider="91%", subtitle="Stops at 91%")
    check("full charge", full, active=["full"], checked=True, limit=False)
    check("a preset cancels the full charge", everyday, active=["everyday"],
          message="above your limit of 80%", limit=True, separator=True)
    check("works after disabling and enabling", opened, active=["everyday"])
    if changes != 3:
        raise SystemExit(f"{changes} changes were sent instead of 3")
    print("ok: exactly 3 changes sent")

    seen, _ = run_shell("en", [
        ["panel"], ["tile"], ["tile"], ["tile"], ["open"], ["preset", "long"],
        ["panel"], ["tile"], ["open"], ["drag", 0.222, 0.667],
    ])
    _, off, on, _, opened, preset, _, _, _, drag = seen
    check("a click on the tile turns the limit off", off, menu_open=False,
          subtitle="Off", checked=False, active=[])
    check("and on again", on, menu_open=False, subtitle="Stops at 80%", checked=True)
    check("off with the menu open", opened, subtitle="Off", active=[], slider="80%")
    check("a preset turns it on", preset, subtitle="Stops at 60%", checked=True,
          active=["long"])
    check("the slider turns it on", drag, subtitle="Stops at 80%", checked=True)

    check_other_laptops(shot)
    check_space()
    check_full_charge()
    check_colors()

    refused = "could not be saved"
    seen, _ = run_shell("en", [["open"], ["preset", "long"], ["panel"], ["tile"]],
                        ("--level", "87", "--full-disk"))
    for name, step in (("preset", seen[1]), ("tile", seen[3])):
        check(f"refused change with the {name}", step, message=refused, checked=True,
              subtitle="Stops at 80%", active=["everyday"], slider="80%")

    # As slow as the real laptop. The menu must not wait for it.
    clicks = [
        ["time", "Stops at 95%", "slider", 0.667, 0.999],
        ["time", "Stops at 80%", "everyday"],
        ["time", "Charging to 100% once", "full"],
        ["time", "Stops at 60%", "long"],
    ]
    seen, _ = run_shell("en", [
        ["open"], *clicks, ["wait", 10000], ["wait", 5000],
        ["drag", 0.222, 0.999], ["hold", 0.999, 0.5, 6000], ["wait", 2000],
        ["preset", "long"], ["panel"], ["time", "Off", "tile"],
        ["time", "Stops at 60%", "tile"],
    ], ("--level", "87", "--slow"))
    for step in seen:
        if step["step"].startswith("time"):
            if step["ms"] is None or step["ms"] >= 100:
                raise SystemExit(f"too slow: {step}")
            print(f"ok: {step['ms']:.0f} ms for {step['step']}")
    before, after = seen[5], seen[6]
    if after["renders"] != before["renders"]:
        raise SystemExit("a refresh without news updated the menu")
    print("ok: a refresh without news does not touch the menu")
    held = next(step["held"] for step in seen if step.get("held"))
    if held != {"moved": True, "steady": True}:
        raise SystemExit(f"the menu changed while the slider was held: {held}")
    print("ok: nothing moves while the slider is held, also when the battery changes")


if __name__ == "__main__":
    main()
