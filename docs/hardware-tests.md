# Hardware test checklist

For board 8BA5, after `sudo packaging/install.sh`. Write down what you see: some
results are unknown, and those decide what the app has to do before sleep and
shutdown.

## Results

| Test | Board 8BA5 |
|---|---|
| 1. After installing | passed, 2026-12-24 |
| 2. Killed service | passed, 2026-12-24 (optional hang test: no result recorded) |
| 3. to 5. Sleep | **not tested** |
| 6. Reboot | passed, 2026-12-24 |
| 7. Shutdown | **not tested** |
| 8. Uninstall | passed, 2026-12-24 |
| 9. The .deb package | passed, 2026-12-24: install, status, remove, reinstall |
| 10. Update and GNOME menu | passed, 2026-12-24: the update from 0.1.0 kept the limits, and the menu works after logging out and in |
| 11. Speed, on and off | passed, 2026-12-24: the speed, the on/off switch, the check marks, cancelling a full charge, the grey preset and the space below the menu. "Off" after a reboot: passed with 0.3.0, see 12 |
| 12. Update to 0.3.0 | passed, 2026-12-24: all eight checks, including "off" after a reboot |
| 13. Laptops with the kernel files | not on this laptop |

The boxes below stay empty, so that the list can be used for other laptops.

## Before you start

Follow the log in a second terminal:

    journalctl -u chargewarden -f -o short-precise

"Stopped state" below means: charger connected, battery at or above max, and
`chargewarden status` shows `stopped`. If the battery is too low for that, choose
lower limits with `chargewarden set`.

## 1. After installing

- [ ] `chargewarden status` works without sudo and shows no `Problem:` line
- [ ] `systemctl is-enabled chargewarden chargewarden-resume` says `enabled` twice
- [ ] Replug the charger: `applied again` appears right away

## 2. Killed service

Start in the stopped state.

- [ ] `sudo systemctl kill --kill-whom=main --signal=SIGKILL chargewarden`
- [ ] The log shows `charging allowed` right after the kill
- [ ] About 5 seconds later the service starts again and stops charging
- [ ] `sudo systemctl stop chargewarden`: the log shows `charging allowed`, and the
      battery charges
- [ ] `sudo systemctl start chargewarden`: charging stops again

Optional, takes up to 4 minutes, a service that hangs:

- [ ] `sudo systemctl kill --kill-whom=main --signal=SIGSTOP chargewarden`
- [ ] The log shows `Watchdog timeout`, then `charging allowed`, then a new start

## 3. Sleep in the stopped state

- [ ] Note the level, then sleep for at least 30 minutes with the charger connected
- [ ] After waking up, `woke up from sleep` and `applied again` appear right away
- [ ] Note what `firmware reported:` says. `stopped`: the mode survived the sleep.
      `allowed`: it did not
- [ ] Note the level again. Did it rise?

## 4. Sleep while charging

- [ ] Set limits so that the battery is charging and max is about 5% above the level
- [ ] Sleep for at least 45 minutes with the charger connected
- [ ] Note the level after waking up. Above max means that it charges past max while
      asleep

## 5. Charger connected during sleep

Start in the stopped state.

- [ ] Unplug, sleep, wait a minute, connect the charger, wait 10 minutes, wake up
- [ ] Charging is stopped right after waking up
- [ ] Note both levels

## 6. Reboot

Start in the stopped state.

- [ ] Reboot. Do not start anything by hand
- [ ] `systemctl is-active chargewarden` says `active`
- [ ] `lsmod | grep acpi_call` shows the module
- [ ] `chargewarden status` shows `stopped` and your limits
- [ ] `journalctl -b -1 -u chargewarden | tail` ends with `charging allowed`

## 7. Shutdown

Start in the stopped state.

- [ ] Note the level, shut down, leave the charger connected for 30 minutes
- [ ] Start the laptop and note the level at once. It will probably be higher,
      because stopping the service allows charging

## 8. Uninstall

Start in the stopped state.

- [ ] `sudo packaging/uninstall.sh` shows `charging allowed`
- [ ] The battery charges
- [ ] `systemctl status chargewarden` says that the unit could not be found
- [ ] Install again if you want to keep using it

## 9. The .deb package

Start with the version from `install.sh` installed, in the stopped state.

- [ ] `packaging/build-deb.sh`, then `sudo apt install ./dist/chargewarden_*_all.deb`:
      refuses and points to `uninstall.sh`. The installed version still works
