import { run } from './support/runtime.mjs';
import { interrupt } from './delivery-interruption.mjs';

await run({
  'F12.02': interrupt('before-write'),
  'F28.03': interrupt('receipt'),
});
