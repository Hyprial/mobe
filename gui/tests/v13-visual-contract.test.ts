// PR-A 窄视觉合同（GUI-REL-A-LOCAL-001）：只覆盖 P1–P4 + X1/X2 的目标选择器。
//
// 性质声明（返修 2）：本文件是 **static source-value guard, not rendered acceptance**。
// 它只检查样式表/组件源码里的取值，不能证明任一选择器在真实页面上渲染；
// 真实渲染验收不在本文件范围（原 v13-visual-snapshot.mjs 已删除）。
// 不引用首次设置、workspace、onboarding 的旧断言。
// 旧界面退场（GUI rework F-d1，2026-12-08）：开始页推荐卡（X1）随开始页删除，
// 其取值守卫一并删除。本地通知中心的条目（`.notif-item`）随通知中心删除
// （GUI 重构 F，2026-12-09），其取值守卫一并删除；toast 的守卫保留。
// 旧聊天页退场（GUI rework P1 layer G，2026-12-09）：P2 的聊天容器守卫改指新聊天视图
// `src/features/chat/impl/chat.css`：容器 `.chat-view` 不设圆角，消息气泡用圆角 token；
// 气泡取值按 P1 设计为 `--ui-radius-lg`（旧 `.chat-workspace__message` 为 md）。
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const read = (path: string) => readFileSync(resolve(process.cwd(), path), 'utf8');

const primitivesCss = read('src/styles/primitives.css');
const buttonSource = read('src/components/ui/button.tsx');
const chatCss = read('src/features/chat/impl/chat.css');
const recentsCss = read('src/features/chat/impl/recents/recents.css');
const recentsViewSource = read('src/features/chat/impl/recents/RecentsView.tsx');
const shellCss = read('src/app/shell/shell.css');
const notificationCss = read('src/components/notification.css');
const agentsCss = read('src/features/agents/impl/agents.css');
const platformsCss = read('src/features/connections/impl/views/platforms.css');
const shellFramesCss = read('src/components/shell/shell.css');
const chatPanelsCss = read('src/features/chat/impl/panel/panels.css');
const agentPanelSource = read('src/features/agents/impl/panel/AgentPanelView.tsx');
const contactsCss = read('src/features/account/impl/contacts/contacts.css');
const groupNewSource = read('src/features/chat/impl/new/GroupNewView.tsx');
const memberSelectionSource = read('src/features/chat/impl/members/MemberSelection.tsx');
const orgOverviewCss = read('src/features/org/impl/overview/org-overview.css');
const orgManageCss = read('src/features/org/impl/manage/org-manage.css');
const orgEntryCss = read('src/features/org/impl/entry/org-entry.css');
const chatNewCss = read('src/features/chat/impl/new/new.css');
const deviceToolsCss = read('src/features/model/impl/views/device-tools.css');
const feedCss = read('src/features/feed/impl/feed.css');

const escape = (selector: string) => selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

function block(source: string, selector: string): string {
  const match = source.match(new RegExp(`(?:^|\\n)[ \\t]*${escape(selector)}\\s*\\{([^}]*)\\}`, 's'));
  expect(match, `missing CSS rule for ${selector}`).not.toBeNull();
  return (match?.[1] ?? '').replace(/\s+/g, ' ').trim();
}

function grouped(source: string, selectors: readonly string[]): string {
  const flat = source.replace(/\s+/g, ' ');
  const signature = selectors.join(', ');
  const index = flat.indexOf(`${signature} {`);
  expect(index, `missing CSS rule group for ${signature}`).toBeGreaterThanOrEqual(0);
  return flat.slice(index + signature.length + 2, flat.indexOf('}', index)).trim();
}

describe('PR-A P1 shared field primitive', () => {
  it('sizes field sub-controls with control/space/radius tokens', () => {
    const rule = grouped(primitivesCss, ['.ui-field :is(input, select, textarea)', '.ui-native-control']);
    expect(rule).toContain('min-height: var(--ui-control-height-md);');
    expect(rule).toContain('padding: 0 var(--ui-space-5);');
    expect(rule).toContain('border-radius: var(--ui-radius-pill);');
    expect(rule).toContain('background: var(--ui-input-fill);');
  });

  it('keeps textarea on the same padding and height', () => {
    const rule = grouped(primitivesCss, ['.ui-field textarea', 'textarea.ui-native-control']);
    expect(rule).toContain('border-radius: var(--ui-radius-md);');
    expect(rule).toContain('padding: var(--ui-space-3) var(--ui-space-5);');
    expect(rule).not.toMatch(/padding-block\s*:/);
  });
});

describe('PR-A P1 button', () => {
  it('uses pill radius, 500 weight and 48/40px control heights', () => {
    expect(buttonSource).toContain('tw:rounded-[var(--ui-radius-pill)]');
    expect(buttonSource).toContain('tw:font-medium');
    expect(buttonSource).not.toContain('tw:font-bold');
    expect(buttonSource).toContain(
      "default: 'tw:min-h-[var(--ui-control-height-md)] tw:px-6 tw:py-0 tw:text-base'",
    );
    expect(buttonSource).toContain(
      "sm: 'tw:min-h-[var(--ui-control-height-sm)] tw:px-4.5 tw:py-0 tw:text-sm'",
    );
    expect(buttonSource).toContain('data-slot="button"');
  });
});

