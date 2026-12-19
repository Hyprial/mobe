import { act, render } from '@testing-library/react';
import { renderToString } from 'react-dom/server';
import { MotionItem, MotionProvider, Presence } from '../../src/components/motion';

const tokens = {
  '--ui-motion-fast': '120ms', '--ui-motion-base': '180ms', '--ui-motion-slow': '260ms',
  '--ui-ease-standard': 'cubic-bezier(0.2, 0.8, 0.2, 1)', '--ui-ease-enter': 'cubic-bezier(0.16, 1, 0.3, 1)',
};
const media = new EventTarget();
let enabled = true;
const play = vi.fn();
vi.mock('motion/react-mini', async () => {
  const { useRef } = await import('react');
  return { useAnimate: () => [useRef(null), play] };
});

beforeEach(() => {
  enabled = true;
  Object.defineProperty(Element.prototype, 'animate', { configurable: true, value: vi.fn() });
  vi.stubGlobal('matchMedia', (query: string) => ({
    get matches() { return enabled && query.includes('no-preference'); },
    addEventListener: media.addEventListener.bind(media),
    removeEventListener: media.removeEventListener.bind(media),
  }));
  for (const [key, value] of Object.entries(tokens)) document.documentElement.style.setProperty(key, value);
  play.mockReset().mockImplementation(() => {
    let finish!: () => void;
    const finished = new Promise<void>(resolve => { finish = resolve; });
    return { finished, finish, cancel: vi.fn() };
  });
});

afterEach(() => {
  Reflect.deleteProperty(Element.prototype, 'animate');
  vi.unstubAllGlobals();
  for (const key of Object.keys(tokens)) document.documentElement.style.removeProperty(key);
});

function panel(open: boolean) {
  return <MotionProvider><Presence present={open} preset="popover" id="menu"><button>Open</button></Presence></MotionProvider>;
}

it('renders the final state on the server and does not animate initial content', () => {
  expect(renderToString(panel(true))).toContain('Open');
  render(panel(true));
  expect(play).not.toHaveBeenCalled();
});

it('reads token timings on entry, removes interactivity on exit, and ignores stale completion on reopen', async () => {
  const view = render(panel(false));
  view.rerender(panel(true));
  expect(play).toHaveBeenLastCalledWith(expect.any(HTMLElement), expect.objectContaining({ opacity: [0, 1] }), { duration: 0.18, ease: [0.16, 1, 0.3, 1] });
  view.rerender(panel(false));
  expect(view.getByText('Open').closest('[inert]')).toHaveAttribute('aria-hidden', 'true');
  expect(play.mock.lastCall?.[2].duration).toBe(0.12);
  const exit = play.mock.results.at(-1)!.value;
  view.rerender(panel(true));
  await act(async () => exit.finish());
  expect(exit.cancel).toHaveBeenCalled();
  expect(view.getByRole('button').closest('[inert]')).toBeNull();
  view.rerender(panel(false));
  await act(async () => play.mock.results.at(-1)!.value.finish());
  expect(view.queryByText('Open')).toBeNull();
});

it('cancels in-flight motion on preference changes and does not replay a mounted item', () => {
  const view = render(panel(false));
  view.rerender(panel(true));
  const node = view.getByRole('button');
  enabled = false;
  act(() => media.dispatchEvent(new Event('change')));
  expect(play.mock.results[0].value.cancel).toHaveBeenCalled();
  expect(view.getByRole('button')).toBe(node);
  enabled = true;
  act(() => media.dispatchEvent(new Event('change')));
  expect(play).toHaveBeenCalledTimes(1);
  view.rerender(panel(false));
  enabled = false;
  act(() => media.dispatchEvent(new Event('change')));
  expect(view.queryByText('Open')).toBeNull();
});

it.each([
  ['feedback', 0.12, 0], ['rowEnter', 0.12, 0], ['messageArrival', 0.12, 0],
  ['dialog', 0.18, 0], ['sheet', 0.26, 8], ['popover', 0.18, 4],
] as const)('reads minified CSS seconds for %s and only plays on insertion', (preset, seconds, offset) => {
  document.documentElement.style.setProperty('--ui-motion-fast', '.12s');
  document.documentElement.style.setProperty('--ui-motion-base', '0.18s');
  document.documentElement.style.setProperty('--ui-motion-slow', '.26s');
  const view = render(<MotionProvider>{null}</MotionProvider>);
  const item = <MotionProvider><MotionItem preset={preset} animate>new</MotionItem></MotionProvider>;
  view.rerender(item);
  view.rerender(<MotionProvider><MotionItem preset={preset} animate>edited</MotionItem></MotionProvider>);
  expect(play).toHaveBeenCalledTimes(1);
  expect(play.mock.lastCall?.[2].duration).toBe(seconds);
  expect(play.mock.lastCall?.[1].transform).toEqual(offset ? [`translateY(${offset}px)`, 'none'] : undefined);
});

it('discards a stalled exit and stays usable without browser animations', () => {
  vi.useFakeTimers();
  try {
    const view = render(panel(true));
    view.rerender(panel(false));
    expect(view.getByText('Open').closest('[inert]')).toHaveStyle({ pointerEvents: 'none' });
    act(() => vi.runAllTimers());
    expect(view.queryByText('Open')).toBeNull();
    view.unmount();
    Reflect.deleteProperty(Element.prototype, 'animate');
    const unsupported = render(panel(false));
    unsupported.rerender(panel(true));
    expect(unsupported.getByRole('button')).toBeVisible();
    unsupported.rerender(panel(false));
    expect(unsupported.queryByText('Open')).toBeNull();
    expect(play).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});

it('keeps unknown preferences, invalid tokens and non-live arrivals static', () => {
  enabled = false;
  const view = render(panel(false));
  view.rerender(panel(true));
  view.rerender(panel(false));
  expect(view.queryByText('Open')).toBeNull();
  enabled = true;
  act(() => media.dispatchEvent(new Event('change')));
  document.documentElement.style.setProperty('--ui-motion-base', 'oops');
  view.rerender(panel(true));
  view.rerender(<MotionProvider><MotionItem preset="messageArrival" animate={false}>history</MotionItem></MotionProvider>);
  expect(view.getByText('history')).toBeVisible();
  expect(play).not.toHaveBeenCalled();
});
