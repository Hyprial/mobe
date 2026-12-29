import assert from 'node:assert/strict';
import { launchBrowser } from '../../support/browser.mjs';
import { inBrowser, product } from '../journey.mjs';
import { item, select } from '../publication.mjs';
import { invitations } from './invitation.mjs';
import { observeRecovery } from './evidence.mjs';
import { cancel, loseReceipt, reread, unavailable } from './owner.mjs';
import { authoritative, lostGroup, lostOrganization, prepare, retained, socket } from './rights.mjs';

async function exercise(session, oldWindow, lab, unchanged, { check, block }) {
  console.log('F08.02 verifying the invitation observer');
  const invites = await invitations(lab, block);
  await check('outcome', () => unavailable(session, lab));
  if (!await check('action', async () => {
    await cancel(session, lab);
    await unchanged();
    console.log('F08.02 cancellation preserved all rosters, both scoped admissions and group history');
  })) return;
  await check('action', invites.cancelled);
  let dialog;
  const submitted = await check('action', async () => {
    dialog = await loseReceipt(session, lab);
  });
  if (!submitted) return;
  let verified = false;
  await check('outcome', async () => {
    verified = await authoritative(lab, block);
    if (verified) console.log('F08.02 owner roster confirms only the selected seat is gone');
  });
  const recover = (label, test) => check('recovery', async () => {
    console.log('F08.02 recovery checking', label);
    await observeRecovery(label, test, block);
  });
  await recover('owner roster reload', () => reread(session, lab, dialog));
  if (!verified) {
    block('recovery', 'no independently verified removal');
    return;
  }
  await recover('retained member', () => retained(lab));
  await recover('removed organization', () => lostOrganization(lab, block));
  await recover('removed group', () => lostGroup(lab, block));
  if (oldWindow) {
    await recover('old window', async () => {
      await item(oldWindow, lab.original).waitFor({ state: 'hidden' });
    });
  }
  await recover('old invitation', invites.revoked);
  await recover('final membership', async () => {
    await authoritative(lab, block);
    assert.equal(session.count('org.remove'), 3);
  });
  block('recovery', 'separate non-owner with verified group ownership unavailable');
}

await product('F08.02', async steps => {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const chunks = [];
  for await (const data of process.stdin) chunks.push(data);
  const lab = JSON.parse(Buffer.concat(chunks).toString());
  const unchanged = await prepare(lab);
  console.log('F08.02 two namesakes, three members and authoritative group admissions verified');
  const [owner, , target] = lab.peers;
  const browser = await launchBrowser();
  const visit = (actor, exercise) => inBrowser({ browser, root: actor.root, socket: socket(actor), visit: exercise });
  try {
    await visit(target, async ({ page }) => {
      console.log('F08.02 opened the selected member window');
      const opened = await steps.check('action', async () => {
        await select(page, lab.group);
        await item(page, lab.original).getByText(lab.marker, { exact: true }).first().waitFor();
      });
      await visit(owner, session => exercise(session, opened ? page : null, lab, unchanged, steps));
    });
  } finally {
    await browser.close();
  }
}).catch(error => {
  const frame = error.stack?.match(/(?:membership|verify|rights|owner|invitation|daemon|journey|evidence|cli|browser)\.mjs:\d+:\d+/)?.[0];
  const cause = /^IPC [a-z.]+ (timed out|closed before response)$/.test(error.message) ? 'IPC unavailable' :
    error.message.startsWith('GUI did not publish startup JSON') ? 'GUI startup timeout' : 'incomplete setup';
  console.error('F08.02 runner', error.name, frame, cause);
  process.exitCode = 2;
});
