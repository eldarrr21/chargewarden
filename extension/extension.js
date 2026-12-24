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
const SLIDER_PAUSE = 400; // ms after the last step with the keyboard or wheel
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

// Quick Settings asks how high a menu is without saying how wide it will be, both for
// the space in the panel and for the opening animation. Wrapped text then counts as a
// single line. So answer for the width that the menu really gets: that of its parent.
const WrappingMenuLayout = GObject.registerClass(
class WrappingMenuLayout extends Clutter.BinLayout {
    vfunc_get_preferred_height(container, forWidth) {
        const parent = container.get_parent();
        if (forWidth < 0 && parent)
            [, forWidth] = parent.get_preferred_width(-1);
        return super.vfunc_get_preferred_height(container, forWidth);
    }
});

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
        this.setActive(false);
        // After a click the row keeps the key focus. Without this it would also keep
        // the hover color when the mouse has left, as if it was the active preset.
        this.connect('notify::active', () => {
            if (this.active)
                this.remove_style_class_name('chargewarden-idle');
            else
                this.add_style_class_name('chargewarden-idle');
        });
    }

    // Without the "activate" signal the menu stays open and shows the result.
    activate(_event) {
        this._onChosen();
    }

    // Only a check mark: a background would look like the mouse hover color.
    setActive(active) {
        this.isActive = active;
        this.setOrnament(active
            ? PopupMenu.Ornament.CHECK : PopupMenu.Ornament.NONE);
    }
});

