// Talks to the ChargeWarden service. Everything is asynchronous, so a slow or
// missing service never blocks the desktop.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

export const SOCKET_PATH = '/run/chargewarden/control.sock';

const TIMEOUT = 15; // seconds, longer than two firmware calls waiting for the lock
const MAX_MESSAGE = 4096;

const UNIT_PATH = '/org/freedesktop/systemd1/unit/chargewarden_2eservice';
const EXIT_UNSUPPORTED = 3; // the same number as in daemon.py

Gio._promisify(Gio.SocketClient.prototype, 'connect_async');
Gio._promisify(Gio.OutputStream.prototype, 'write_bytes_async');
Gio._promisify(Gio.InputStream.prototype, 'read_bytes_async');
Gio._promisify(Gio.IOStream.prototype, 'close_async');
Gio._promisify(Gio.DBusConnection.prototype, 'call');

/** `code` is 'not-running', 'no-answer' or a code from control.py. */
export class ServiceError extends Error {
    constructor(code, message) {
        super(message);
        this.code = code;
    }
}

/**
 * Send one command and return the reply: {status, may_change}.
 *
 * @param {object} message - for example {command: 'set', min: 75, max: 80}
 * @param {Gio.Cancellable} cancellable - cancelling rejects with a Gio error
 * @param {string} path - the socket
 */
export async function request(message, cancellable, path = SOCKET_PATH) {
    const client = new Gio.SocketClient({
        family: Gio.SocketFamily.UNIX,
        type: Gio.SocketType.SEQPACKET,
        timeout: TIMEOUT,
    });
    let connection = null;
    let data;
    try {
        connection = await client.connect_async(
            Gio.UnixSocketAddress.new(path), cancellable);
        await connection.get_output_stream().write_bytes_async(
            new GLib.Bytes(new TextEncoder().encode(JSON.stringify(message))),
            GLib.PRIORITY_DEFAULT, cancellable);
        const bytes = await connection.get_input_stream().read_bytes_async(
            MAX_MESSAGE, GLib.PRIORITY_DEFAULT, cancellable);
        data = bytes.toArray();
    } catch (error) {
        if (isCancelled(error))
            throw error;
        const missing = !connection &&
            (error.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.NOT_FOUND) ||
             error.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CONNECTION_REFUSED));
        throw new ServiceError(missing ? 'not-running' : 'no-answer', error.message);
    } finally {
        connection?.close_async(GLib.PRIORITY_DEFAULT, null).catch(() => {});
    }

    let reply;
    try {
        reply = JSON.parse(new TextDecoder().decode(data));
    } catch (error) {
        throw new ServiceError('no-answer', error.message);
    }
    if (reply.error)
        throw new ServiceError(reply.code ?? 'no-answer', reply.error);
    return reply;
}

/**
 * Whether the service gave up because it can't work on this laptop. It is not
 * running then, so systemd has to say why. Reading this needs no permission.
 */
export async function isUnsupported(cancellable) {
    try {
        const reply = await Gio.DBus.system.call(
            'org.freedesktop.systemd1', UNIT_PATH,
            'org.freedesktop.DBus.Properties', 'Get',
            new GLib.Variant('(ss)',
                ['org.freedesktop.systemd1.Service', 'ExecMainStatus']),
            new GLib.VariantType('(v)'),
            Gio.DBusCallFlags.NONE, 5000, cancellable);
        return reply.recursiveUnpack()[0] === EXIT_UNSUPPORTED;
    } catch (error) {
        if (isCancelled(error))
            throw error;
        return false;
    }
}

export function isCancelled(error) {
    return error?.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED) ?? false;
}
