// Run by test_extension.py: gjs -m client.test.js SOCKET MESSAGE [cancel]
// Prints the reply or the error code as JSON.
import Gio from 'gi://Gio';
import {isCancelled, request} from '../../extension/client.js';

const [path, message, cancel] = ARGV;
const cancellable = new Gio.Cancellable();
let result;
try {
    const pending = request(JSON.parse(message), cancellable, path);
    if (cancel)
        cancellable.cancel();
    result = await pending;
} catch (error) {
    result = {code: isCancelled(error) ? 'cancelled' : error.code};
}
print(JSON.stringify(result));
