/** F25.02. A dot must persist while a second post has not been fully shown. */
import { product } from './journey.mjs';
import { both, one, reading } from './reading.mjs';

await product('F25.02', async ({ check }) => {
  await reading(false, async session => {
    await check('action', () => one(session));
    await check('recovery', () => both(session));
  });
  await reading(true, async session => {
    await check('outcome', () => one(session));
    await check('recovery', () => both(session));
  });
});