- [ ] `sudo packaging/uninstall.sh`, then install the package again: works.
      Run `hash -r` or open a new terminal before the next step
- [ ] `chargewarden status` shows your earlier limits and no `Problem:` line
- [ ] `systemctl is-enabled chargewarden chargewarden-resume` says `enabled` twice
- [ ] `sudo packaging/install.sh` refuses
- [ ] `sudo apt remove chargewarden`: the output shows `charging allowed`, and the
      battery charges

## 10. Update to 0.2.0 and the GNOME menu

Start with the package 0.1.0 installed, on GNOME 46.

- [ ] `packaging/build-deb.sh`, then
      `sudo apt install ./dist/chargewarden_0.2.0_all.deb`: no error
- [ ] `chargewarden --version` says `0.2.0`, and `chargewarden status` shows your
      earlier limits and no `Problem:` line
- [ ] Log out and in, then
      `gnome-extensions enable chargewarden@eldarrr21.github.io`: the tile appears in
      Quick Settings, and there is no new icon in the top bar
- [ ] Choose 60%: the message explains that the battery is above the limit, and
      `chargewarden status` shows 55 and 60
- [ ] Choose "Charge fully once": the battery charges. Then choose 80%: it stops
- [ ] Move the slider: `journalctl -u chargewarden` shows one `set requested` for each
      release
- [ ] Unplug and connect the charger with the menu open: the message follows within
      a few seconds
- [ ] `sudo systemctl stop chargewarden`: the tile says "Not running". Start it again:
      the limits are back
- [ ] Lock and unlock the screen: the tile is still there and works

## 11. Speed, on and off

Log out and in after installing, so that GNOME uses the new menu. Keep the charger
connected and follow the log.

- [ ] Choose a preset: the check mark moves at once, also when you click several
      presets quickly. The last one counts
- [ ] The log shows `firmware call took`, less than a second after `set requested`
      plus the time of the call itself. Write down a few of the times
- [ ] Set 73% with the slider, then click "Charge fully once" twice: the slider disappears,
      then comes back with 73%, and `chargewarden status` shows 68 and 73
- [ ] Move over the presets down to the slider and drag it: no preset stays grey
- [ ] Compare the space below the menu with the one below Power Mode, for messages with
      one and with several lines: it is the same
- [ ] Drag the slider and hold it for 10 seconds: it does not jump
- [ ] Click the tile: it turns grey and says "Off". `chargewarden status` shows
      `Limit:     off`, and the battery charges
- [ ] Reboot: the tile still says "Off", and `chargewarden status` shows your limits
- [ ] Click the tile again: the limits apply at once
- [ ] `chargewarden off`, then `chargewarden on`: the tile follows within a few seconds

## 12. Update to 0.3.0 on board 8BA5

Nothing should look or behave differently from 0.2.0.

- [ ] `sudo apt install ./dist/chargewarden_0.3.0_all.deb`: no error, and
      `apt-mark showmanual acpi-call-dkms` or `dpkg -s acpi-call-dkms` still finds it
- [ ] `chargewarden --version` says `0.3.0`. `chargewarden status` shows your earlier
      limits, no `Problem:`, no `Model:` and no `Warning:` line
- [ ] `journalctl -u chargewarden -b | grep using` ends with `using hp-acpi`
- [ ] Log out and in: the menu looks as before, without a line about the laptop model
- [ ] Choose a limit below the battery level: charging stops. Choose one above: it starts
- [ ] `sudo systemctl stop chargewarden`: the battery charges. Start it again
- [ ] `sudo systemctl kill -s KILL chargewarden`: the log shows `charging allowed`, then
      the service starts again
- [ ] Turn the limit off, reboot: it is still off. Turn it on again

## 13. Laptops with the kernel files

For every laptop that is not board 8BA5.

- [ ] `chargewarden status` shows the limits that the laptop really uses. Compare with
      `grep . /sys/class/power_supply/*/charge_control_*`
- [ ] A limit below the battery level: charging stops within a minute
- [ ] A limit above the battery level: charging starts
- [ ] `chargewarden off`: it charges past the limit, and `charge_types` (Dell) is as before
- [ ] Reboot with the limit on: right after the start, the kernel files still have it, or
      the service sets it again
- [ ] Sleep and shutdown with the charger connected: is the battery still at max?
- [ ] `sudo apt remove chargewarden`: it charges to 100%
