import { checkDesktop } from './desktop.mjs';
import { checkDiagnosis, readAccount } from './connection.mjs';

await checkDesktop('F31.03', checkDiagnosis, readAccount);
