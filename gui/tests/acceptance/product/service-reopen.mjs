import { fileURLToPath } from 'node:url';
import { verifyProvider } from './service-contacts.mjs';

await verifyProvider('F21.01', fileURLToPath(import.meta.url));
