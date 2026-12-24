// Turns the state of the service into texts. No GNOME imports, so that it can be
// tested without a desktop.

export const MIN_GAP = 5; // min is always this far below max

export const PRESETS = [
    {id: 'long', max: 60, label: 'Longest battery life'},
    {id: 'everyday', max: 80, label: 'Everyday (recommended)'},
    {id: 'full', max: 100, label: 'Charge fully once'},
];

export const REPORT_URL =
    'https://github.com/eldarrr21/chargewarden/issues/new?template=new-laptop.yml';

const PROBLEMS = {
    'not-running': {
        subtitle: 'Not running',
        message: 'The ChargeWarden service isn’t running, so your battery ' +
            'charges without a limit. Restarting the laptop usually helps.',
    },
    'unsupported': {
        subtitle: 'Not available',
        message: 'ChargeWarden can’t limit the battery of this laptop yet. Your ' +
            'battery charges as usual.',
    },
    'no-driver': {
        subtitle: 'Not available',
        message: 'A driver is missing. Install the package acpi-call-dkms, then ' +
            'restart the laptop. Until then, your battery charges as usual.',
    },
    'no-answer': {
        subtitle: 'No answer',
        message: 'The ChargeWarden service isn’t answering. Trying again…',
    },
};

const FAILED_CHANGES = {
    'not-admin': 'Only administrators of this computer can change the limit.',
    'save-failed': 'The new limit could not be saved. The old one still applies.',
};

const WARNINGS = {
    tlp: 'TLP also sets a charge limit, and the two can overwrite each other. ' +
        'Please remove the limit from the TLP settings.',
    gnome: 'GNOME’s own charge limit is also on, and the two can overwrite each ' +
        'other. Please turn it off in Settings under Power.',
};

/**
 * The status that the service will have after a change. The menu shows it until the
 * service has answered. The same rules as in daemon.py: test_extension.py compares them.
 */
export function predict(status, message) {
    const {command} = message;
    const next = {
        ...status,
        enabled: command !== 'off',
        full: command === 'full' && status.level !== 100,
    };
    if (command === 'set')
        Object.assign(next, {min: message.min, max: message.max});
    const {level, on_ac, min, max} = next;
    const changed = min !== status.min || max !== status.max;
    if ('cap' in status) { // the laptop keeps the limit, as in limit_daemon.py
        // After a change, the real limits are not known before the service wrote it.
        next.cap = next.enabled && !next.full && !changed ? status.cap : null;
        const holding = on_ac
            ? level > (next.cap?.min || min) && next.battery_status !== 'Charging'
            : level >= (next.cap?.max || max);
        next.charging = next.enabled && !next.full && level !== null && holding
            ? 'stopped' : 'allowed';
        return next;
    }
    if (!next.enabled || next.full || level === null || (on_ac && level <= min))
        next.charging = 'allowed';
    else if (on_ac && level >= max)
        next.charging = 'stopped';
    else if (changed && level < max)
        next.charging = 'allowed';
    return next;
}

/**
 * Add a change to those that are not sent yet. Only the latest choice counts, but
 * limits chosen before switching on or off are still sent, so that they are saved.
 */
export function queueChange(waiting, message) {
    const kept = message.command === 'set'
        ? [] : waiting.filter(({command}) => command === 'set');
    return [...kept, message];
}

/** The preset that matches the current limits, or null. */
export function activePreset(status) {
    if (!status.enabled)
        return null;
    if (status.full)
        return 'full';
    const preset = PRESETS.find(({id, max}) => id !== 'full' &&
        max === status.max && max - MIN_GAP === status.min);
    return preset?.id ?? null;
}

/** The change to send when a preset is clicked. */
export function presetChange(id, status) {
    if (id === 'full') // a second click cancels it, "on" keeps the limits
        return {command: status.full ? 'on' : 'full'};
    return limitChange(PRESETS.find(preset => preset.id === id).max);
}

/** The change to send for a new limit. */
export function limitChange(max) {
    return {command: 'set', min: max - MIN_GAP, max};
}

/** Text for a failed change. */
export function describeFailure(code, t) {
    return t(FAILED_CHANGES[code] ?? 'The limit could not be changed. Please try again.');
}

/** The link to show below everything else: {label, url} or null. */
export function reportLink(status, problem, t) {
    if (problem === 'unsupported')
        return {label: t('Report this laptop…'), url: REPORT_URL};
    if (!problem && status.tested === false)
        return {label: t('Tell us whether it works…'), url: status.report_url};
    return null;
}

