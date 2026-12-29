/** F24.06. Only the direct publication dialog can establish draft recovery. */
import assert from 'node:assert/strict';
import { evictGuiSession, returnToForeground } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { sharedPost } from './shared-post.mjs';
import { button, product } from './journey.mjs';
import { cancelDraft, checkDraft, openDraft, reopenDraft, startDraft } from './draft-dialog.mjs';
import {
  compose, field, item, labels, listed, method, mode, select, submit, tags, text, verifySingle, writer,
} from './publication.mjs';

async function renew({ page, initialSession }) {
  const origin = new URL(page.url()).origin;
  const session = await initialSession;
  await delay(700);
  await evictGuiSession(page, origin, session);
  const next = page.waitForResponse(r => r.url() === origin + '/daemon/session' && r.ok());
  await returnToForeground(page);
  assert.notEqual((await (await next).json()).generation, session.generation);
}

async function switchGroups(session, verifyOther) {
  const { page, fixture: { groups }, originals } = session;
  await select(page, groups[1]);
  await page.getByRole('heading', { name: '其他测试群', exact: true }).waitFor();
  await verifyOther();
  await select(page, groups[0]);
  await item(page, originals[0].messageId).waitFor();
}

async function recapControl(session, before) {
  const { page, history, count, group } = session;
  const restored = async () => {
    assert.equal(await mode(page).getAttribute('aria-pressed'), 'true');
    assert.equal(await field(page).inputValue(), text);
    assert.equal(await labels(page).inputValue(), tags);
  };
  await compose(page);
  await mode(page).click();
  await mode(page).click();
  await restored();
  await switchGroups(session, async () => {
    assert.equal(await field(page).inputValue(), '');
    assert.equal(await labels(page).count(), 0);
  });
  await restored();
  await renew(session);
  await restored();
  assert.deepEqual(await history(), before);
  assert.equal(count('conversations.post') + count(method), 0);
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/conversations.post')),
    submit(page).click(),
  ]);
  assert.equal(response.status(), 200);
  const { result } = await response.json();
  assert.equal(result.conversationId, group);
  await item(page, result.messageId).getByText(text, { exact: true }).waitFor();
  const rows = (await history()).filter(r => r.message === text);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].messageId, result.messageId);
  assert.equal(rows[0].kind, 'recap');
  assert.equal(rows[0].published, false);
  assert.equal((await listed(session, { conversationId: group, blockId: result.messageId })).length, 0);
  assert.equal(count('conversations.post'), 1);
  assert.equal(count(method), 0);
  assert.equal(await field(page).inputValue(), '');
  await mode(page).click();
  assert.equal(await labels(page).inputValue(), '');
  console.log('draft control: recap restored across group and session changes, sent once, unpublished');
}

async function publishRestored(session, reopened, before) {
  const { page, history, count, group } = session;
  await checkDraft(reopened);
  await cancelDraft(reopened);
  await switchGroups(session, async () => {
    const other = await openDraft(page);
    await checkDraft(other, true);
    await cancelDraft(other);
  });
  const returned = await openDraft(page);
  await checkDraft(returned);
  await cancelDraft(returned);
  await renew(session);
  await item(page, session.originals[0].messageId).waitFor();
  const recovered = await openDraft(page);
  await checkDraft(recovered);
  assert.deepEqual(await history(), before);
  assert.equal(count('conversations.post') + count(method), 0);
  await button(recovered.dialog, '确认发布').click();
  await recovered.dialog.waitFor({ state: 'hidden' });
  const rows = (await history()).filter(row => row.message === text);
  assert.equal(rows.length, 1);
  assert.deepEqual(rows[0].tags, ['进度', '发布']);
  const post = await verifySingle(session, { conversationId: group, blockId: rows[0].messageId });
  assert.equal(post.message, text);
  assert.deepEqual(post.tags, ['进度', '发布']);
  const empty = await openDraft(page);
  await checkDraft(empty, true);
  await cancelDraft(empty);
  assert.equal((await history()).filter(row => row.message === text).length, 1);
}

await product('F24.06', async ({ check, block }) => {
  await writer(async session => {
    const { page, history } = session;
    const before = await history();
    const direct = await startDraft(page).isVisible();
    let reopened;
    const completed = await check('action', async () => {
      assert.ok(direct, 'missing direct publication entry');
      reopened = await reopenDraft(page);
    });
    if (!completed) {
      block('outcome', 'Did not cancel and reopen the direct publication dialog');
      if (!direct && await mode(page).isVisible()) await recapControl(session, before);
      return;
    }
    await check('outcome', () => publishRestored(session, reopened, before));
  });
  const result = await sharedPost({ draft: true });
  if (result.stage !== 'group-draft') {
    block('recovery', 'Two independent accounts must open the same group before checking loss of access');
    return;
  }
  console.log('draft scope', result.direct ? 'direct' : 'recap control', result.verified);
  if (!result.direct) {
    block('recovery', 'Recap isolation cannot establish direct publication draft isolation');
    return;
  }
  await check('recovery', async () => assert.equal(result.verified, true));
});
