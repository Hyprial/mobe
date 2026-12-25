/*
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §52, §8.9; the prototype's `data-m` phone layout):
 * - On a phone the layout is two screens. The sidebar (the recent-conversation list) is the home of a chat
 *   route without a conversation; every other page fills the screen with a 「返回」 to it.
 * - The home screen does not wait for a slice to supply the list: the sidebar is the home while its list area
 *   is still empty. A home that depended on the list left a phone with the sidebar hidden and nothing to
 *   return to, so ＋, the theme switch and the account menu were unreachable below 820px.
 * - jsdom applies no media query, so the layout itself is a text contract on the stylesheet: the sidebar is
 *   hidden only by a rule conditioned on the frame not being the home screen.
 * - The way back is not a phone matter. The sidebar reaches the chat page only through the recent list, so a
 *   desktop page needs it just the same while that list is empty. Its wording is the prototype's: 「返回对话」 on
 *   a desktop (inventory screens 15, 31, 33), 「返回」 on a phone (screen 47).
 * - Rules the cases read through `:has()` are text contracts for the same reason as the layout: jsdom computes
 *   no `:has()`.
 * - Text still matches while a rule sits inside an unclosed comment: the desktop frame once vanished that way
 *   with each text contract green. So the frame rules are asserted again on the stylesheet with its comments
 *   removed, and the comments must be balanced.
 * - The main area has no padding of its own, as in the prototype. A page framed by `ShellPage` brings its own;
 *   a page still mounted unchanged from the previous GUI relied on that shell's content box, so the shell pads
 *   only a page without a frame and gives none to the chat page, which never had any. On a phone the padding is
 *   16px and no more: the previous shell's extra 56px at the bottom cleared a fixed tab bar that this shell
 *   does not have, so that rule is not scoped to the chat page alone and no 56px bottom padding returns.
 * - A toast on a phone is lifted by the safe area only. The previous shell lifted toasts above its fixed 56px
 *   tab bar; without that bar the lift would leave a band of empty space under every toast, above the floating
 *   development tools.
 * - Every loop over matched rules is preceded by a positive control: the matcher must find the selectors under
 *   test, or the loop passes on nothing.
 * - The shell's way back is pressed inside `.app-back-bar` (GUI rework P4, 2026-12-09). The settings page is now
 *   framed by `ShellPage`, which draws its own back; the stylesheet hides the bar then, but jsdom computes no
 *   `:has()`, so both buttons are in the document.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useReducer } from 'react';
import { App } from '../../src/App';
import { connectContractMock } from '../../src/dev/contract-mock';
import { AppShell } from '../../src/app/AppShell';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../../src/app/capabilities';
import { ROUTE_REGISTRY } from '../../src/app/routes';
import { COMPACT_QUERY, useCompactLayout } from '../../src/app/shell/use-compact-layout';
import { appReducer, createEmptyState } from '../../src/state/appReducer';
import { pageRoute, type GuiRoute } from '../../src/state/routes';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../support/demo-baseline';

const shellCss = readFileSync(resolve(import.meta.dirname, '../../src/app/shell/shell.css'), 'utf8');
const phoneRules = (shellCss.match(/@media \(max-width: 820px\) \{[\s\S]*$/m) ?? [''])[0]!;
const selectorsOf = (rule: string): string[] => (rule.split('{')[0] ?? '').split(',').map((s) => s.trim());
const bodyOf = (rule: string): string => rule.split('{')[1] ?? '';
const PHONE_CAPABILITIES = { ...AUTHENTICATED_TEST_CAPABILITIES, agents: { list: async () => [] } };

function PhoneHarness({ page = 'chat', capabilities = PHONE_CAPABILITIES }: {
  readonly page?: 'chat' | 'contacts' | 'settings';
  readonly capabilities?: GuiCapabilities;
}) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(createEmptyState(), { type: 'navigate', ...pageRoute(page) }));
  return (
    <GuiCapabilitiesProvider value={capabilities}>
      <AppShell state={state} dispatch={dispatch} />
    </GuiCapabilitiesProvider>
  );
}

function RouteHarness({ path }: { readonly path: readonly GuiRoute[] }) {
  const [state, dispatch] = useReducer(appReducer, undefined, () => path.reduce((s, route) => appReducer(s, { type: 'navigate', ...route }), createEmptyState()));
  return (
    <GuiCapabilitiesProvider value={PHONE_CAPABILITIES}>
      <div data-route={JSON.stringify(state.route)} />
      <AppShell state={state} dispatch={dispatch} />
    </GuiCapabilitiesProvider>
  );
}

const routeOf = (container: HTMLElement) => JSON.parse(container.querySelector('[data-route]')?.getAttribute('data-route') ?? 'null') as GuiRoute | null;
const frame = (container: HTMLElement) => container.querySelector('.app-frame');
const backBar = (container: HTMLElement) => container.querySelector('.app-main > .app-back-bar');

function stubViewport(width: number) {
  vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
    matches: query === COMPACT_QUERY && width <= 820,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  })));
}

afterEach(() => vi.unstubAllGlobals());

describe('phone layout', () => {
  it('shows the fresh-bootstrap welcome in the visible phone home at 390×844', async () => {
    vi.stubGlobal('innerWidth', 390);
    vi.stubGlobal('innerHeight', 844);
    stubViewport(window.innerWidth);
    const { connection } = await connectContractMock({
      scenario: 'success', cases: { 'onboarding.status': 'fresh-bootstrap' },
    });
    const { container } = render(<App backend={{ status: 'connected', connection }} />);
    const sidebar = within(screen.getByRole('navigation', { name: '侧栏' }));
    fireEvent.click(await sidebar.findByRole('button', { name: '立即加入' }));
    expect(sidebar.getByRole('heading', { name: '登录 mobe 账号' })).toBeInTheDocument();
    expect(container.querySelectorAll('.first-use-page')).toHaveLength(1);
    expect(sidebar.queryByRole('navigation', { name: '最近对话' })).toBeNull();
    fireEvent.click(sidebar.getByRole('button', { name: '去登录' }));
    expect(await screen.findByRole('heading', { name: '用户设置' })).toBeInTheDocument();
  });

  it('uses one breakpoint for the hook and the stylesheet', () => {
    expect(COMPACT_QUERY).toBe('(max-width: 820px)');
    expect(shellCss).toContain('@media (max-width: 820px) {');
  });

  it('makes a chat route without a conversation the home screen on a phone', () => {
    stubViewport(390);
    const { container, unmount } = render(<PhoneHarness />);
    expect(container.querySelector('.app-frame')?.classList.contains('app-frame--home')).toBe(true);
    unmount();
  });

  it('is the home screen while the recent list renders nothing', () => {
    expect(ROUTE_REGISTRY.sidebar.recents).toBeDefined();
    stubViewport(390);
    const { container } = render(<PhoneHarness />);
    expect(screen.queryByRole('navigation', { name: '最近对话' })).toBeNull();
    expect(container.querySelector('.app-frame')?.classList.contains('app-frame--home')).toBe(true);
  });

  it('is not the home screen on another page, or on a conversation, or on a desktop', () => {
    stubViewport(390);
    const other = render(<PhoneHarness page="contacts" />);
    expect(other.container.querySelector('.app-frame')?.classList.contains('app-frame--home')).toBe(false);
    other.unmount();
    stubViewport(1440);
    const desktop = render(<PhoneHarness />);
    expect(desktop.container.querySelector('.app-frame')?.classList.contains('app-frame--home')).toBe(false);
  });

  it('keeps every sidebar entry reachable on the home screen of a phone', async () => {
    stubViewport(390);
    render(<PhoneHarness />);
    expect(screen.getByRole('navigation', { name: '侧栏' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /切换到(深色|浅色)/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '我的账号' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '我的账号' }));
    fireEvent.click(within(screen.getByRole('menu', { name: '账号' })).getByRole('menuitem', { name: /^通讯录/ }));
    expect(await screen.findByRole('heading', { level: 1, name: '通讯录' })).toBeInTheDocument();
  });

  it('puts the main Agent slot on the phone home and opens its conversation from there', async () => {
    stubViewport(390);
    const main = { actor: 'mobe', agentId: 'a.mainaaaaaaaaaaaaaaaaaaaaaa', uri: 'agent:owner:node:mobe', displayName: 'mobe', owner: 'owner',
      host: 'node', provider: null, model: null, harness: null, preferredHarness: null, capabilities: [],
      runState: { runtime: 'offline' as const }, cwd: null, homeMtimeMs: null, createdAtMs: null, hasLastSessionId: null,
      lastActiveAtMs: null, main: true };
    const { container } = render(<PhoneHarness capabilities={{ ...PHONE_CAPABILITIES, chatSession: { actor: 'user:owner', generation: 'one' }, agents: { list: async () => [main] } }} />);
    const sidebar = within(screen.getByRole('navigation', { name: '侧栏' }));
    fireEvent.click(await sidebar.findByRole('button', { name: '和 mobe 对话' }));
    await waitFor(() => expect(frame(container)?.classList.contains('app-frame--home')).toBe(false));
    expect(frame(container)?.getAttribute('data-shell-page')).toBe('chat');
  });

  it('offers no sidebar collapse on a phone, where the sidebar is the home screen', () => {
    stubViewport(390);
    render(<PhoneHarness />);
    expect(screen.queryByRole('button', { name: /侧栏/ })).toBeNull();
  });

  it('offers the sidebar collapse on a desktop', () => {
    stubViewport(1440);
    render(<PhoneHarness />);
    expect(screen.getByRole('button', { name: '收起侧栏' })).toBeInTheDocument();
  });

  it('gives every page that is not the home screen a way back', () => {
    stubViewport(390);
    const { container, unmount } = render(<PhoneHarness page="settings" />);
    const bar = container.querySelector('.app-main > .app-back-bar');
    expect(bar).not.toBeNull();
    expect(bar?.querySelector('button[aria-label="返回"]')).not.toBeNull();
    unmount();
  });

  it('draws no way back on the home screen of a phone', () => {
    stubViewport(390);
    const home = render(<PhoneHarness />);
    expect(home.container.querySelector('.app-back-bar')).toBeNull();
  });

  it('gives a page of a desktop a way back as well, named as in the prototype', () => {
    stubViewport(1440);
    const { container, unmount } = render(<PhoneHarness page="contacts" />);
    const bar = container.querySelector('.app-main > .app-back-bar');
    expect(bar).not.toBeNull();
    expect(bar?.querySelector('button[aria-label="返回对话"]')).not.toBeNull();
    expect(bar?.querySelector('button[aria-label="返回"]')).toBeNull();
    unmount();
  });

  it('draws no way back on the chat page of a desktop, which is where the way back leads', () => {
    stubViewport(1440);
    const home = render(<PhoneHarness />);
    expect(home.container.querySelector('.app-back-bar')).toBeNull();
  });

  it('brings a desktop page back to the chat page', () => {
    stubViewport(1440);
    const { container } = render(<PhoneHarness page="settings" />);
    expect(container.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('settings');
    fireEvent.click(within(backBar(container) as HTMLElement).getByRole('button', { name: '返回对话' }));
    expect(container.querySelector('.app-frame')?.getAttribute('data-shell-page')).toBe('chat');
  });

  it('yields to a page that draws its own back control', () => {
    expect(shellCss).toMatch(/\.app-main:has\(\.ui-shell-back\) > \.app-back-bar\s*\{\s*display:\s*none;/);
  });

  it('keeps the frame rules outside comments', () => {
    const code = shellCss.replace(/\/\*[\s\S]*?\*\//g, '');
    for (const selector of ['.app-frame', '.app-main', '.app-sidebar', '.app-back-bar']) {
      expect(code, `${selector} must be code, not comment text`).toMatch(new RegExp(`^${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{`, 'm'));
    }
    expect(code).toMatch(/^\.app-frame\s*\{[^}]*display:\s*grid;/m);
    expect(shellCss.startsWith('/*') && (shellCss.match(/\*\//g) ?? []).length === (shellCss.match(/\/\*/g) ?? []).length, 'comments must be balanced').toBe(true);
  });

  it('gives a page that has no page frame the padding the previous shell provided', () => {
    const padded = shellCss.match(/\.app-main:not\(:has\(\.ui-shell-page\)\)\s*\{[^}]*\}/g) ?? [];
    expect(padded.length).toBeGreaterThan(0);
    expect(padded[0]).toMatch(/padding:\s*var\(--ui-space-8\)\s+var\(--ui-space-10\);/);
    const chat = shellCss.match(/\.app-frame\[data-shell-page="chat"\] \.app-main:not\(:has\(\.ui-shell-page\)\)\s*\{[^}]*\}/);
    expect(chat).not.toBeNull();
    expect(chat?.[0]).toMatch(/padding:\s*0;/);
    const phone = shellCss.slice(shellCss.search(/@media\s*\(max-width:\s*820px\)/)).replace(/\/\*[\s\S]*?\*\//g, '');
    const phonePadded = phone.match(/\.app-main:not\(:has\(\.ui-shell-page\)\)\s*\{[^}]*\}/g) ?? [];
    expect(phonePadded.length).toBeGreaterThan(0);
    expect(phonePadded.some((rule) => /^\.app-main:not\(:has\(\.ui-shell-page\)\)\s*\{\s*padding:\s*var\(--ui-space-4\)\s+var\(--ui-space-4\)\s/.test(rule))).toBe(true);
    expect(phonePadded.every((rule) => !rule.includes('data-shell-page'))).toBe(true);
    expect(phone).not.toMatch(/\.app-main[^{}]*\{[^}]*padding-bottom:\s*calc\(56px/);
    expect(shellCss).not.toMatch(/\.app-main:not\(:has\(\.ui-shell-page\)\)\s*\{[^}]*\}\s*\{\}/);
  });

  it('keeps a floating toast on a phone at the base offset and limits docked ones to a quarter of the screen', () => {
    const sheet = readFileSync(resolve(__dirname, '../../src/components/notification.css'), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
    const phone = sheet.slice(sheet.search(/@media\s*\(max-width:\s*820px\)/));
    const host = phone.match(/\.toast-float\s*\{[^}]*\}/)?.[0];
    expect(host).toBeDefined();
    expect(host).not.toMatch(/bottom\s*:/);
    expect(host).toMatch(/width:\s*auto;/);
    expect(phone.match(/\.toast-dock\s*\{[^}]*\}/)?.[0]).toMatch(/max-height:\s*25dvh;/);
  });

  it('hides the sidebar only where the page is not the home screen', () => {
    const rules = phoneRules.match(/([^{}]+)\{([^{}]*)\}/g) ?? [];
    const hiding = rules.filter((rule) => /display:\s*none/.test(bodyOf(rule))).flatMap(selectorsOf);
    const hidesSidebar = hiding.filter((s) => /\.app-sidebar\b/.test(s));
    const hidesMain = hiding.filter((s) => /\.app-main\b/.test(s));
    expect(hidesSidebar.length).toBeGreaterThan(0);
    expect(hidesMain.length).toBeGreaterThan(0);
    for (const selector of hidesSidebar) {
      expect(selector).toMatch(/^\.app-frame:not\(\.app-frame--home\) /);
    }
    for (const selector of hidesMain) {
      expect(selector).toMatch(/^\.app-frame--home /);
    }
  });

  it('lets the home screen sidebar fill the width', () => {
    expect(phoneRules).toMatch(/\.app-frame--home \.app-sidebar\s*\{[^}]*width:\s*100%;/);
  });

  it('reports the compact layout to pages', () => {
    stubViewport(390);
    let phone: boolean | undefined;
    function Probe() {
      phone = useCompactLayout();
      return null;
    }
    render(<Probe />);
    expect(phone).toBe(true);
  });
});

