# ChargeWarden: battery charge limiter for Linux

Open source app that lets Linux users, Ubuntu first, set a min and max battery
charge level to extend battery life. The package name is `chargewarden`.

- **Max:** stop charging at or above this level.
- **Min:** start charging again at or below this level. It does NOT stop the
  battery from draining when unplugged. Say so clearly in the UI and README.
- **Goal:** one app for many laptop brands. Board `8BA5` uses the HP backend, every
  other laptop with `charge_control_end_threshold` the sysfs backend.

## Test laptop

- HP 255 15.6 inch G10 Notebook PC, board `8BA5`
- Ubuntu, kernel 7.0.0-44-generic, Secure Boot disabled
- No `charge_control_*` or `charge_behaviour` files in `/sys/class/power_supply/BAT*/`
- No battery setting in `hp-bioscfg`
- `acpi-call-dkms` is installed and provides `/proc/acpi/call`

## HP firmware interface (verified on board 8BA5)

Write the call as text to `/proc/acpi/call`, then read the reply from the same
file. The reply contains null bytes: strip them. Both steps need root. Hold a
lock around write plus read, because the file is shared.

| Purpose | Call | Reply |
|---|---|---|
| Read mode | `\_SB.WMID.GBCO` | `[0x0, 0x4, {MODE, 0xff, 0x00, 0x00}]` |
| Stop charging | `\_SB.WMID.SBCO 0 5 0 0` | `[0x0, 0x0, {0x00, 0x00, 0x00, 0x00}]` |
| Allow charging | `\_SB.WMID.SBCO 0 0 0 0` | expected to start with `[0x0,` (reply not recorded) |

MODE when reading:

- `0x01`: charging allowed and charging (seen on 8BA5)
- `0x04`: charging stopped (seen on 8BA5)
- `0x00`: charging allowed (from other projects)
- `0x03`: meaning unknown. Seen on 8BA5 about 4 seconds after charging was allowed, and
  after a start
- `0x02`: usually running on battery (from another project)
- Anything else: unknown. Do not act on it, log it.

Read values and write values use different numbers. Never write back a value that
was read.

### Test result, 2026-12-24

| Phase | MODE | status | energy_now |
|---|---|---|---|
| Stopped | 0x04 | Not charging, 0 W | 37271000 |
| Allowed for 3 min | 0x01 | Charging, 7.4 W | 37698000 |
| Stopped for 3 min | 0x04 | Not charging, 0 W | 37698000 |

### Service and CLI on real hardware, board 8BA5, 2026-12-24

Passed: stop at max, raise max, lower max, `full`, `reset`, and Ctrl+C (charging is
allowed again).

Replugging the charger clears the stop mode: the firmware charges again. With
polling only, that lasted until the next poll (about 20 seconds).

Kernel events on replug, seen with `udevadm`:

| Time | Event |
|---|---|
| 0 s | BAT0 change |
| 0.3 s | ACAD change |
| about 3 s | BAT0 change, twice |

The charger is called `ACAD`, the battery `BAT0`.

Replug with kernel events: passed three times at 89% with limits 75 to 80. Each
time the firmware reported charging allowed right after the charger was connected,
and a single write stopped it again. The checks after 2 and 5 seconds found nothing
to correct.

### Install, crash and reboot on real hardware, board 8BA5, 2026-12-24

Passed: installing with `packaging/install.sh`, a killed service (charging is allowed,
then the service starts again), and a reboot (the service starts by itself and applies
the limits).

### Uninstall and .deb package on real hardware, board 8BA5, 2026-12-24

Passed: `packaging/uninstall.sh` (charging is allowed again), and the .deb package:
install, status, remove (charging is allowed again) and reinstall. The tests on GitHub
Actions pass.

After switching from `install.sh` to the .deb in the same terminal, bash still looked
for `/usr/local/bin/chargewarden`. `hash -r` or a new terminal fixes that.

### Update, GNOME menu and speed on real hardware, board 8BA5, 2026-12-24

Passed, reported by the user: the update of the .deb from 0.1.0 to a first 0.2.0 build
kept the limits, and the menu works after logging out and in. That build had no on/off
switch and answered only after the firmware call.

| Step | Time on 8BA5 |
|---|---|
| Request over the socket | below 1 ms |
| Reading `ACAD/online` | about 50 ms, every time |
| Reading `BAT0` | below 1 ms |
| Reading the mode (GBCO) | about 3 ms |
| Writing the mode (SBCO) | 0.4 to 1.0 s |
| Battery event after charging was allowed | about 4 s after the write |

The later 0.2.0 build with the faster menu, the on/off switch and the check marks also
passed, reported by the user. So did cancelling a full charge with a second click, and
the fix for the preset that stayed grey, and the space below the menu with messages of
several lines.

Not possible to speed up: the write and the battery event. So the service answers before
the write, and the menu does not wait for the answer.

With fake hardware as slow as this, from a click to the screen: 1.2 s before, below 20 ms
now. The service starts the write about 0.16 s after a request. If another write is
running, it has to wait for that first: up to about 1.2 s.

