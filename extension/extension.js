// The "Battery limit" tile in Quick Settings. It only talks to the ChargeWarden
// service: no root and no hardware access here.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import * as QuickSettings from 'resource:///org/gnome/shell/ui/quickSettings.js';
import {Slider} from 'resource:///org/gnome/shell/ui/slider.js';

import * as Client from './client.js';
import * as Messages from './messages.js';
import {translator} from './translations.js';

const REFRESH_INTERVAL = 2; // seconds, only while Quick Settings is open
const SLIDER_MIN = 50;
const SLIDER_MAX = 95;
const SLIDER_PAUSE = 800; // ms after the last step with the keyboard or wheel
const COLUMNS = 2;

function wrappingLabel(params) {
    const label = new St.Label({x_expand: true, ...params});
    label.clutter_text.set({
        line_wrap: true,
        line_wrap_mode: Pango.WrapMode.WORD_CHAR,
        ellipsize: Pango.EllipsizeMode.NONE,
    });
    return label;
}

const PresetItem = GObject.registerClass(
class PresetItem extends PopupMenu.PopupMenuItem {
    _init(name, value, onChosen) {
        super._init(name);
        this._onChosen = onChosen;
        this.label.x_expand = true;
        this.add_child(new St.Label({
            text: value,
            y_align: Clutter.ActorAlign.CENTER,
        }));
        this.setHighlighted(false);
    }

    // Without the "activate" signal the menu stays open and shows the result.
    activate(_event) {
        this._onChosen();
    }

    setHighlighted(highlighted) {
        this.setOrnament(highlighted
            ? PopupMenu.Ornament.CHECK : PopupMenu.Ornament.NONE);
        if (highlighted)
            this.add_style_class_name('chargewarden-active');
        else
            this.remove_style_class_name('chargewarden-active');
    }
});

