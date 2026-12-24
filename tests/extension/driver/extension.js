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
        let released = null;
        let last = [5, 700]; // of the pointer

        const find = () => {
            const error = Main.extensionManager.lookup(uuid)?.error;
            if (error)
                throw new Error(error);
            tile = Main.extensionManager.lookup(uuid).stateObj
                ._indicator.quickSettingsItems[0];
        };
        const click = async (actor, fraction = 0.5, endFraction = null, hold = null) => {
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
            await hold?.();
            released = now();
            pointer.notify_button(now(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
        };
        // Move in small steps, so that everything on the way sees the pointer.
        const moveTo = async (actor, fractionX, fractionY) => {
            const [x, y] = actor.get_transformed_position();
            const [width, height] = actor.get_transformed_size();
            const end = [x + width * fractionX, y + height * fractionY];
            for (let step = 1; step <= 20; step++) {
                pointer.notify_absolute_motion(now(),
                    ...last.map((from, i) => from + (end[i] - from) * step / 20));
                await sleep(12);
            }
            last = end;
        };
        const press = key => {
            for (const pressed of [Clutter.KeyState.PRESSED, Clutter.KeyState.RELEASED])
                keyboard.notify_keyval(now(), Clutter[key], pressed);
        };
        // Milliseconds from the release of the button until the change is on the screen.
        const timeUntil = async (act, condition) => {
            released = null;
            let shown = null;
            const id = global.stage.connect('after-paint', () => {
                if (released && !shown && condition())
                    shown = now();
            });
            await act();
            for (let i = 0; i < 1000 && !shown; i++) {
                await sleep(10);
                global.stage.queue_redraw();
            }
            global.stage.disconnect(id);
            return shown ? (shown - released) / 1000 : null;
        };

        find();
        let renders = 0;
        const render = tile._renderStatus;
        tile._renderStatus = (...values) => {
            renders++;
            render.apply(tile, values);
        };
        for (const [step, ...args] of JSON.parse(GLib.getenv('DRIVER_STEPS'))) {
            let ms, held;
            if (step === 'time') { // subtitle to wait for, then a preset or a drag
                const [subtitle, id, ...range] = args;
                ms = await timeUntil(
                    () => id === 'tile' ? click(tile, 0.3)
                        : id === 'slider' ? click(tile._slider, ...range)
                        : click(tile._presets.get(id)),
                    () => tile.subtitle === subtitle);
            } else if (step === 'time-message') { // nothing is clicked
                released = null;
                const start = now();
                while (!tile._message.text.startsWith(args[0]) && now() - start < 2e7)
                    await sleep(10);
                ms = (now() - start) / 1000;
            } else if (step === 'panel') { // only Quick Settings
                tile.menu.close(false);
                menu.open(false);
            } else if (step === 'open') {
                menu.open(false);
                await sleep(700);
                await click(tile._menuButton); // a real click on the arrow
            } else if (step === 'tile') {
                await click(tile, 0.3);
            } else if (step === 'hold') { // press and move, but do not release for a while
                const {value} = tile._slider;
                const [y] = tile._slider.get_transformed_position().slice(1);
                await click(tile._slider, ...args.slice(0, 2), async () => {
                    const [before, height] = [tile._slider.value, tile.menu.box.height];
                    await sleep(args[2]);
                    held = {
                        moved: before !== value,
                        steady: before === tile._slider.value &&
                            height === tile.menu.box.height &&
                            y === tile._slider.get_transformed_position()[1],
                    };
                });
            } else if (step === 'preset') {
                await click(tile._presets.get(args[0]));
            } else if (step === 'drag') {
                await click(tile._slider, ...args);
            } else if (step === 'key') {
                tile._slider.grab_key_focus();
                press(args[0]);
            } else if (step === 'press') { // a key, wherever the focus is
                press(args[0]);
            } else if (step === 'move') { // a preset, 'slider' or 'menu', then where in it
                const [target, x, y] = args;
                await moveTo({slider: tile._slider, menu: tile.menu.box}[target] ??
                    tile._presets.get(target), x, y);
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
                ms,
                held,
                renders,
                menuOpen: tile.menu.isOpen,
                subtitle: tile.subtitle,
                checked: tile.checked,
                message: tile._message.text,
                controls: tile._controls.actor.visible,
                notes: tile._notes.text,
                limit: tile._sliderItem.visible,
                separator: tile._separator.visible,
                slider: tile._sliderValue.text,
                active: [...tile._presets].filter(([, item]) =>
                    item.isActive).map(([id]) => id),
                colored: [...tile._presets].filter(([, item]) =>
                    item.get_theme_node().get_background_color().alpha > 0)
                    .map(([id]) => id),
                hovered: [...tile._presets].filter(([, item]) =>
                    item.hover).map(([id]) => id),
                focus: [...tile._presets].find(([, item]) =>
                    item.has_key_focus())?.[0] ??
                    (tile._slider.has_key_focus() ? 'slider' : null),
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
