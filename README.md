# ChargeWarden

Limits how far your laptop battery charges on Linux, to extend battery life.

A lithium battery ages faster when it is kept full. If your laptop is usually
plugged in, ChargeWarden stops charging at a level you choose, 80% by default.

> [!IMPORTANT]
> **Only one laptop is tested so far: the HP 255 15.6 inch G10 (board `8BA5`), on
> Ubuntu 24.04.** Many laptops from other brands should work too, but nobody has tried
> them yet. If you do, please [tell us whether it works](#report-your-laptop).

ChargeWarden was built with the help of [Claude Code](https://claude.com/claude-code),
an AI coding tool. The code is tested automatically, and on the HP 255 G10 by hand.

| English | German |
|---|---|
| ![Menu in English: the battery is protected, charging is paused at 80%](docs/images/menu-en.png) | ![The same menu in German](docs/images/menu-de.png) |

## What min and max mean

- **Max:** charging stops at or above this level.
- **Min:** charging starts again at or below this level.

**Min does not stop the battery from draining.** When the charger is unplugged, the
battery drains below min, as on any laptop. Min only matters while the charger is
connected: with limits of 75 and 80, a battery at 78% is not topped up until it has
dropped to 75%. This avoids constant short charges.

Min must be at least 5 below max. The defaults are 75 and 80.

## Supported laptops

| Laptop | How | State |
|---|---|---|
| HP 255 15.6 inch G10 (board `8BA5`) | firmware call | **tested** |
| Lenovo ThinkPad | kernel files | not tested yet |
| Dell | kernel files | not tested yet |
| ASUS | kernel files, only max | not tested yet |
| Framework | kernel files | not tested yet |
| System76 | kernel files | not tested yet |
| Huawei | kernel files | not tested yet |
| MSI | kernel files | not tested yet |
| Samsung Galaxy Book | kernel files, only max | not tested yet |
| LG gram | kernel files, only 80% or 100% | not tested yet |
| Toshiba, Dynabook | kernel files, only 80% or 100% | not tested yet |
| Fujitsu | kernel files, only max | not tested yet |
| Other HP laptops | none | not supported, unless the kernel has the files |

Not every model of a brand has the kernel files. This shows whether yours has them:

    ls /sys/class/power_supply/*/charge_control_end_threshold

If it prints a file, ChargeWarden uses it. No list of models is needed, because the
laptop itself keeps the limit. If it says "No such file or directory", ChargeWarden
can't limit your battery yet, unless you have the HP 255 G10. Installing it does no
harm: it says so and does nothing.

Some laptops only support certain limits. ChargeWarden then shows the real one, such as
"Your laptop only supports 80%, not 60%." Laptops with only a max decide themselves when
to start charging again.

## Install

You need Ubuntu 24.04 or another Debian-based system with systemd and Python 3.11 or
newer.

Choose one of the two ways. They can't be installed together, and each one refuses
to install next to the other.

### With the .deb package

Download the `.deb` file from the [releases page](../../releases), then run this in
the download folder:

    sudo apt install ./chargewarden_*_all.deb

**On the HP 255 G10** (`cat /sys/class/dmi/id/board_name` prints `8BA5`), use this
command instead. It also installs the driver that only this laptop needs:

    sudo apt install acpi-call-dkms && sudo apt install ./chargewarden_*_all.deb

This is only tested with Secure Boot disabled. With Secure Boot, the driver has to be
signed with a key that your laptop trusts. Other laptops don't need this driver.

### From source

In a copy of this repository. On the HP 255 G10, run `sudo apt install acpi-call-dkms`
first.

    sudo packaging/install.sh

Run `install.sh` again to update.

### Switch from source to the package

Run `sudo packaging/uninstall.sh`, then install the package. Your settings are kept.
If the terminal then still looks for `/usr/local/bin/chargewarden`, run `hash -r` or
open a new terminal.

## Menu in the top right corner

The .deb package contains an extension for GNOME that adds a "Battery limit" tile to
the Quick Settings menu, in English and German.

**The menu needs GNOME 46 to 50, as in Ubuntu 24.04 to 26.04.** On other GNOME versions
and other desktops, the service and the commands below still work without it. To see
your version, run `gnome-shell --version`. GNOME 46 is tested on a real laptop, 47 to 50
only automatically, in a separate GNOME Shell with fake hardware.

To turn it on after installing the package:

1. **Log out and back in**, so that GNOME finds the extension.
2. Run this in a terminal, without `sudo`:

       gnome-extensions enable chargewarden@eldarrr21.github.io

   Or open the Extensions app and switch on ChargeWarden. The app is in the package
   `gnome-shell-extension-prefs`.

Each user of the laptop does this once. After an update of the package, log out and
in again to get the new version of the menu.

Click the tile to turn the limit on or off. Off means normal charging to 100%: the tile
is grey and says "Off". Your limit is remembered, and off stays off after a restart
until you turn it on again.

Click the arrow on the tile to open its menu. A check mark shows the active choice.
Choosing a limit also turns it on:

- **Longest battery life** stops at 60%, **Everyday** at 80%.
- **Charge fully once** charges to 100%, then the previous limit applies again.
  Click it again to cancel, or choose another limit. The slider is hidden meanwhile.
- The slider sets any limit from 50% to 95%. The menu always sets min to 5 below max.
  Use `chargewarden set` for other combinations.

The menu shows your choice at once. The battery itself follows a few seconds later.

If the battery is above the limit you choose, charging is paused. The battery only goes
down when you use the laptop without the charger:

| English | German |
|---|---|
| ![Menu in English: the battery is at 87%, above the limit of 60%](docs/images/above-limit-en.png) | ![The same menu in German](docs/images/above-limit-de.png) |

While charging fully once:

| English | German |
|---|---|
| ![Menu in English: charging to 100% once, then the limit of 73% applies again](docs/images/full-en.png) | ![The same menu in German](docs/images/full-de.png) |

With the limit turned off:

| English | German |
|---|---|
| ![Menu in English: the limit is off, the tile is grey](docs/images/off-en.png) | ![The same menu in German](docs/images/off-de.png) |

Changing the limit needs a user in the `sudo` group, as with the commands.

## Commands

Run them without `sudo`. Every user can see the status. Changing something needs a
user in the `sudo` group.

| Command | What it does |
|---|---|
| `chargewarden status` | Show the battery, the limits and the charging state |
| `chargewarden off` | Turn the limit off: charge to 100%, also after a restart |
| `chargewarden on` | Turn the limit on again, with the limits set before |
| `chargewarden set 75 80` | Set min and max |
| `chargewarden full` | Charge to 100% once, then return to the limits |
| `chargewarden reset` | Go back to 75 and 80 |

`set`, `full` and `reset` also turn the limit on. `on`, `off`, `set` and `reset` cancel a
full charge.

Example:

    $ chargewarden status
    Battery:   80% (Not charging)
    Charger:   connected
    Limit:     on
    Limits:    min 75%, max 80%
    Charging:  stopped, starts again at 75% or below

After `set`, the battery charges right away if it is below the new max, even if it is
above min.

The limits are stored in `/etc/chargewarden/config.toml`. If something does not work,
look at the log of the service:

    journalctl -u chargewarden

## When the limit stays and when it ends

This depends on how your laptop is controlled:

| | HP 255 G10 | Laptops with the kernel files |
|---|---|---|
| Who stops charging | ChargeWarden | the laptop itself |
| `chargewarden off`, stopping the service, uninstalling | charges to 100% | charges to 100% |
| Shutdown, reboot, crash | charges to 100% until ChargeWarden runs again | the limit stays set |
| Update of ChargeWarden | charges for a moment | the limit stays set |

**Dual boot with Windows:** on laptops with the kernel files, the limit can stay active
in Windows, and also after you have deleted Linux. Run `chargewarden off` to remove it.

On Dell laptops the limits only work with the charge type "Custom". ChargeWarden turns
it on and remembers the old one in `/var/lib/chargewarden`. Turning the limit off,
stopping the service or uninstalling restores it.

## Known limitations

- **HP 255 G10: the limit may not hold during sleep and shutdown.** Neither is tested
  yet. ChargeWarden can't act while the laptop sleeps or is off, and it allows charging
  when the laptop shuts down. With the charger connected, the battery may charge past
  max, up to 100%. After waking up or starting, the limits apply again, but a battery
  above max is not discharged.
- HP 255 G10: after you connect the charger, the battery may charge for a moment before
  ChargeWarden stops it again.
- Other laptops: whether the limit holds during sleep and shutdown depends on the laptop.
- TLP and GNOME ("Preserve Battery Health") can set a charge limit too. Use only one of
  them. ChargeWarden shows a warning, but does not change their settings.
- The menu only works with GNOME 46 to 50, and `install.sh` does not install it.

## Uninstall

If you installed the package:

    sudo apt remove chargewarden

Use `sudo apt purge chargewarden` to delete your settings as well.

If you installed from source:

    sudo packaging/uninstall.sh

Your settings stay in `/etc/chargewarden`. The script shows how to delete them.

Either way, the battery charges normally again afterwards. If it does not, unplug the
charger and connect it again.

## Report your laptop

Open a [new issue](../../issues/new?template=new-laptop.yml). It asks whether
ChargeWarden works or doesn't work, for the model, the kernel version and the output of
a few commands that only read information. "It works" is just as useful as a problem:
that is how a model gets from "not tested yet" to "tested".

**HP laptops: please do not add your board to the code or write to `/proc/acpi/call` just to try
it.** The same call can do something else on another laptop, and some firmware modes
reportedly leave the battery disabled.

## How it works

A small service checks the battery about every 25 seconds, and at once when the
charger is connected. Only the service runs as root.

- On the HP 255 G10 it switches charging on and off through a firmware call. When the
  service stops or crashes, it allows charging again.
- On other laptops it writes min and max to `charge_control_start_threshold` and
  `charge_control_end_threshold` in `/sys/class/power_supply`, and the laptop does the
  rest. The service reads them back and writes them again if something changed them.

## Development

The service and the commands use only the Python standard library. The tests never
touch the hardware:

    PYTHONPATH=src python3 -m unittest discover -s tests

The tests of the GNOME extension need `gjs` and are skipped without it. To try the
whole menu with fake hardware in a separate, invisible GNOME Shell, and to save new
screenshots:

    python3 tests/extension/try_in_shell.py OUTPUT_DIR

The same with a newer GNOME version, in a Docker container without network:

    tests/extension/try_in_containers.sh OUTPUT_DIR 26.04

`packaging/build-deb.sh` builds the package in `dist/`. Pushing a tag such as `v0.1.0`
builds it on GitHub and adds it to a draft release. The tag must match the version in
`src/chargewarden/__init__.py` and `pyproject.toml`.

The checklist for tests on a real laptop is in
[docs/hardware-tests.md](docs/hardware-tests.md).

## License

[MIT](LICENSE)
