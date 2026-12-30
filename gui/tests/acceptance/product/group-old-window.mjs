import assert from 'node:assert/strict';

export const withoutGroup = (page, group) => page.locator('[data-recents="ready"], [data-recents="empty"]')
  .filter({ hasNot: page.locator(`.recents__error, [data-conversation-id="${group}"]`) });

export async function secondWindow(opener, { button, org }) {
  const { origin } = new URL(opener.url());
  const [page] = await Promise.all([
    opener.waitForEvent('popup'),
    opener.evaluate(() => { window.open('about:blank', '_blank'); }),
  ]);
  let ready = false;
  try {
    assert.notEqual(page, opener);
    assert.equal(page.context(), opener.context());
    assert.equal(await page.opener(), opener);
    assert.equal(page.url(), 'about:blank');
    page.setDefaultTimeout(12_000);
    page.setDefaultNavigationTimeout(45_000);
    await page.route('**/*', route => {
      const next = new URL(route.request().url());
      return next.origin === origin || next.protocol === 'data:' ? route.continue() : route.abort();
    });
    await page.routeWebSocket('**/*', socket => socket.close());
    await page.goto(origin, { waitUntil: 'domcontentloaded' });
    assert.equal(new URL(page.url()).origin, origin);
    await page.locator('.app-frame').waitFor();
    await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
    const menu = page.getByRole('group', { name: '切换组织' });
    const choice = menu.locator('[data-org="' + org + '"]').getByRole('button').first();
    if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
    else await choice.click();
    await menu.waitFor({ state: 'hidden' });
    ready = true;
    return page;
  } finally {
    if (!ready) await page.close();
  }
}

export async function verifyOldWindow(page, box, group, {
  departed = false, probe = '重连后旧群探针', draft = '旧窗口草稿',
} = {}) {
  const view = page.locator('section[data-page="chat"]');
  const send = view.getByRole('button', { name: '发送', exact: true });
  const status = view.locator('.group-departure').getByText(departed ? '已退出群聊' : '你已被移出该群', { exact: true });
  const closed = status.or(view.getByText('选择一个对话', { exact: true }));
  const removed = view.getByText('你已被移出该群，无法继续在群内发言', { exact: true });
  try {
    await withoutGroup(page, group).waitFor({ timeout: 50_000 });
    await (departed ? closed : closed.or(removed)).waitFor();
    assert.ok(await withoutGroup(page, group).isVisible());
    assert.equal(await view.locator('[data-message-id]').count(), 0);
    assert.equal(await view.getByText(draft, { exact: true }).count(), 0);
    if (await box.isVisible()) {
      assert.equal(await box.inputValue(), '');
      assert.equal(await box.isEditable(), false);
    }
    assert.ok(!await send.isVisible() || !await send.isEnabled());
  } finally {
    if (await box.isVisible() && await box.isEditable()
        && await view.getAttribute('data-chat-kind') === 'group') {
      await box.fill(probe);
      if (await send.isVisible() && await send.isEnabled()) await send.click();
      assert.fail('重连后原群输入框仍可编辑');
    }
  }
}