const LimitToggle = GObject.registerClass(
class LimitToggle extends QuickSettings.QuickMenuToggle {
    _init(gicon, t) {
        super._init({title: t('Battery limit'), gicon});
        this._t = t;
        this._cancellable = new Gio.Cancellable();
        this._status = null;
        this._notice = null; // result of the last change, until the menu closes
        this._changing = false;
        this._nextChange = null;
        this._refreshing = false;
        this._refreshId = 0;
        this._sliderId = 0;
        this._dragging = false;
        this._updatingSlider = false;

        this._buildMenu(gicon);
        // There is nothing to switch on or off, so the whole tile opens the menu.
        this.connect('clicked', () => this.menu.open());
        this.connect('destroy', () => this._onDestroy());
        this._refresh();
    }

    _buildMenu(gicon) {
        const t = this._t;
        this.menu.setHeader(gicon, t('Battery limit'));

        this._message = wrappingLabel({style_class: 'chargewarden-message'});
        this.menu.box.add_child(this._message);

        this._controls = new PopupMenu.PopupMenuSection();
        this.menu.addMenuItem(this._controls);
        this._presets = new Map();
        for (const {id, max, label} of Messages.PRESETS) {
            const item = new PresetItem(t(label), t('{max}%', {max}),
                () => this._choosePreset(id, max));
            this._presets.set(id, item);
            this._controls.addMenuItem(item);
        }
        this._controls.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());

        const heading = new St.BoxLayout({x_expand: true});
        heading.add_child(new St.Label({text: t('Stop charging at'), x_expand: true}));
        this._sliderValue = new St.Label();
        heading.add_child(this._sliderValue);
        this._slider = new Slider(0);
        this._slider.accessible_name = t('Stop charging at');
        const box = new St.BoxLayout({
            style_class: 'chargewarden-slider-box',
            vertical: true,
            x_expand: true,
        });
        box.add_child(heading);
        box.add_child(this._slider);
        // Not `reactive: false`: GNOME would show the row greyed out.
        this._sliderItem = new PopupMenu.PopupBaseMenuItem({
            activate: false,
            hover: false,
            can_focus: false,
        });
        this._sliderItem.add_child(box);
        this._controls.addMenuItem(this._sliderItem);

        this._notes = wrappingLabel({style_class: 'chargewarden-small'});
        this._controls.box.add_child(this._notes);
        this._controls.actor.visible = false;

        this._slider.connect('drag-begin', () => {
            this._dragging = true;
            this._cancelSliderPause();
        });
        this._slider.connect('drag-end', () => {
            this._dragging = false;
            this._sendSlider();
        });
        this._slider.connect('notify::value', () => this._onSliderMoved());
    }

    /** Called when Quick Settings opens or closes. */
    setOpen(open) {
        if (this._refreshId) {
            GLib.source_remove(this._refreshId);
            this._refreshId = 0;
        }
        if (!open) {
            this._notice = null;
            return;
        }
        this._refresh();
        this._refreshId = GLib.timeout_add_seconds(
            GLib.PRIORITY_DEFAULT, REFRESH_INTERVAL, () => {
                this._refresh();
                return GLib.SOURCE_CONTINUE;
            });
    }

    async _refresh() {
        if (this._refreshing || this._changing)
            return;
        this._refreshing = true;
        try {
            const reply = await Client.request({command: 'status'}, this._cancellable);
            // An answer from before a change would show the old limits.
            if (!this._changing)
                this._showStatus(reply);
        } catch (error) {
            await this._showProblem(error);
        } finally {
            this._refreshing = false;
        }
    }

    async _change(message) {
        if (this._changing) {
            this._nextChange = message; // only the latest choice counts
            return;
        }
        this._changing = true;
        this._notice = null;
        try {
            const reply = await Client.request(message, this._cancellable);
            if (message.command === 'full' && !reply.status.full)
                this._notice = this._t('The battery is already full.');
            this._showStatus(reply);
        } catch (error) {
            if (['not-running', 'no-answer'].includes(error.code)) {
                await this._showProblem(error);
            } else if (error instanceof Client.ServiceError) {
                this._notice = Messages.describeFailure(error.code, this._t);
                this._showStatus(this._lastReply);
            } else if (!Client.isCancelled(error)) {
                logError(error, 'ChargeWarden');
            }
        } finally {
            this._changing = false;
        }
        const next = this._nextChange;
        this._nextChange = null;
        if (next && !this._cancellable.is_cancelled())
            this._change(next);
    }

    _choosePreset(id, max) {
        this._cancelSliderPause();
        if (id === 'full')
            this._change({command: 'full'});
        else
            this._setMax(max);
    }

    _setMax(max) {
        this._change({command: 'set', min: max - Messages.MIN_GAP, max});
    }

    _showStatus(reply) {
        if (this._cancellable.is_cancelled()) // the tile is gone
            return;
        this._lastReply = reply;
        const {status} = reply;
        const mayChange = reply.may_change ?? true;
        this._status = status;
        const texts = Messages.describeStatus(status, mayChange, this._t);
        this.subtitle = texts.subtitle;
        this.checked = !status.full && !status.error;
        this._message.text = this._notice ?? texts.message;
        this._notes.text = texts.notes;
        this._controls.actor.visible = true;

        const active = Messages.activePreset(status);
        for (const [id, item] of this._presets) {
            item.setHighlighted(id === active);
            item.setSensitive(mayChange);
        }
        this._sliderItem.reactive = mayChange;
        this._slider.reactive = mayChange;
        this._slider.can_focus = mayChange;
        this._slider.opacity = mayChange ? 255 : 128;
        // Never move the slider while someone is using it.
        if (!this._dragging && !this._sliderId) {
            this._updatingSlider = true;
            this._slider.value = (status.max - SLIDER_MIN) / (SLIDER_MAX - SLIDER_MIN);
            this._updatingSlider = false;
            this._sliderValue.text = this._t('{max}%', {max: status.max});
        }
    }

    async _showProblem(error) {
        try {
            if (!(error instanceof Client.ServiceError))
                throw error;
            let {code} = error;
            if (code === 'not-running' && await Client.isUnsupported(this._cancellable))
                code = 'unsupported';
            if (this._cancellable.is_cancelled())
                return;
            const texts = Messages.describeProblem(code, this._t);
            this.subtitle = texts.subtitle;
            this.checked = false;
            this._message.text = texts.message;
            this._controls.actor.visible = false;
        } catch (failure) {
            if (!Client.isCancelled(failure))
                logError(failure, 'ChargeWarden');
        }
    }

    _sliderMax() {
        return Math.round(SLIDER_MIN + this._slider.value * (SLIDER_MAX - SLIDER_MIN));
    }

    _onSliderMoved() {
        if (this._updatingSlider)
            return;
        this._sliderValue.text = this._t('{max}%', {max: this._sliderMax()});
        if (this._dragging)
            return;
        // The keyboard and the wheel have no release: wait for a pause instead.
        this._cancelSliderPause();
        this._sliderId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SLIDER_PAUSE, () => {
            this._sliderId = 0;
            this._sendSlider();
            return GLib.SOURCE_REMOVE;
        });
    }

    _sendSlider() {
        const max = this._sliderMax();
        if (max !== this._status?.max)
            this._setMax(max);
    }

    _cancelSliderPause() {
        if (this._sliderId)
            GLib.source_remove(this._sliderId);
        this._sliderId = 0;
    }

    _onDestroy() {
        this._cancellable.cancel();
        this._cancelSliderPause();
        if (this._refreshId)
            GLib.source_remove(this._refreshId);
        this._refreshId = 0;
    }
});

export default class ChargeWardenExtension extends Extension {
    enable() {
        const icon = Gio.icon_new_for_string(
            `${this.path}/icons/battery-shield-symbolic.svg`);
        const toggle = new LimitToggle(icon, translator(GLib.get_language_names()));
        // Holds the tile. It has no icon, so nothing appears in the top bar.
        this._indicator = new QuickSettings.SystemIndicator();
        this._indicator.quickSettingsItems.push(toggle);

        const {quickSettings} = Main.panel.statusArea;
        quickSettings.addExternalIndicator(this._indicator, COLUMNS);
        this._menu = quickSettings.menu;
        this._openId = this._menu.connect('open-state-changed',
            (_menu, open) => toggle.setOpen(open));
    }

    disable() {
        this._menu.disconnect(this._openId);
        this._menu = null;
        this._indicator.quickSettingsItems.forEach(item => item.destroy());
        this._indicator.destroy();
        this._indicator = null;
    }
}
