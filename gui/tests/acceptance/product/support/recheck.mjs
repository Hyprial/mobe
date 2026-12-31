import assert from 'node:assert/strict';
import { waitFor } from '../../support/home.mjs';
import { button, messages } from './chat.mjs';

export const attempts = view => view.calls.filter(c => ['message.send', 'conversations.post'].includes(c.method));

export function verifiedRow(call, document, id, text) {
  assert.equal(call.params.conversationId, document);
  assert.equal(call.answer.ok, true);
  const page = call.answer.result;
  assert.equal(page.ok, true);
  assert.equal(page.conversationId, document);
  assert.equal(page.recordAvailable, true);
  assert.equal(page.pageCompleteness, 'complete');
  const matches = page.entries.filter(row => row.messageId === id);
  assert.equal(matches.length, 1);
  const [row] = matches;
  assert.equal(row.kind, 'message');
  assert.ok(!row.bodyOmitted);
  assert.equal(row.message, text);
  return row;
}

export async function inspect(view, document, id, text) {
  const { page, calls } = view;
  const original = messages(page).and(page.locator('[data-message-id=' + JSON.stringify(id) + ']'));
  await original.waitFor();
  const count = attempts(view).length;
  await button(original, '消息操作').click();
  const panel = page.getByRole('dialog', { name: '消息详情' });
  await panel.waitFor();
  return {
    panel,
    close: () => button(panel, '关闭对话框').click(),
    async recheck() {
      const since = calls.length;
      await button(panel, '重新核实').click();
      await panel.getByRole('status').filter({ hasText: '已写入原对话' }).waitFor();
      const reads = () => calls.slice(since).filter(c => c.method === 'conversations.history' && c.params.mode === 'tail');
      await waitFor(() => reads().some(c => c.answer), 'detail history');
      const proof = reads().find(c => c.answer?.result?.entries?.some(row => row.messageId === id));
      assert.ok(proof);
      const entry = verifiedRow(proof, document, id, text);
      assert.equal(attempts(view).length, count);
      assert.equal(await original.count(), 1);
      return { entry, status: await panel.getByRole('status').innerText() };
    },
  };
}