const LimitToggle = GObject.registerClass(
class LimitToggle extends QuickSettings.QuickMenuToggle {
    _init(gicon, t) {
        super._init({title: t('Battery limit'), gicon});
        this._t = t;
        this._cancellable = new Gio.Cancellable();
        this._reply = null; // the last answer with a status
        this._problem = null; // error code, if there is no service to talk to
        this._notice = null; // result of the last change, until the menu closes
        this._sending = null; // the change that the service is working on
        this._waiting = []; // changes to send after that
        this._changes = 0;
        this._rendered = null;
        this._refreshing = false;
        this._refreshId = 0;
        this._sliderId = 0;
        this._dragging = false;
        this._updatingSlider = false;

        this._buildMenu(gicon);
        // The arrow opens the menu.
        this.connect('clicked', () => this._onClicked());
        this.connect('destroy', () => this._onDestroy());
        this._refresh();
    }

    _buildMenu(gicon) {
        const t = this._t;
        this.menu.actor.layout_manager = new WrappingMenuLayout();
        this.menu.setHeader(gicon, t('Battery limit'));

        this._message = wrappingLabel({style_class: 'chargewarden-message'});
        this.menu.box.add_child(this._message);

        this._controls = new PopupMenu.PopupMenuSection();
        this.menu.addMenuItem(this._controls);
        this._presets = new Map();
        for (const {id, max, label} of Messages.PRESETS) {
            const item = new PresetItem(t(label), t('{max}%', {max}),
                () => this._choosePreset(id));
            this._presets.set(id, item);
            this._controls.addMenuItem(item);
        }
        this._separator = new PopupMenu.PopupSeparatorMenuItem();
        this._controls.addMenuItem(this._separator);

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

        // Only for laptops that are not supported or not tested yet.
        this._reportUrl = '';
        this._report = this.menu.addAction('', () => {
            Main.panel.statusArea.quickSettings.menu.close();
            Gio.AppInfo.launch_default_for_uri(
                this._reportUrl, global.create_app_launch_context(0, -1));
        });
        this._report.visible = false;

        this._slider.connect('drag-begin', () => {
            this._dragging = true;
            this._cancelSliderPause();
            // The last preset under the mouse still has the key focus. The slider
            // grabs the input while it is dragged, and afterwards GNOME gives the
            // focus back to that preset, which would turn it grey.
            this._slider.grab_key_focus();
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
        if (this._refreshing || this._sending)
            return;
        this._refreshing = true;
        const changes = this._changes;
        try {
            const reply = await Client.request({command: 'status'}, this._cancellable);
            // An answer from before a change would show the old limits.
            if (changes === this._changes) {
                this._reply = reply;
                this._problem = null;
            }
        } catch (error) {
            await this._noteProblem(error);
        } finally {
            this._refreshing = false;
        }
        this._render();
    }

    /** Show the change at once, then send it. */
    _change(message) {
        this._changes++;
        this._notice = null;
        this._waiting = Messages.queueChange(this._waiting, message);
        this._render();
        if (!this._sending)
            this._sendChanges();
    }

    async _sendChanges() {
        while (this._waiting.length && !this._cancellable.is_cancelled()) {
            this._sending = this._waiting.shift();
            let notice = null;
            try {
                const reply = await Client.request(this._sending, this._cancellable);
                if (this._sending.command === 'full' && !reply.status.full)
                    notice = this._t('The battery is already full.');
                this._reply = reply;
                this._problem = null;
            } catch (error) {
                if (error instanceof Client.ServiceError &&
                    !['not-running', 'no-answer'].includes(error.code)) {
                    notice = Messages.describeFailure(error.code, this._t);
                    this.menu.open(); // the reason is shown there
                } else {
                    this._waiting = [];
                    await this._noteProblem(error);
                }
            }
            // Without the change, _render() shows what the service said.
            this._sending = null;
            this._notice = notice;
            this._render();
        }
    }

    /** The status, including changes that the service has not confirmed yet. */
    _status() {
        return [this._sending, ...this._waiting].filter(message => message)
            .reduce(Messages.predict, this._reply.status);
    }

    _onClicked() {
        if (this._sliderId) { // the slider was used just before
            this._cancelSliderPause();
            this._sendSlider();
        }
        if (this._problem || !this._reply || !this._mayChange())
            this.menu.open(); // it says why there is nothing to switch
        else
            this._change({command: this._status().enabled ? 'off' : 'on'});
    }

    _mayChange() {
        return this._reply.may_change ?? true;
    }

    _choosePreset(id) {
        this._cancelSliderPause();
        this._change(Messages.presetChange(id, this._status()));
    }

    /** Bring the tile and the menu up to date. Does nothing if nothing changed. */
    _render() {
        if (this._cancellable.is_cancelled()) // the tile is gone
            return;
        // A new text could move the slider away from the mouse. Letting go of the
        // slider leads back here.
        if (this._dragging || this._sliderId)
            return;
        if (!this._problem && !this._reply)
            return;
        const status = this._problem ? null : this._status();
        const state = JSON.stringify(
            [this._problem, status, this._notice, this._reply?.may_change]);
        if (state === this._rendered)
            return;
        this._rendered = state;
        if (this._problem)
            this._renderProblem();
        else
            this._renderStatus(status, this._mayChange());
        const link = Messages.reportLink(status, this._problem, this._t);
        this._report.visible = link !== null;
        this._report.label.text = link?.label ?? '';
        this._reportUrl = link?.url ?? '';
    }

    _renderStatus(status, mayChange) {
        const texts = Messages.describeStatus(status, mayChange, this._t);
        this.subtitle = texts.subtitle;
        this.checked = status.enabled;
        this._message.text = this._notice ?? texts.message;
        this._notes.text = texts.notes;
        this._notes.visible = texts.notes !== '';
        this._controls.actor.visible = true;
        // During a full charge the message says which limit applies afterwards.
        if (status.full && this._slider.has_key_focus())
            this.menu.actor.grab_key_focus(); // keeps the keyboard working
        this._sliderItem.visible = !status.full;
        this._separator.visible = !status.full || this._notes.visible;

        const active = Messages.activePreset(status);
        for (const [id, item] of this._presets) {
            item.setActive(id === active);
            item.setSensitive(mayChange);
        }
        this._sliderItem.reactive = mayChange;
        this._slider.reactive = mayChange;
        this._slider.can_focus = mayChange;
        this._slider.opacity = mayChange ? 255 : 128;
        this._updatingSlider = true;
        this._slider.value = (status.max - SLIDER_MIN) / (SLIDER_MAX - SLIDER_MIN);
        this._updatingSlider = false;
        this._sliderValue.text = this._t('{max}%', {max: status.max});
    }

    _renderProblem() {
        const texts = Messages.describeProblem(this._problem, this._t);
        this.subtitle = texts.subtitle;
        this.checked = false;
        this._message.text = texts.message;
        this._controls.actor.visible = false;
    }

    async _noteProblem(error) {
        try {
            if (!(error instanceof Client.ServiceError))
                throw error;
            let {code} = error;
            if (code === 'not-running')
                code = await Client.whySkipped(this._cancellable) ?? code;
            this._problem = code;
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
        this._rendered = null; // the slider is no longer where _render() put it
        const max = this._sliderMax();
        const status = this._status();
        if (max !== status.max || !status.enabled)
            this._change(Messages.limitChange(max));
        else
            this._render();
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
