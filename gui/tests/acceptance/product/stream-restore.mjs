import { run } from './support/runtime.mjs';
import { interrupt } from './delivery-interruption.mjs';

await run({ 'F29.01': interrupt('lookup') });
