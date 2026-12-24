// Run by test_extension.py: gjs -m messages.test.js
import * as Messages from '../../extension/messages.js';
import {TABLES, translator} from '../../extension/translations.js';

let failures = 0;
function equal(actual, expected, name) {
    if (actual !== expected) {
        failures++;
        printerr(`${name}:\n  expected ${expected}\n  got      ${actual}`);
    }
}

const english = translator(['en_US', 'en', 'C']);
const german = translator(['de_DE.UTF-8', 'de_DE', 'de', 'C']);
const base = {
    level: 80, on_ac: true, battery_status: 'Not charging', min: 75, max: 80,
    enabled: true, full: false, charging: 'stopped', error: null, config_error: null,
};
const describe = (changes, t = english, mayChange = true) =>
    Messages.describeStatus({...base, ...changes}, mayChange, t);

for (const [changes, start] of [
    [{}, 'Your battery is protected. Charging is paused at 80%.'],
    [{level: 78}, 'Your battery is protected. Charging is paused at 78%.'],
    [{level: 87, min: 55, max: 60},
        'Charging is paused. Your battery is at 87%, above your limit of 60%. It only'],
    [{level: 70, charging: 'allowed', battery_status: 'Charging'},
        'Charging. It will stop at 80%.'],
    [{level: 70, charging: 'allowed'}, 'The charger is connected. Charging will stop'],
    [{on_ac: false, level: 78},
        'Running on battery at 78%. With the charger connected, charging stays paused ' +
        'until the battery is down to 75%.'],
    [{on_ac: false, level: 78, charging: 'allowed'},
        'Running on battery at 78%. With the charger connected, it charges up to 80%.'],
    [{on_ac: false, level: 60}, 'Running on battery at 60%. With the charger connected, it'],
    [{on_ac: false, level: 90, charging: null},
        'Running on battery at 90%. With the charger connected, charging stays paused'],
    [{full: true, charging: 'allowed'}, 'Charging to 100% once. After that, the limit of 80%'],
    [{full: true, on_ac: false}, 'Your battery will charge to 100% once when you connect'],
    [{enabled: false, level: null}, 'The limit is off. Your battery charges to 100% as ' +
        'usual. When you turn it on, charging stops at 80%.'],
    [{level: null, charging: 'allowed'}, 'The battery level can’t be read'],
]) {
    const {message} = describe(changes);
    equal(message.slice(0, start.length), start, JSON.stringify(changes));
}

equal(describe({}).subtitle, 'Stops at 80%', 'subtitle');
equal(describe({full: true}).subtitle, 'Charging to 100% once', 'subtitle, full');
equal(describe({enabled: false, error: 'x'}).subtitle, 'Off', 'subtitle, off');
equal(describe({error: 'x', full: true}).subtitle, 'Problem', 'subtitle, error');
equal(describe({enabled: false, on_ac: false}).notes, '', 'notes, off');
equal(describe({}).notes, 'Starts charging again at 75%', 'notes');
equal(describe({full: true}).notes, '', 'notes, full');
equal(describe({full: true, on_ac: false}).notes.startsWith('The limit only'), true,
    'notes, full on battery');
equal(describe({on_ac: false}).notes.includes('drains as usual'), true, 'drain note');
equal(describe({}, english, false).notes.includes('administrators'), true, 'not admin');
equal(describe({error: 'x', config_error: 'y'}).message.split('\n\n').length, 3, 'errors');
equal(describe({}, german).subtitle, 'Stoppt bei 80\u00a0%', 'German subtitle');

for (const [changes, preset] of [
    [{}, 'everyday'], [{min: 55, max: 60}, 'long'], [{full: true}, 'full'],
    [{min: 70}, null], [{min: 40, max: 70}, null], [{min: 95, max: 100}, null],
    [{enabled: false}, null],
])
    equal(Messages.activePreset({...base, ...changes}), preset, JSON.stringify(changes));

for (const [id, full, expected] of [
    ['full', false, {command: 'full'}], ['full', true, {command: 'on'}],
    ['long', true, {command: 'set', min: 55, max: 60}],
    ['everyday', false, {command: 'set', min: 75, max: 80}],
]) {
    equal(JSON.stringify(Messages.presetChange(id, {...base, min: 68, max: 73, full})),
        JSON.stringify(expected), `click on ${id}, full: ${full}`);
}

// Only the latest choice is sent, but limits are never lost.
const [set60, set80, on, off, full] = [
    {command: 'set', max: 60}, {command: 'set', max: 80}, {command: 'on'},
    {command: 'off'}, {command: 'full'}];
for (const [changes, expected] of [
    [[set60, set80], [set80]], [[off, on, off], [off]], [[set60, off], [set60, off]],
    [[set60, off, on], [set60, on]], [[off, set60], [set60]], [[full, set80], [set80]],
    [[set60, full, off], [set60, off]],
])
    equal(JSON.stringify(changes.reduce(Messages.queueChange, [])),
        JSON.stringify(expected), JSON.stringify(changes));

// Unknown codes still give a text.
equal(Messages.describeProblem('x', english).subtitle, 'No answer', 'unknown problem');
equal(Messages.describeFailure('x', english).startsWith('The limit could'), true, 'failure');

for (const [languages, expected] of [
    [['de_AT', 'de', 'C'], 'Akku-Ladegrenze'], [['fr_FR', 'fr', 'C'], 'Battery limit'],
    [['en_US', 'en', 'de', 'C'], 'Battery limit'], [['fr', 'de', 'C'], 'Akku-Ladegrenze'],
    [['C'], 'Battery limit'],
])
    equal(translator(languages)('Battery limit'), expected, languages.join());

// Every translation keeps the placeholders of the English text.
const placeholders = text => (text.match(/\{\w+\}/g) ?? []).sort().join();
for (const [language, table] of Object.entries(TABLES)) {
    for (const [text, translation] of Object.entries(table))
        equal(placeholders(translation), placeholders(text), `${language}: ${text}`);
}

// Every text that can be shown is in the tables, and nothing else is.
const used = new Set(['Battery limit', 'Stop charging at', '{max}%',
    'The battery is already full.']);
const record = text => {
    used.add(text);
    return text;
};
Messages.PRESETS.forEach(({label}) => record(label));
for (const code of ['not-running', 'unsupported', 'no-answer'])
    Messages.describeProblem(code, record);
for (const code of ['not-admin', 'save-failed', 'other'])
    Messages.describeFailure(code, record);
for (const level of [null, 60, 80, 90]) {
    for (const on_ac of [true, false]) {
        for (const charging of ['allowed', 'stopped']) {
            for (const full of [true, false]) {
                for (const battery_status of ['Charging', 'Not charging'])
                    describe({level, on_ac, charging, full, battery_status}, record, false);
                describe({level, on_ac, charging, full, enabled: false}, record);
            }
        }
    }
}
describe({error: 'x', config_error: 'y'}, record);
for (const [language, table] of Object.entries(TABLES)) {
    equal(Object.keys(table).sort().join('\n'), [...used].sort().join('\n'),
        `texts in ${language}`);
}

if (failures)
    imports.system.exit(1);
print('ok');