describe('the way back and the chat landing', () => {
  it('returns a page to the conversation it was reached from', () => {
    stubViewport(1440);
    const { container } = render(<RouteHarness path={[{ page: 'chat', conversationId: 'c.x' }, { page: 'settings' }]} />);
    expect(frame(container)?.getAttribute('data-shell-page')).toBe('settings');
    fireEvent.click(within(backBar(container) as HTMLElement).getByRole('button', { name: '返回对话' }));
    expect(routeOf(container)).toEqual({ page: 'chat', conversationId: 'c.x' });
  });

  it('returns a page to the chat page when no conversation was recorded', () => {
    stubViewport(1440);
    const { container } = render(<RouteHarness path={[{ page: 'settings' }]} />);
    fireEvent.click(within(backBar(container) as HTMLElement).getByRole('button', { name: '返回对话' }));
    expect(routeOf(container)).toEqual({ page: 'chat' });
  });

  it('keeps the way back to the last conversation on a phone', () => {
    stubViewport(390);
    const { container } = render(<RouteHarness path={[{ page: 'chat', conversationId: 'c.x' }, { page: 'settings' }]} />);
    fireEvent.click(within(backBar(container) as HTMLElement).getByRole('button', { name: '返回' }));
    expect(routeOf(container)).toEqual({ page: 'chat', conversationId: 'c.x' });
  });

  it('draws no bar on a desktop for a chat route that names a conversation or a target', () => {
    stubViewport(1440);
    const conversation = render(<RouteHarness path={[{ page: 'chat', conversationId: 'c.x' }]} />);
    expect(backBar(conversation.container)).toBeNull();
    expect(conversation.container.querySelector('.app-frame')).not.toHaveClass('app-frame--home');
    conversation.unmount();
    const target = render(<RouteHarness path={[{ page: 'chat', targetUri: 'agent:a:b:c' }]} />);
    expect(backBar(target.container)).toBeNull();
    expect(target.container.querySelector('.app-main')).not.toBeNull();
  });

  it('treats the empty state of a new conversation as a screen of its own on a phone', () => {
    stubViewport(390);
    const { container } = render(<RouteHarness path={[{ page: 'chat', targetUri: 'agent:a:b:c' }]} />);
    expect(frame(container)?.getAttribute('data-shell-page')).toBe('chat');
    expect(frame(container)).not.toHaveClass('app-frame--home');
    expect(backBar(container)?.querySelector('button[aria-label="返回"]')).not.toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(routeOf(container)).toEqual({ page: 'chat' });
    expect(frame(container)).toHaveClass('app-frame--home');
    expect(backBar(container)).toBeNull();
  });

  it('treats a chat route that names a conversation as a screen of its own on a phone, returning to the list', () => {
    stubViewport(390);
    const { container } = render(<RouteHarness path={[{ page: 'chat', conversationId: 'c.x' }]} />);
    expect(frame(container)).not.toHaveClass('app-frame--home');
    fireEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(routeOf(container)).toEqual({ page: 'chat' });
    expect(frame(container)).toHaveClass('app-frame--home');
  });

  it('keeps the bare chat route as the home screen of a phone', () => {
    stubViewport(390);
    const { container } = render(<RouteHarness path={[{ page: 'chat' }]} />);
    expect(frame(container)).toHaveClass('app-frame--home');
    expect(backBar(container)).toBeNull();
  });
});
