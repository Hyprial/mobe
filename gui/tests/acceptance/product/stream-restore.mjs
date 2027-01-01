import { run } from './support/runtime.mjs';
import { interrupt } from './delivery-interruption.mjs';

import { restoredGroup } from './stream-recheck.mjs';

await run({
  'F29.01': async evidence => {
    await interrupt('lookup')(evidence);
    await evidence.step('detail-revoke', restoredGroup);
  },
});