### Update to 0.3.0 on real hardware, board 8BA5, 2026-12-24

Passed, reported by the user: all eight checks of section 12 in `docs/hardware-tests.md`,
including that "off" survives a reboot. This tests the HP backend only, not the sysfs
backend.

### Not tested yet on 8BA5

The sleep and shutdown tests are skipped for now. Do not claim that they work.

- Does the stop mode survive sleep? (After a reboot or shutdown it does not matter:
  stopping the service allows charging.)
- Does the laptop charge past max while asleep or shut down?

The steps are in `docs/hardware-tests.md`.

Another HP model also cleared the stop mode on unplugging. Do not rely on it staying.

## Safety rules (do not break these)

1. The only `SBCO` mode values allowed anywhere in the code are `0` and `5`.
   Another project reports that `6` and `7` trigger ship/storage modes that can
   leave the battery disabled. Enforce this in code and with a test.
2. Enable the HP backend only on boards in an allowlist. It starts with `8BA5`. These
   boards never use the sysfs backend. The sysfs backend has no list.
3. Never write to embedded controller registers directly.
4. If the battery level can't be read, allow charging.
5. HP backend: stopping, uninstalling or crashing must end with charging allowed
   (`ExecStopPost` in the systemd unit), because it blocks charging completely.
   Sysfs backend: "off", a stop by hand and uninstalling remove the limit. It stays set
   after a crash, for a shutdown or reboot, and during an update.
6. The GUI and CLI never run as root. Only the service touches the hardware.
7. Tests must never touch `/proc/acpi/call` or real `/sys` files. Use fakes.
8. **Claude: never run a command that writes to `/proc/acpi/call` or needs sudo
   yourself. Show it to the user, explain it, and let them run it.**

## Structure

```
src/chargewarden/policy.py            pure decision logic
src/chargewarden/backends/base.py     is_supported(), get_status(), apply()
src/chargewarden/backends/hp_acpi.py  HP backend
src/chargewarden/backends/sysfs.py    standard kernel files, one battery at a time
src/chargewarden/detect.py            which backend, tested models, link to the form
src/chargewarden/conflicts.py         notices TLP and GNOME's own limit
src/chargewarden/config.py            load, validate, save
src/chargewarden/power.py             battery level and charger state
src/chargewarden/uevents.py           battery and charger events from the kernel
src/chargewarden/control.py           socket between the service and its clients
src/chargewarden/daemon.py            main loop and the logic for the HP backend
src/chargewarden/limit_daemon.py      the same for the sysfs backend, after_stop()
src/chargewarden/cli.py               status, on, off, set, full, reset
extension/                            GNOME Shell extension, only in the .deb
packaging/                            systemd units, install and uninstall
packaging/build-deb.sh, packaging/deb/  .deb package, built with dpkg-deb only
.github/                              tests, .deb on version tags, issue template
docs/hardware-tests.md                checklist for the real laptop
tests/
tests/fake_drivers.py                 behaves like the kernel drivers of each brand
tests/extension/try_in_shell.py       the menu in a separate GNOME Shell, fake hardware
tests/extension/try_in_containers.sh  the same with other GNOME versions, in Docker
```

Python 3, standard library only for the service and CLI. GTK4 with libadwaita for
a later GUI. Config in `/etc/chargewarden/config.toml`.

## Packaging

- `install.sh` uses `/usr/local` and `/etc/systemd/system`, the .deb uses `/usr`. Both
  use `/etc/chargewarden`. Each refuses to install next to the other.
- `acpi-call-dkms` is only suggested: other laptops don't need it, and a module that
  can't be built would break the installation.
- `ExecCondition` runs `daemon.py --check`. On an unsupported laptop (exit code 3) or an
  `8BA5` without acpi_call (4), systemd skips the service, which is not a failure.
- `/run/chargewarden-update` exists while a new version is installed. It tells
  `--after-stop` to keep a limit in the kernel files.
- The version is in `src/chargewarden/__init__.py`, `pyproject.toml` and
  `extension/metadata.json`. A tag `vX.Y.Z` must match it. It creates a draft
  release, which is published by hand.

## Sysfs backend

- Not tested on any real laptop yet. `TESTED_MODELS` in `detect.py` is empty. Add a model
  only after a report that it works.
- Max is written first if it is at least 5 above the current min, otherwise min. This one
  rule suits ThinkPad (refuses min above max) and Dell (moves the value silently).
- Afterwards the values are read back. If max is wrong, it is written last: MSI keeps min
  and max in one number.
- A refused max (EINVAL): try 80, because LG only accepts 80 and 100.
- No limit is 0 and 100. If the driver raises the 0 (Dell: 50), min becomes 95, or the
  battery would only be charged below 50.
- Dell uses the levels only with `charge_types` "Custom". The old type is saved in
  `/var/lib/chargewarden/charge_types.json` before the change, and only deleted there
  after it was restored.
- The service writes only if the driver reports something else than after the last write.
  Unreadable is no evidence: write once, then again only after sleep or a replug.
