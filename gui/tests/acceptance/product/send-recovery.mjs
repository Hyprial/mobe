import { readAndMention } from './receipt-progress.mjs';
import { run } from './support/runtime.mjs';
import { interrupt } from './delivery-interruption.mjs';

await run({
  'F12.02': interrupt('before-write'),
  'F28.03': async evidence => {
    await interrupt('receipt')(evidence);
    await evidence.step('device-and-read', readAndMention);
  },
});
