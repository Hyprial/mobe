/*
 * Decision record (GUI rework F, 2026-12-09): the floating development tools step aside while the product shows
 * a sheet fixed to the bottom edge on a phone. The previous shell had a fixed bottom tab bar and the layer was
 * lifted above it; this shell has no such bar and its phone popovers are sheets across the bottom edge, so the
 * layer yields while one is open and is lifted by nothing.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  DevPreviewApp,
  getDevPreviewStore,
  resetDevPreviewStore,
  type DevScenarioState,
} from '../src/dev';

const css = readFileSync(
  resolve(process.cwd(), 'src/dev/dev-module-index.css'),
  'utf8',
);

function rule(source: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const match = source.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`, 's'));
  expect(match, `missing CSS rule for ${selector}`).not.toBeNull();
  return match?.[1] ?? '';
}

async function openTools(
  user: ReturnType<typeof userEvent.setup>,
): Promise<HTMLElement> {
  await user.click(screen.getByRole('button', { name: '开发工具' }));
  return screen.getByRole('dialog', { name: '开发工具面板' });
}

function mountWithRoot(): HTMLElement {
  const root = document.createElement('div');
  root.id = 'root';
  document.body.appendChild(root);
  return root;
}

beforeEach(() => {
  window.history.replaceState(null, '', '/');
  window.location.hash = '';
  resetDevPreviewStore();
});

afterEach(() => {
  window.location.hash = '';
  document.getElementById('root')?.remove();
  document.querySelectorAll('.dev-tools-host').forEach((node) => node.remove());
});

describe('floating dev tools layer', () => {
  it('encodes the archived draft into its own link without replacing the active journey', async () => {
    const user = userEvent.setup({ delay: null });
    const store = getDevPreviewStore();
    store.setScenario({ j2: 'm05', j10: 'add-failure' });
    const scenario = store.getScenario();
    const session = store.getSession();
    const originalUrl = window.location.href;
    render(<DevPreviewApp />);
    const panel = await openTools(user);

    expect(within(panel).getByRole('note', { name: '开发预览数据来源' })).toBeInTheDocument();
    expect(within(panel).queryByRole('tab')).not.toBeInTheDocument();
    expect(within(panel).getByLabelText('J2 场景')).toHaveValue('m05');
    await user.selectOptions(within(panel).getByLabelText('J2 场景'), 'm04');
    await user.selectOptions(within(panel).getByLabelText('J3 场景'), 'm23');
    const link = within(panel).getByRole('link', { name: '打开归档场景 ↗' });
    const url = new URL(link.getAttribute('href')!, window.location.href);

    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(url.searchParams.get('mobeScenario')).toBe('j2=m04;j3=m23');
    expect(url.searchParams.get('mobeFirstRun')).toBeNull();
    expect(store.getScenario()).toBe(scenario);
    expect(store.getSession()).toBe(session);
    expect(window.location.href).toBe(originalUrl);
  });

  it('starts the archived draft from the active scenario without marking it active', async () => {
    const user = userEvent.setup({ delay: null });
    getDevPreviewStore().setScenario({ j2: 'm04', j3: 'm23' });
    render(<DevPreviewApp />);
    const panel = await openTools(user);
    expect(within(panel).getByLabelText('J2 场景')).toHaveValue('m04');
    expect(within(panel).getByLabelText('J3 场景')).toHaveValue('m23');
    const href = new URL(within(panel).getByRole('link', { name: '打开归档场景 ↗' }).getAttribute('href')!, window.location.href);
    expect([...href.searchParams.keys()]).toEqual(['mobeScenario']);
    expect(href.searchParams.get('mobeScenario')).toBe('j2=m04;j3=m23');
    expect(panel.querySelector('[data-dev-scenario-active="true"]')).toBeNull();
  });

  it('renders only the collapsed floating ball outside #root by default', () => {
    const root = mountWithRoot();
    render(<DevPreviewApp />);

    const ball = screen.getByRole('button', { name: '开发工具' });
    expect(ball).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('dialog', { name: '开发工具面板' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('J2 场景')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('J3 场景')).not.toBeInTheDocument();
    expect(screen.queryByRole('list', { name: '开发模块索引' })).not.toBeInTheDocument();
    expect(root.contains(ball)).toBe(false);
    expect(ball.closest('.dev-tools-layer')).not.toBeNull();
    expect(screen.queryByText(/Fixture/)).not.toBeInTheDocument();
  });

  it('expands a non-modal panel with the source notice and the archived selectors only', async () => {
    const root = mountWithRoot();
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);

    const ball = screen.getByRole('button', { name: '开发工具' });
    expect(ball).toHaveAttribute('aria-haspopup', 'dialog');
    await user.click(ball);

    const panel = screen.getByRole('dialog', { name: '开发工具面板' });
    expect(ball).toHaveAttribute('aria-expanded', 'true');
    expect(panel).toHaveAttribute('aria-modal', 'false');
    expect(root).not.toHaveAttribute('aria-hidden');
    expect(within(panel).getByRole('note', { name: '开发预览数据来源' })).toBeInTheDocument();
    expect(within(panel).getByLabelText('J2 场景')).toBeInTheDocument();
    expect(within(panel).getByLabelText('J3 场景')).toBeInTheDocument();
    expect(within(panel).getByRole('link', { name: '打开归档场景 ↗' })).toBeInTheDocument();
    expect(panel.querySelector('[data-dev-scenario-control]')).toBeNull();
    expect(panel.querySelector('[data-dev-scenario-active]')).toBeNull();
    expect(within(panel).queryByRole('tab')).not.toBeInTheDocument();
    expect(within(panel).queryByRole('list', { name: '开发模块索引' })).not.toBeInTheDocument();
  });

  it('moves focus into the panel when opened from the ball', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const ball = screen.getByRole('button', { name: '开发工具' });
    await user.click(ball);
    const panel = screen.getByRole('dialog', { name: '开发工具面板' });
    expect(panel).toHaveFocus();
  });

  it('closes on Escape and restores focus to the floating ball', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const ball = screen.getByRole('button', { name: '开发工具' });
    await user.click(ball);
    expect(screen.getByRole('dialog', { name: '开发工具面板' })).toHaveFocus();

    await user.keyboard('{Escape}');

    expect(screen.queryByRole('dialog', { name: '开发工具面板' })).not.toBeInTheDocument();
    expect(ball).toHaveAttribute('aria-expanded', 'false');
    expect(ball).toHaveFocus();
  });

  it('closes on outside pointer down without stealing focus', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const ball = screen.getByRole('button', { name: '开发工具' });
    await user.click(ball);
    expect(screen.getByRole('dialog', { name: '开发工具面板' })).toBeInTheDocument();

    await user.click(document.body);

    expect(screen.queryByRole('dialog', { name: '开发工具面板' })).not.toBeInTheDocument();
    expect(ball).not.toHaveFocus();
  });

  it('keeps the ball keyboard operable and toggles with Enter', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const ball = screen.getByRole('button', { name: '开发工具' });
    ball.focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('dialog', { name: '开发工具面板' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: '开发工具面板' })).not.toBeInTheDocument();
    expect(ball).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('dialog', { name: '开发工具面板' })).toBeInTheDocument();
  });

  it('ignores pointer down inside the panel or on the ball when open', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const ball = screen.getByRole('button', { name: '开发工具' });
    await user.click(ball);
    const panel = screen.getByRole('dialog', { name: '开发工具面板' });

    await user.click(within(panel).getByRole('note', { name: '开发预览数据来源' }));

    expect(screen.getByRole('dialog', { name: '开发工具面板' })).toBeInTheDocument();
  });
});

describe('dev scenario store', () => {
  it('starts with the default scenario set and notifies subscribers on change', () => {
    const store = getDevPreviewStore();
    expect(store.getScenario()).toEqual({
      j2: 'baseline',
      j3: 'baseline',
      j4: 'ready',
      j10: 'ready',
    });

    const seen: DevScenarioState[] = [];
    store.subscribeScenario(() => seen.push(store.getScenario()));
    store.setScenario({ j2: 'm04' });
    store.setScenario({ j3: 'm23' });

    expect(seen).toHaveLength(2);
    expect(seen[0]?.j2).toBe('m04');
    expect(seen[1]?.j3).toBe('m23');
    expect(store.getScenario()).toMatchObject({ j2: 'm04', j3: 'm23' });
  });

  it('ignores legacy hash selectors and starts from the plain defaults', () => {
    window.location.hash = 'j1=provider-empty&j3=contract-success&j10=add-failure&j4=unavailable';
    resetDevPreviewStore();

    expect(getDevPreviewStore().getScenario()).toEqual({
      j2: 'baseline',
      j3: 'baseline',
      j4: 'ready',
      j10: 'ready',
    });
  });
});

describe('parity hooks and URL mirror', () => {
  it('exposes the WP6 hooks on the layer, toggle and panel', async () => {
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);

    const layer = document.querySelector('[data-dev-tools]');
    expect(layer).not.toBeNull();
    const ball = screen.getByRole('button', { name: '开发工具' });
    expect(ball).toHaveAttribute('data-dev-tools-toggle');
    expect(ball.closest('[data-dev-tools]')).toBe(layer);
    expect(layer?.contains(document.getElementById('root') ?? document.body)).toBe(false);

    await user.click(ball);
    const panel = screen.getByRole('dialog', { name: '开发工具面板' });
    expect(panel).toHaveAttribute('data-dev-tools-panel');
    expect(panel.closest('[data-dev-tools]')).toBe(layer);
  });

  it('leaves the current URL untouched while the archived draft changes', async () => {
    window.history.replaceState(null, '', '/?keep=1&mobeFixture=stale');
    const user = userEvent.setup({ delay: null });
    render(<DevPreviewApp />);
    const panel = await openTools(user);

    expect(window.location.search).toBe('?keep=1&mobeFixture=stale');
    await user.selectOptions(within(panel).getByLabelText('J2 场景'), 'm04');
    expect(window.location.search).toBe('?keep=1&mobeFixture=stale');
    const link = within(panel).getByRole('link', { name: '打开归档场景 ↗' });
    const params = new URL(link.getAttribute('href')!, window.location.href).searchParams;
    expect(params.get('mobeScenario')).toBe('j2=m04');
    expect(params.get('keep')).toBeNull();
    expect(params.get('mobeFixture')).toBeNull();
    window.history.replaceState(null, '', '/');
  });

});

describe('floating tools css contract', () => {
  it('anchors the layer bottom-right with safe-area insets outside the product flow', () => {
    expect(rule(css, '.dev-tools-layer')).toMatch(/position\s*:\s*fixed/);
    expect(css).toMatch(/env\(safe-area-inset-bottom/);
    expect(css).toMatch(/env\(safe-area-inset-right/);
    expect(css).not.toMatch(/\.dev-preview-frame/);
    expect(css).not.toMatch(/\.dev-preview-toolbar/);
    expect(css).not.toMatch(/\.dev-preview-footer/);
  });

  it('keeps the panel within viewport bounds with internal scrolling', () => {
    const panel = rule(css, '.dev-tools-panel');
    expect(panel).toMatch(/overflow-y\s*:\s*auto/);
    expect(panel).toMatch(/max-height/);
    expect(panel).toMatch(/width\s*:\s*min\(/);
  });

  it('adapts to 375 and 760 widths while 1440 stays on the base rules', () => {
    expect(css).toMatch(/@media\s*\(max-width:\s*760px\)/);
    expect(css).toMatch(/@media\s*\(max-width:\s*375px\)/);
    const narrow = css.slice(css.search(/@media\s*\(max-width:\s*375px\)/));
    expect(narrow).toMatch(/\.dev-tools-panel\s*\{/);
  });

  it('steps aside while the product shows a sheet fixed to the bottom edge on a phone', () => {
    const phone = css.slice(css.search(/@media\s*\(max-width:\s*820px\)/));
    expect(phone).toMatch(/body:has\(\.app-anchored__layer:not\(\[inert\]\)\)\s+\.dev-tools-layer\s*\{\s*display:\s*none;/s);
    expect(css).not.toMatch(/bottom\s*:\s*calc\(56px/);
    const small = css.slice(css.search(/@media\s*\(max-width:\s*640px\)/));
    expect(small).toMatch(/\.dev-tools-panel\s*\{[^}]*max-height/s);
  });

  it('never hides or moves the product bottom navigation to make room', () => {
    const narrow = css.slice(css.search(/@media\s*\(max-width:\s*640px\)/));
    expect(narrow).not.toMatch(/\.(?:nav|nav-item|rail|shell|content)\b[^{]*\{/);
    expect(narrow).not.toMatch(/display\s*:\s*none/);
  });
});
