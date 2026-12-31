import assert from 'node:assert/strict';
import { waitFor } from '../../support/home.mjs';
import { Unavailable } from './runtime.mjs';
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

export async function requireRecheck(check) {
  assert.ok(await check.isVisible(), 'Expected the original message to offer a history recheck');
}

export function verifyClick(calls, document, id, text) {
  const reads = calls.filter(c => c.method === 'conversations.history');
  assert.equal(reads.length, 1);
  const [call] = reads;
  assert.equal(call.params.mode, 'tail');
  assert.equal(call.params.conversationId, document);
  if (!call.answer) throw new Unavailable('No recorded history response');
  return { entry: verifiedRow(call, document, id, text), answer: call.answer };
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
      const check = button(panel, '重新核实');
      await requireRecheck(check);
      const since = calls.length;
      await check.click();
      const reads = () => calls.slice(since).filter(c => c.method === 'conversations.history');
      await waitFor(() => reads().length > 1 || reads()[0]?.answer, 'history response').catch(error => {
        verifyClick(reads(), document, id, text);
        throw error;
      });
      verifyClick(reads(), document, id, text);
      const result = panel.getByRole('status').filter({ hasText: '已写入原对话' });
      await result.waitFor();
      const status = await result.innerText();
      assert.equal(await original.count(), 1);
      const verify = () => {
        assert.equal(attempts(view).length, count);
        return verifyClick(reads(), document, id, text);
      };
      return { ...verify(), status, verify };
    },
  };
}
