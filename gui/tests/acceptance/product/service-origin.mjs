import { fileURLToPath } from 'node:url';
import { verifyProvider } from './service-contacts.mjs';

await verifyProvider('F19.06', fileURLToPath(import.meta.url));