/**
 * The status with the limits that the laptop really uses. `min` is null if the laptop
 * has no such setting.
 */
function withRealLimits(status) {
    return {
        ...status,
        min: status.has_min === false ? null : status.cap?.min || status.min,
        max: status.cap?.max || status.max,
    };
}

/** Texts for the tile and the menu when there is no status to show. */
export function describeProblem(code, t) {
    const {subtitle, message} = PROBLEMS[code] ?? PROBLEMS['no-answer'];
    return {subtitle: t(subtitle), message: t(message)};
}

/** Texts for the tile and the menu. `mayChange` is false for a normal user. */
export function describeStatus(chosen, mayChange, t) {
    const status = withRealLimits(chosen);
    const {min, max} = status;
    const notes = [];
    if (status.enabled && !status.full) {
        notes.push(min === null
            ? t('Your laptop decides when to start charging again.')
            : t('Starts charging again at {min}%', {min}));
    }
    if (status.enabled && !status.on_ac) {
        notes.push(t('The limit only affects charging. Without the charger, the ' +
            'battery drains as usual.'));
    }
    if (!mayChange)
        notes.push(describeFailure('not-admin', t));
    if (status.tested === false)
        notes.push(t('Not tested yet on this laptop model.'));
    let subtitle = t('Stops at {max}%', {max});
    if (!status.enabled)
        subtitle = t('Off');
    else if (status.error)
        subtitle = t('Problem');
    else if (status.full)
        subtitle = t('Charging to 100% once');
    return {
        subtitle,
        message: [
            describeState(status, t),
            ...describeCap(chosen, t),
            ...describeErrors(status, t),
        ].join('\n\n'),
        notes: notes.join('\n'),
    };
}

function describeState(status, t) {
    const {level, min, max} = status;
    if (!status.enabled) {
        return t('The limit is off. Your battery charges to 100% as usual. When you ' +
            'turn it on, charging stops at {max}%.', {max});
    }
    if (level === null)
        return t('The battery level can’t be read, so charging is not limited.');
    if (status.full) {
        return status.on_ac
            ? t('Charging to 100% once. After that, the limit of {max}% applies again.', {max})
            : t('Your battery will charge to 100% once when you connect the ' +
                'charger. After that, the limit of {max}% applies again.', {max});
    }

    const stopped = status.charging === 'stopped';
    if (!status.on_ac) {
        if (min === null && level >= max) {
            return t('Running on battery at {level}%. With the charger connected, ' +
                'your laptop decides when to charge again.', {level});
        }
        // Between min and max, an earlier stop still counts.
        return level >= max || (stopped && level > min)
            ? t('Running on battery at {level}%. With the charger connected, ' +
                'charging stays paused until the battery is down to {min}%.', {level, min})
            : t('Running on battery at {level}%. With the charger connected, it ' +
                'charges up to {max}%.', {level, max});
    }
    if (stopped) {
        return level > max
            ? t('Charging is paused. Your battery is at {level}%, above your limit ' +
                'of {max}%. It only goes down when you use the laptop without the ' +
                'charger.', {level, max})
            : t('Your battery is protected. Charging is paused at {level}%.', {level});
    }
    return status.battery_status === 'Charging'
        ? t('Charging. It will stop at {max}%.', {max})
        : t('The charger is connected. Charging will stop at {max}%.', {max});
}

/** What the laptop made of the chosen limit, if that is something else. */
function describeCap({max: wanted, cap}, t) {
    if (!cap || cap.max === wanted)
        return [];
    if (cap.max === null) {
        return [t('Your laptop doesn’t confirm the limit. Please check whether ' +
            'charging stops.')];
    }
    if (cap.max === 80)
        return [t('Your laptop only supports 80%, not {wanted}%.', {wanted})];
    if (cap.max === 100) {
        return [t('Your laptop doesn’t support {wanted}%. It charges to 100%.',
            {wanted})];
    }
    return [t('Your laptop doesn’t support {wanted}%. It uses {max}% instead.',
        {wanted, max: cap.max})];
}

function describeErrors(status, t) {
    const errors = [];
    if (status.error) {
        errors.push(t('The battery doesn’t respond as expected, so the limit may ' +
            'not work. ChargeWarden keeps trying.'));
    }
    if (status.config_error) {
        errors.push(t('The settings file is damaged. The default limit is used ' +
            'until you choose one here.'));
    }
    for (const code of status.warnings ?? []) {
        if (status.enabled && WARNINGS[code])
            errors.push(t(WARNINGS[code]));
    }
    return errors;
}