describe('PR-A P2 chat containers', () => {
  it('keeps the chat view flush and rounds message bubbles with a radius token', () => {
    expect(block(chatCss, '.chat-view')).not.toContain('border-radius');
    expect(block(chatCss, '.chat-message__bubble')).toContain('border-radius: var(--ui-radius-lg);');
  });
});

describe('GUI refresh batch 3 shared chat surfaces', () => {
  it('keeps one recent-list heading and reserves the picker as a compact action', () => {
    const heading = block(recentsCss, '.recents__heading');
    expect(heading).toContain('min-height: var(--ui-control-height-sm);');
    expect(block(recentsCss, '.recents__heading h2')).toContain('font-size: var(--ui-text-sm);');
    expect(block(recentsCss, '.recents__new')).toContain('justify-content: flex-end;');
    expect(recentsViewSource).toContain('aria-label="新建对话"');
    expect(recentsViewSource).toContain('>新建</Button>');
    expect(recentsViewSource).toContain('row.conversationIds.includes(model.selectedId)');
  });

  it('keeps sidebar badges in dedicated geometry and removes the account trigger surface', () => {
    expect(block(shellCss, '.app-sidebar__footer')).toContain('--app-sidebar-badge-inset: var(--ui-space-2);');
    expect(block(shellCss, '.app-sidebar__footer')).toContain('--app-sidebar-badge-reserve: calc(var(--ui-space-8) + var(--ui-space-2));');
    expect(block(shellCss, '.app-sidebar__footer .app-sidebar__feed')).toContain('padding-inline-end: var(--app-sidebar-badge-reserve);');
    expect(block(shellCss, '.app-sidebar__count')).toContain('right: var(--app-sidebar-badge-inset);');
    expect(block(shellCss, '.app-sidebar__dot')).toContain('right: var(--app-sidebar-badge-inset);');
    expect(block(shellCss, '.app-sidebar__round .ui-icon-button__badge')).toContain('top: calc(-1 * var(--ui-space-1));');
    expect(block(shellCss, '.app-sidebar__round .ui-icon-button__badge')).toContain('right: calc(-1 * var(--ui-space-1));');
    expect(block(shellCss, '.app-sidebar__account')).toContain('box-shadow: none;');
  });
});

describe('PR-A P3 notifications', () => {
  it('rounds toasts to the approved values', () => {
    expect(block(notificationCss, '.toast')).toContain('padding: var(--ui-space-3) var(--ui-space-4);');
    expect(block(notificationCss, '.toast')).toContain('border-radius: var(--ui-radius-md);');
    expect(block(notificationCss, '.toast-tone')).toContain('font-weight: 600;');
    expect(block(notificationCss, '.toast-tone')).not.toContain('border');
  });
});

describe('C16 object panel geometry', () => {
  it('keeps the panel frame fixed while its body owns scrolling', () => {
    const frame = block(shellFramesCss, '.ui-object-panel');
    const body = block(shellFramesCss, '.ui-object-panel__body');
    expect(frame).toContain('height: 100%;');
    expect(frame).toContain('overflow: hidden;');
    expect(body).toContain('overflow-y: auto;');
    expect(body).toContain('overscroll-behavior: contain;');
  });

  it('keeps member actions in a stable right column and gives role actions the full panel width', () => {
    const member = block(chatPanelsCss, '.chat-panel__member-row > .ui-list-row');
    const switchColumn = block(chatPanelsCss, '.chat-panel__member-row > .ui-switch');
    const roleActions = block(chatPanelsCss, '.chat-panel__role-actions');
    const roleButton = block(chatPanelsCss, '.chat-panel__role-actions > .ui-button');
    expect(member).toContain('min-height: 51px;');
    expect(member).toContain('padding-inline: var(--ui-space-3);');
    expect(switchColumn).toContain('min-width: 40px;');
    expect(roleActions).toContain('grid-template-columns: minmax(0, 1fr);');
    expect(roleButton).toContain('width: 100%;');
  });

  it('uses the shared 48px identity avatar in the Agent panel', () => {
    expect(agentPanelSource).toContain('activity={model.activity} size={48} decorative');
  });
});

