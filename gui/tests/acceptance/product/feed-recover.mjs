/** F26.04. Shared source, recovered post and loss of access are different preconditions. */
import assert from 'node:assert/strict';
import { product } from './journey.mjs';
import { sharedPost } from './shared-post.mjs';

await product('F26.04', async ({ check, block }) => {
  const result = await sharedPost();
  if (result.stage !== 'visible') {
    for (const key of ['action', 'outcome', 'recovery']) block(key, result.stage);
    return;
  }
  await check('action', async () => assert.ok(result.samples.at(-1)[2]));
  await check('outcome', async () => assert.ok(result.restored));
  if (result.restored) await check('recovery', async () => assert.ok(result.denied && result.writeDenied));
  if (!result.departure?.restored) block('recovery', 'Self-departure needs a second available group');
  else await check('recovery', async () => {
    const own = result.departure;
    assert.ok(own.left && own.denied && own.writeDenied);
  });
  block('outcome', 'Restart checks recovery on the same computer, migration is outside scope');
  block('action', 'Isolated participants share one physical host. A second computer is still required.');
});
