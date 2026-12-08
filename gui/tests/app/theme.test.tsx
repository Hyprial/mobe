import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { THEME_STORAGE_KEY, ThemeProvider, useTheme } from '../../src/app/theme';

type Listener = (event: { matches: boolean }) => void;

function fakeSystem(dark: boolean) {
  const listeners = new Set<Listener>();
  const query = {
    matches: dark,
    media: '(prefers-color-scheme: dark)',
    addEventListener: (_: string, listener: Listener) => listeners.add(listener),
    removeEventListener: (_: string, listener: Listener) => listeners.delete(listener),
  };
  vi.stubGlobal('matchMedia', vi.fn(() => query));
  return {
    flip(next: boolean) {
      query.matches = next;
      for (const listener of listeners) listener({ matches: next });
    },
    listenerCount: () => listeners.size,
  };
}

function Probe() {
  const { preference, resolved, setPreference, toggle } = useTheme();
  return (
    <div>
      <output aria-label="preference">{preference}</output>
      <output aria-label="resolved">{resolved}</output>
      <button type="button" onClick={() => setPreference('system')}>system</button>
      <button type="button" onClick={() => setPreference('dark')}>dark</button>
      <button type="button" onClick={toggle}>toggle</button>
    </div>
  );
}

function renderTheme() {
  return render(<ThemeProvider><Probe /></ThemeProvider>);
}

beforeEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
  document.documentElement.classList.remove('dark');
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('theme', () => {
  it('follows the system by default and marks the document', () => {
    fakeSystem(true);
    renderTheme();
    expect(screen.getByLabelText('preference')).toHaveTextContent('system');
    expect(screen.getByLabelText('resolved')).toHaveTextContent('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement).toHaveClass('dark');
    expect(document.documentElement.style.colorScheme).toBe('dark');
  });

  it('tracks a system change while following the system', () => {
    const system = fakeSystem(false);
    renderTheme();
    expect(document.documentElement.dataset.theme).toBe('light');
    act(() => system.flip(true));
    expect(screen.getByLabelText('resolved')).toHaveTextContent('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
  });

  it('stores an explicit choice and stops following the system', async () => {
    const system = fakeSystem(false);
    renderTheme();
    await userEvent.click(screen.getByRole('button', { name: 'dark' }));
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('dark');
    expect(system.listenerCount()).toBe(0);
    act(() => system.flip(false));
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement).toHaveClass('dark');
  });

  it('restores a stored choice and ignores an unknown value', () => {
    fakeSystem(false);
    window.localStorage.setItem(THEME_STORAGE_KEY, 'dark');
    const { unmount } = renderTheme();
    expect(screen.getByLabelText('preference')).toHaveTextContent('dark');
    unmount();
    window.localStorage.setItem(THEME_STORAGE_KEY, 'sepia');
    renderTheme();
    expect(screen.getByLabelText('preference')).toHaveTextContent('system');
  });

  it('toggles to the opposite of what is shown, as an explicit choice', async () => {
    fakeSystem(true);
    renderTheme();
    await userEvent.click(screen.getByRole('button', { name: 'toggle' }));
    expect(screen.getByLabelText('preference')).toHaveTextContent('light');
    expect(document.documentElement).not.toHaveClass('dark');
    await userEvent.click(screen.getByRole('button', { name: 'system' }));
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('system');
    expect(screen.getByLabelText('resolved')).toHaveTextContent('dark');
  });

  it('works without matchMedia or storage', () => {
    vi.stubGlobal('matchMedia', undefined);
    renderTheme();
    expect(screen.getByLabelText('resolved')).toHaveTextContent('light');
  });
});

describe('appearance section', () => {
  it('shares one preference with the toolbar toggle', async () => {
    const { render, screen } = await import('@testing-library/react');
    const userEvent = (await import('@testing-library/user-event')).default;
    const { ThemeProvider, useTheme } = await import('../../src/app/theme');
    const { AppearanceSection } = await import('../../src/app/shell/AppearanceSection');
    function Toggle() {
      const theme = useTheme();
      return <button type="button" onClick={theme.toggle}>{`toggle:${theme.preference}`}</button>;
    }
    window.localStorage.removeItem('mobe.theme');
    const user = userEvent.setup();
    render(<ThemeProvider><Toggle /><AppearanceSection /></ThemeProvider>);
    await user.click(screen.getByRole('radio', { name: '深色' }));
    expect(screen.getByRole('button', { name: 'toggle:dark' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'toggle:dark' }));
    expect(screen.getByRole('radio', { name: '浅色' })).toBeChecked();
    expect(window.localStorage.getItem('mobe.theme')).toBe('light');
  });
});