describe('PR-A P4 agent, connections and provider login', () => {
  it('sizes agent form controls and dialog', () => {
    const controls = block(primitivesCss, '.ui-native-control');
    expect(controls).toContain('padding: 0 var(--ui-space-5);');
    expect(controls).toContain('border-radius: var(--ui-radius-pill);');
    expect(controls).toContain('min-height: var(--ui-control-height-md);');
    expect(agentsCss).not.toContain('.agent-form-guide');
    const dialog = block(agentsCss, '.agent-dialog');
    expect(dialog).toContain('width: min(480px, 100%);');
    expect(dialog).toContain('padding: var(--ui-space-6);');
    expect(dialog).toContain('border-radius: var(--ui-radius-lg);');
  });

  it('pads the platform row', () => {
    const rule = block(platformsCss, '.platform-row');
    expect(rule).toContain('padding: var(--ui-space-3) 0;');
    expect(rule).toContain('border-bottom: 1px solid var(--ui-border);');
  });

  it('keeps empty, loading and error states centered and readable', () => {
    const state = block(primitivesCss, '.ui-state');
    expect(state).toContain('box-sizing: border-box;');
    expect(state).toContain('align-content: center;');
    expect(state).toContain('max-width: var(--ui-measure-content);');
    expect(state).toContain('min-height: 180px;');
    expect(state).toContain('margin-inline: auto;');
    expect(state).toContain('border: 1px solid var(--ui-border);');
    expect(state).toContain('border-radius: var(--ui-radius-lg);');
  });

  it('keeps feed headers and card actions shrinkable on narrow screens', () => {
    const headerActions = block(feedCss, '.feed-header__actions');
    const cardActions = block(feedCss, '.feed-card__body > .feed-card__actions');
    expect(headerActions).toContain('flex-wrap: wrap;');
    expect(headerActions).toContain('justify-content: flex-end;');
    expect(headerActions).toContain('min-width: 0;');
    expect(cardActions).toContain('flex-wrap: wrap;');
    expect(cardActions).toContain('min-width: 0;');
    expect(feedCss).toContain('max-width: var(--ui-measure-content);');
  });
});

describe('Batch 4 member directory surfaces', () => {
  it('constrains the contacts directory and groups rows into a readable surface', () => {
    const body = block(contactsCss, '.contacts__body');
    const list = block(contactsCss, '.contacts__list');
    const row = block(contactsCss, '.contacts__row > .ui-list-row');
    expect(body).toContain('max-width: var(--ui-measure-content);');
    expect(list).toContain('padding: var(--ui-space-1);');
    expect(list).toContain('border-radius: var(--ui-radius-row);');
    expect(row).toContain('min-height: 46px;');
    expect(row).toContain('padding-inline: var(--ui-space-3);');
    expect(block(contactsCss, '.contacts__message-unconfirmed')).toContain('white-space: nowrap;');
    expect(contactsCss).toContain('@container (width < 480px)');
    expect(contactsCss).toContain('grid-column: 1 / -1;');
  });

  it('uses the same readable member surface in overview and manage pages', () => {
    for (const source of [orgOverviewCss, orgManageCss]) {
      expect(block(source, source === orgOverviewCss ? '.org-overview__body' : '.org-manage__body'))
        .toContain('max-width: var(--ui-measure-content);');
      const list = block(source, source === orgOverviewCss ? '.org-overview__list' : '.org-manage__list');
      expect(list).toContain('border-radius: var(--ui-radius-row);');
      expect(list).toContain('background: var(--ui-surface-muted);');
    }
  });
});

describe('Batch 4 join and group form surfaces', () => {
  it('keeps the join dialog narrow while retaining tokenized form spacing', () => {
    expect(block(orgEntryCss, '.org-dialog')).toContain('width: min(100%, 460px);');
    expect(block(orgEntryCss, '.org-dialog__form')).toContain('gap: var(--ui-space-4);');
  });

  it('gives the group form the readable content measure and stable vertical rhythm', () => {
    expect(chatNewCss).toContain('.chat-entry-page[data-page="group-new"] .chat-entry-page__content');
    expect(block(chatNewCss, '.group-new__form')).toContain('gap: var(--ui-space-5);');
    expect(block(chatNewCss, '.group-new__form')).toContain('min-width: 0;');
    expect(groupNewSource).toContain('<MemberSelection searchLabel="成员"');
    expect(groupNewSource).not.toContain('<legend className="group-new__section-title">成员</legend>');
    expect(memberSelectionSource).toContain("searchLabel = '搜索成员'");
  });
});

describe('Batch 4 engine and dependency surfaces', () => {
  it('keeps engine and dependency rows readable across states and widths', () => {
    const tools = block(deviceToolsCss, '.device-tools');
    const rows = block(deviceToolsCss, '.device-tools__row');
    const actions = block(deviceToolsCss, '.device-tools__actions');
    expect(deviceToolsCss).toContain('.ui-dialog.device-tools-dialog');
    expect(tools).toContain('max-width: var(--ui-measure-content);');
    expect(rows).toContain('grid-template-columns: minmax(0, 1fr) minmax(9rem, auto);');
    expect(rows).toContain('min-height: var(--ui-control-height-lg);');
    expect(actions).toContain('justify-content: flex-end;');
    expect(deviceToolsCss).toContain('@media (max-width: 640px)');
    expect(deviceToolsCss).toMatch(/\.device-tools__row\s*\{[^}]*grid-template-columns:\s*minmax\(0, 1fr\);/s);
  });
});
