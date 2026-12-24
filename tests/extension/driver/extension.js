// Runs in the separate GNOME Shell that try_in_shell.py starts. Does the steps from
// $DRIVER_STEPS and writes what it sees to $DRIVER_OUTPUT.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const sleep = ms => new Promise(resolve => {
    GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
        resolve();
        return GLib.SOURCE_REMOVE;
    });
});

export default class Driver extends Extension {
    enable() {
        this._run().catch(error => ({error: `${error}\n${error.stack}`})).then(result => {
            GLib.file_set_contents(GLib.getenv('DRIVER_OUTPUT'), JSON.stringify(result));
        });
    }

    disable() {}

    async _run() {
        await sleep(2500);
        Main.overview.hide();
        await sleep(1000);
        const uuid = 'chargewarden@eldarrr21.github.io';
        const results = [];
        const {menu} = Main.panel.statusArea.quickSettings;
        const seat = Clutter.get_default_backend().get_default_seat();
        const pointer = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
        const keyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        const now = () => GLib.get_monotonic_time();
        let tile;

        const find = () => {
            const error = Main.extensionManager.lookup(uuid)?.error;
            if (error)
                throw new Error(error);
            tile = Main.extensionManager.lookup(uuid).stateObj
                ._indicator.quickSettingsItems[0];
        };
        const click = async (actor, fraction = 0.5, endFraction = null) => {
            const [x, y] = actor.get_transformed_position();
            const [width, height] = actor.get_transformed_size();
            pointer.notify_absolute_motion(now(), x + width * fraction, y + height / 2);
            await sleep(100);
            pointer.notify_button(now(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
            await sleep(100);
            if (endFraction !== null) {
                for (let step = 1; step <= 5; step++) {
                    const at = fraction + (endFraction - fraction) * step / 5;
                    pointer.notify_absolute_motion(now(), x + width * at, y + height / 2);
                    await sleep(100);
                }
            }
            pointer.notify_button(now(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
        };

        find();
        for (const [step, ...args] of JSON.parse(GLib.getenv('DRIVER_STEPS'))) {
            if (step === 'open') {
                menu.open(false);
                await sleep(700);
                await click(tile); // a real click on the tile
            } else if (step === 'preset') {
                await click(tile._presets.get(args[0]));
            } else if (step === 'drag') {
                await click(tile._slider, ...args);
            } else if (step === 'key') {
                tile._slider.grab_key_focus();
                for (const pressed of [Clutter.KeyState.PRESSED, Clutter.KeyState.RELEASED])
                    keyboard.notify_keyval(now(), Clutter[args[0]], pressed);
            } else if (step === 'reenable') {
                menu.close(false);
                Main.extensionManager.disableExtension(uuid);
                await sleep(500);
                Main.extensionManager.enableExtension(uuid);
                await sleep(500);
                find();
            } else if (step === 'wait') {
                await sleep(args[0]);
            } else if (step === 'shot') {
                pointer.notify_absolute_motion(now(), 5, 700); // no hover effects
                await sleep(300);
                await this._screenshot(args[0], [tile, tile.menu.box]);
            }
            await sleep(700);
            results.push({
                step: [step, ...args].join(' '),
                menuOpen: tile.menu.isOpen,
                subtitle: tile.subtitle,
                checked: tile.checked,
                message: tile._message.text,
                controls: tile._controls.actor.visible,
                notes: tile._notes.text,
                slider: tile._sliderValue.text,
                active: [...tile._presets].filter(([, item]) =>
                    item.has_style_class_name('chargewarden-active')).map(([id]) => id),
                sensitive: tile._slider.reactive,
                ellipsized: [tile._message, tile._notes].some(label =>
                    label.clutter_text.get_layout().is_ellipsized()),
                size: tile.menu.box.get_transformed_size(),
            });
        }
        return results;
    }

    /** Save only the area around the given actors. */
    async _screenshot(path, actors) {
        const margin = 14;
        const boxes = actors.map(actor =>
            [...actor.get_transformed_position(), ...actor.get_transformed_size()]);
        const left = Math.min(...boxes.map(([x]) => x)) - margin;
        const top = Math.min(...boxes.map(([, y]) => y)) - margin;
        const right = Math.max(...boxes.map(([x, , width]) => x + width)) + margin;
        const bottom = Math.max(...boxes.map(([, y, , height]) => y + height)) + margin;
        const stream = Gio.File.new_for_path(path).replace(
            null, false, Gio.FileCreateFlags.NONE, null);
        await new Promise((resolve, reject) => {
            const shooter = new Shell.Screenshot();
            shooter.screenshot_area(Math.round(left), Math.round(top),
                Math.round(right - left), Math.round(bottom - top), stream,
                (_source, result) => {
                    try {
                        shooter.screenshot_area_finish(result);
                        resolve();
                    } catch (error) {
                        reject(error);
                    }
                });
        });
        stream.close(null);
    }
}
