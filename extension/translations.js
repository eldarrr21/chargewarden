// The English text is the key. To add a language, add a table and its language
// code to TABLES. Keep the {placeholders}. The tests check that nothing is missing.

const NBSP = '\u00a0'; // German puts a space before the percent sign

const GERMAN = {
    // Tile and menu
    'Battery limit': 'Akku-Ladegrenze',
    'Longest battery life': 'Längste Akku-Lebensdauer',
    'Everyday (recommended)': 'Alltag (empfohlen)',
    'Charge fully once': 'Einmal voll laden',
    'Stop charging at': 'Laden stoppen bei',
    '{max}%': '{max} %',
    'Starts charging again at {min}%': 'Lädt wieder ab {min} %',

    // Subtitle of the tile
    'Stops at {max}%': 'Stoppt bei {max} %',
    'Charging to 100% once': 'Lädt einmal auf 100 %',
    'Off': 'Aus',
    'Problem': 'Problem',
    'Not running': 'Läuft nicht',
    'Not available': 'Nicht verfügbar',
    'No answer': 'Keine Antwort',

    // State
    'The limit is off. Your battery charges to 100% as usual. When you turn it on, charging stops at {max}%.':
        'Die Grenze ist aus. Ihr Akku lädt wie gewohnt auf 100 %. Wenn Sie sie einschalten, stoppt das Laden bei {max} %.',
    'Your battery is protected. Charging is paused at {level}%.':
        'Ihr Akku ist geschützt. Das Laden ist bei {level} % pausiert.',
    'Charging is paused. Your battery is at {level}%, above your limit of {max}%. It only goes down when you use the laptop without the charger.':
        'Das Laden ist pausiert. Ihr Akku steht bei {level} % und damit über Ihrer Grenze von {max} %. Er sinkt nur, wenn Sie den Laptop ohne Ladegerät benutzen.',
    'Charging. It will stop at {max}%.':
        'Der Akku lädt. Bei {max} % wird gestoppt.',
    'The charger is connected. Charging will stop at {max}%.':
        'Das Ladegerät ist angeschlossen. Das Laden stoppt bei {max} %.',
    'Running on battery at {level}%. With the charger connected, charging stays paused until the battery is down to {min}%.':
        'Akkubetrieb bei {level} %. Mit angeschlossenem Ladegerät bleibt das Laden pausiert, bis der Akku auf {min} % gesunken ist.',
    'Running on battery at {level}%. With the charger connected, it charges up to {max}%.':
        'Akkubetrieb bei {level} %. Mit angeschlossenem Ladegerät lädt der Akku bis {max} %.',
    'Charging to 100% once. After that, the limit of {max}% applies again.':
        'Der Akku lädt einmal auf 100 %. Danach gilt wieder die Grenze von {max} %.',
    'Your battery will charge to 100% once when you connect the charger. After that, the limit of {max}% applies again.':
        'Der Akku lädt einmal auf 100 %, sobald Sie das Ladegerät anschließen. Danach gilt wieder die Grenze von {max} %.',
    'The battery is already full.': 'Der Akku ist schon voll.',
    'The limit only affects charging. Without the charger, the battery drains as usual.':
        'Die Grenze betrifft nur das Laden. Ohne Ladegerät entlädt sich der Akku wie gewohnt.',

    // Problems
    'The battery level can’t be read, so charging is not limited.':
        'Der Akkustand ist nicht lesbar. Deshalb wird das Laden nicht begrenzt.',
    'The battery doesn’t respond as expected, so the limit may not work. ChargeWarden keeps trying.':
        'Der Akku reagiert nicht wie erwartet. Die Grenze wirkt deshalb vielleicht nicht. ChargeWarden versucht es weiter.',
    'The settings file is damaged. The default limit is used until you choose one here.':
        'Die Einstellungsdatei ist beschädigt. Bis Sie hier eine Grenze wählen, gilt der Standardwert.',
    'The ChargeWarden service isn’t running, so your battery charges without a limit. Restarting the laptop usually helps.':
        'Der ChargeWarden-Dienst läuft nicht. Ihr Akku lädt deshalb ohne Grenze. Meist hilft ein Neustart des Laptops.',
    'ChargeWarden can’t control the battery of this laptop. The model isn’t supported yet, or the acpi_call driver is missing. Your battery charges as usual.':
        'ChargeWarden kann den Akku dieses Laptops nicht steuern. Das Modell wird noch nicht unterstützt, oder der Treiber acpi_call fehlt. Ihr Akku lädt wie gewohnt.',
    'The ChargeWarden service isn’t answering. Trying again…':
        'Der ChargeWarden-Dienst antwortet nicht. Neuer Versuch …',
    'Only administrators of this computer can change the limit.':
        'Nur Administratoren dieses Computers können die Grenze ändern.',
    'The new limit could not be saved. The old one still applies.':
        'Die neue Grenze konnte nicht gespeichert werden. Die alte gilt weiter.',
    'The limit could not be changed. Please try again.':
        'Die Grenze konnte nicht geändert werden. Bitte versuchen Sie es erneut.',
};

export const TABLES = {de: GERMAN};

/**
 * Return the function that translates texts.
 *
 * @param {string[]} languages - in order of preference, such as ['de_DE', 'de', 'C']
 */
export function translator(languages) {
    let table = {};
    for (const name of languages) {
        const language = name.split(/[_.@]/)[0];
        if (TABLES[language])
            table = TABLES[language];
        if (TABLES[language] || language === 'en')
            break;
    }
    return (text, values = {}) => (table[text] ?? text)
        .replaceAll(' %', `${NBSP}%`)
        .replace(/\{(\w+)\}/g, (_match, name) => values[name]);
}
