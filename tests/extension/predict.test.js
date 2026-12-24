// Run by test_extension.py: gjs -m predict.test.js '[[status, message], ...]'
// Prints the predicted statuses as JSON.
import {predict} from '../../extension/messages.js';

print(JSON.stringify(JSON.parse(ARGV[0]).map(([status, message]) =>
    predict(status, message))));
