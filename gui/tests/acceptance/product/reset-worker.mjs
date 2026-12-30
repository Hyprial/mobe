import { run } from './support/runtime.mjs';
import { resetWorker } from './reset.mjs';

await run({ 'F17.07': resetWorker });
