import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser } from '../support/browser.mjs';
import { checkReopened } from './group-reopen.mjs';

const targets = [{ group: 'former', title: '原群', markers: ['入群前', '在群时', '离群后'] }];

test('a terminal membership screen still requires complete recent and search evidence', async t => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    await page.route('**/*', route => route.abort());
    page.setDefaultTimeout(1_500);
    for (const [heading, problem, expected] of [
      ['已退出群聊', '', 'PASS'],
      ['你已被移出该群', 'search', 'FAIL'],
      ['已退出群聊', 'editor', 'FAIL'],
      ['你已被移出该群', 'message', 'FAIL'],
      ['你已被移出该群', 'incomplete', 'BLOCKED'],
      ['已退出群聊', 'incomplete-leak', 'FAIL'],
      ['已退出群聊', 'incomplete-delayed', 'FAIL'],
      ['正在核实本机退出进度', '', 'BLOCKED'],
    ]) {
      await t.test(heading + ' ' + problem, async () => {
        await page.setContent(`<div data-recents="empty">最近对话</div>
          <section data-page="chat" aria-label="群聊状态" data-chat-kind="group">
            <div class="group-departure"><h2>${heading}</h2></div>
            ${problem === 'editor' ? '<textarea aria-label="发消息"></textarea>' : ''}
            ${problem === 'message' ? '<div data-message-id="1">其他旧消息</div>' : ''}
          </section>
          <div class="app-sidebar"><button>搜索</button></div>
          <input type="search" aria-label="搜索对话">
          <ul data-chat-search="empty"><li>没有结果</li></ul>`);
        if (problem.startsWith('incomplete')) {
          await page.evaluate(kind => {
            const list = document.querySelector('[data-recents]');
            list.dataset.recents = 'ready';
            list.innerHTML = '<p class="recents__error">会话列表可能不完整</p>';
            const reveal = () => list.insertAdjacentHTML('beforeend', '<button data-conversation-id="former">原群</button>');
            if (kind === 'incomplete-leak') reveal();
            if (kind === 'incomplete-delayed') setTimeout(reveal, 200);
          }, problem);
        }
        await page.evaluate(leak => {
          const search = document.querySelector('input');
          search.addEventListener('input', () => {
            if (leak && search.value === '离群后') {
              document.querySelector('ul').innerHTML = '<li data-search-conversation-id="former">隐藏群</li>';
            }
          });
        }, problem === 'search');
        assert.equal(await checkReopened(page, targets), expected);
      });
    }
  } finally {
    await browser.close();
  }
});
