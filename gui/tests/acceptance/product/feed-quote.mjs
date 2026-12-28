/** F26.02. Verify the two quote relationships before and after removing just the feed listing. */
import assert from 'node:assert/strict';
import { product } from './journey.mjs';
import { answer, authorText, followUp, openList, preserved, quoted, room, thread, withdraw } from './post-room.mjs';

await product('F26.02', async ({ check, block }) => {
  await room(async session => {
    const { page, posts: [ref], cards: [card] } = session;
    const ids = await thread(session);
    await check('action', async () => {
      await session.chat();
      await quoted(page, ids.parent, ref.blockId, followUp, authorText);
      await quoted(page, ids.child, ids.parent, answer, followUp);
    });
    await openList(page);
    await card.waitFor();
    const result = await withdraw(session);
    await check('outcome', async () => {
      await preserved(session, ids);
      assert.equal(result.prompted, true);
    });
    block('recovery', 'Unpublishing does not revoke membership. Cross-device source visibility checked in F26.04.');
  });
});
