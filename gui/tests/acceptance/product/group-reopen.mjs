const ready = '[data-recents]:is([data-recents="ready"], [data-recents="empty"]):not(:has(.recents__error))';
const chat = 'section[data-page="chat"]:is([data-chat-status="landing"], [data-chat-status="ready"], [data-chat-status="empty"])';

function currentView(page) {
  const terminal = page.locator('section[data-page="chat"][aria-label="群聊状态"] .group-departure')
    .getByText(/^(已退出群聊|你已被移出该群)$/);
  return page.locator(chat).or(terminal);
}

async function exposed(page, targets) {
  const departure = page.locator('section[data-page="chat"][aria-label="群聊状态"]');
  if (await departure.locator('[data-message-id]').count()) return true;
  const field = departure.getByRole('textbox', { name: '发消息', exact: true });
  if (await field.isVisible() && (await field.isEditable() || await field.inputValue())) return true;
  const send = departure.getByRole('button', { name: '发送', exact: true });
  if (await send.isVisible() && await send.isEnabled()) return true;
  return page.locator('[data-conversation-id], [data-search-conversation-id], section[data-page="chat"]')
    .evaluateAll((nodes, groups) => nodes.some(node => groups.some(({ group, title, markers }) =>
      node.getAttribute('data-conversation-id') === group
      || node.getAttribute('data-search-conversation-id') === group
      || [title, ...markers].some(text => node.textContent.includes(text)))), targets);
}

export async function checkReopened(page, targets) {
  if (!targets.length || targets.some(t => !t.group || !t.title || !t.markers?.length)) return 'BLOCKED';
  try {
    if (await exposed(page, targets)) return 'FAIL';
    await page.locator(ready).waitFor();
    if (await exposed(page, targets)) return 'FAIL';
    await currentView(page).waitFor();
    await page.locator('.app-sidebar').getByRole('button', { name: '搜索', exact: true }).click();
    const search = page.getByRole('searchbox', { name: '搜索对话', exact: true });
    for (const query of targets.flatMap(t => [t.title, ...t.markers])) {
      await search.fill(query);
      await page.locator('[data-chat-search="ready"], [data-chat-search="empty"]').waitFor();
      if (await exposed(page, targets)) return 'FAIL';
      if (await search.inputValue() !== query) return 'BLOCKED';
    }
    await page.keyboard.press('Escape');
    await page.locator(ready).waitFor();
    await currentView(page).waitFor();
    return await exposed(page, targets) ? 'FAIL' : 'PASS';
  } catch (error) {
    if (error.name === 'TimeoutError') return await exposed(page, targets) ? 'FAIL' : 'BLOCKED';
    throw error;
  }
}

async function run({ url, org, targets }) {
  const { launchBrowser } = await import('../support/browser.mjs');
  const browser = await launchBrowser();
  try {
    const origin = new URL(url).origin;
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
    page.setDefaultTimeout(12_000);
    page.setDefaultNavigationTimeout(40_000);
    await page.route('**/*', route => {
      const next = new URL(route.request().url());
      return next.origin === origin || next.protocol === 'data:' ? route.continue() : route.abort();
    });
    await page.routeWebSocket('**/*', socket => socket.close());
    await page.goto(url, { waitUntil: 'domcontentloaded' });
    await page.locator('.app-frame').waitFor();
    if (org) {
      await page.locator('.app-sidebar').getByRole('button', { name: '当前组织，点击切换' }).click();
      const menu = page.getByRole('group', { name: '切换组织' });
      const choice = menu.locator('[data-org="' + org + '"]').getByRole('button').first();
      if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
      else await choice.click();
      await menu.waitFor({ state: 'hidden' });
    }
    return await checkReopened(page, targets);
  } finally {
    await browser.close();
  }
}

if (import.meta.main) {
  let input = '';
  for await (const chunk of process.stdin) input += chunk;
  process.stdout.write(await run(JSON.parse(input)));
}