- While off it writes nothing, so that other programs can set a limit.
- Two batteries get the same limits, and an error of one does not stop the other.
- The status has extra keys: `cap` (the real values), `has_min`, `warnings`, `tested`,
  `report_url`. The HP status does not have them, so its CLI output and menu stay as
  they were.

## Behaviour of the HP backend

- Defaults: min 75, max 80. Require `min <= max - 5`.
- On AC and level >= max: STOP. Level <= min: ALLOW. In between: KEEP.
- KEEP needs a remembered state. After a start with a level between min and max,
  use the mode the firmware reports.
- When the user changes the limits and the level is below the new max: ALLOW right
  away, even between min and max. On battery this takes effect when the charger is
  connected. Setting the same limits again changes nothing.
- On battery: no action needed.
- Off (`enabled = false` in the config): always ALLOW, the limits are only remembered.
  It stays off after a reboot. `set`, `full` and `reset` turn the limit on.
- A change is saved and decided first, then the client gets its answer, then `check()`
  makes the firmware call. Errors of that call are in the next status.
- Check every 20 to 30 seconds, and on every battery or charger event from the
  kernel (netlink uevents, only messages sent by the kernel). The regular check is
  the fallback and must work without events.
- When the charger is connected, and after sleep: write the wanted mode at once,
  then check again after about 2 and 5 seconds.
- `chargewarden-resume.service` sends SIGUSR1 after waking up, which means: check
  now. The service itself recognises sleep by the clock.
- Otherwise write only when the read mode differs from the wanted one. Writing can
  cause a battery event, so anything else could become an endless loop. If the read
  mode is unclear or unreadable, write a new wanted mode once.
- At most 10 repeated writes of the same mode between two regular checks, in case
  the firmware does not keep it.
- After a change the CLI asks for the status again, which comes after the firmware
  call, and waits up to 5 seconds for the battery status to match.
- Before sleep: decide after the sleep test. Option: stop charging before sleep.
- `full` allows one charge to 100 percent, then returns to the limits. `on`, `off`,
  `set` and `reset` cancel it.
- TLP's and GNOME's own charge limit can't affect this laptop, so there is no warning.

## GNOME extension

- GNOME 46 to 50. Declare a version only if all of `try_in_shell.py` passes with it.
  47 to 50 ran in containers on 2026-12-24, not in a real login. In that test the pointer
  must not start in the hot corner, see `driver/extension.js`.
- One "Battery limit" tile in Quick Settings, no icon in the top bar,
  and GNOME's own battery button stays as it is.
- Only talks to the control socket, asynchronously. The one exception: it reads the exit
  code of `ExecCondition` from systemd, to recognise an unsupported laptop.
- Clicking the tile turns the limit on or off, the arrow opens the menu. If there is
  nothing to switch, or the service refuses, the menu opens and says why.
- The menu shows a change at once: `predict()` in `messages.js` follows the rules of
  `daemon.py`, and a test compares both. A refused change goes back to the old value.
- While the slider is used, nothing in the menu is updated. A refresh without news does
  not touch it either.
- While a full charge is active, the slider, its separator and the line "Starts charging
  again" are hidden. A second click on "Charge fully once" sends `on`, which cancels it
  and keeps the limits, also custom ones.
- A preset is grey only under the pointer or when chosen with the keyboard. GNOME gives
  the row under the pointer the key focus and leaves it there. A drag of the slider grabs
  the input, and GNOME returns the focus afterwards, which made that row active again. So
  the slider takes the key focus when a drag begins.
- The active preset has only a check mark, no background: that looks like the hover color.
- Quick Settings asks for the height of a menu without a width, and wrapped text then
  counts as one line. `WrappingMenuLayout` answers for the real width. No fixed heights
  or margins. The shell test compares the space below with GNOME's Power Mode menu.
- Min is always max minus 5. The slider sends on release, or after a short pause with
  the keyboard or wheel. It asks for the status only while Quick Settings is open.
- Texts are in `translations.js` (English and German), not gettext, so that the .deb
  still builds with `dpkg-deb` only.

## Milestones

1. `policy.py` with tests for exactly min, exactly max and in between
2. HP backend with a fake call file in the tests
3. Config, daemon, systemd unit
4. CLI
5. Install and uninstall scripts, then the open sleep, replug, reboot and shutdown
   tests on the real laptop
6. README, license, GitHub Actions, .deb
7. GNOME Shell extension (v0.2.0)
8. sysfs backend (v0.3.0), then the GUI
9. Propose board `8BA5` for the charge control list in the Linux `hp-wmi` driver

Finish and test one milestone before starting the next.

## Related projects

- https://github.com/kralonur/hp-charge-limit-rs (HP, Rust, GUI, MIT/Apache)
- https://github.com/zarmeza/hp-charge-limit (HP, Bash, no license file found: do not copy code)
- https://github.com/shidqifa1/hp14s-batcare (HP 14s, no license file found: do not copy code)
- https://github.com/ooooze/batctl (many brands, terminal, MIT)
- Kernel: `drivers/platform/x86/hp/hp-wmi.c`, charge control since Linux 7.4
