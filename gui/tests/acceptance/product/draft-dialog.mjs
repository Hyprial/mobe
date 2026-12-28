import assert from 'node:assert/strict';
import { chatPage } from '../support/browser.mjs';
import { button } from './journey.mjs';
import { tags, text } from './publication.mjs';

export const startDraft = page => button(chatPage(page), '发动态');

export async function openDraft(page) {
  await startDraft(page).click();
  const dialog = page.getByRole('dialog').filter({ has: button(page, '确认发布') });
  await dialog.waitFor();
  const body = dialog.getByRole('textbox', { name: /正文/ }).or(dialog.locator('textarea'));
  const tagInput = dialog.getByRole('textbox', { name: /标签/ }).or(dialog.getByPlaceholder(/标签/));
  await body.waitFor();
  await tagInput.waitFor();
  return { dialog, body, tagInput };
}

export async function cancelDraft({ dialog }) {
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
}

export async function reopenDraft(page) {
  const draft = await openDraft(page);
  await draft.body.fill(text);
  await draft.tagInput.fill(tags);
  await cancelDraft(draft);
  return openDraft(page);
}

export async function checkDraft({ body, tagInput }, empty = false) {
  assert.equal(await body.inputValue(), empty ? '' : text);
  assert.equal(await tagInput.inputValue(), empty ? '' : tags);
}
