import { checkDesktop } from './desktop.mjs';
import { checkCurrent, readAccount } from './connection.mjs';

await checkDesktop('F31.01', checkCurrent, readAccount);
