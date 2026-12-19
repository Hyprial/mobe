import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { Anchored } from '../../src/app/shell/Anchored';
import { MotionProvider } from '../../src/components/motion';
import { Button, Dialog, Field, Menu } from '../../src/components/primitives';

const tokens = {
  '--ui-motion-fast': '120ms', '--ui-motion-base': '180ms', '--ui-motion-slow': '260ms',
  '--ui-ease-standard': 'cubic-bezier(0.2, 0.8, 0.2, 1)', '--ui-ease-enter': 'cubic-bezier(0.16, 1, 0.3, 1)',
};
const play = vi.fn();
let reduced = false;
let compact = false;
vi.mock('motion/react-mini', async () => {
  const { useRef } = await import('react');
  return { useAnimate: () => [useRef(null), play] };
});

beforeEach(() => {
  reduced = false;
  compact = false;
  Object.defineProperty(Element.prototype, 'animate', { configurable: true, value: vi.fn() });
  vi.stubGlobal('matchMedia', (query: string) => ({
    get matches() {
      if (query.includes('prefers-reduced-motion')) return !reduced && query.includes('no-preference');
      if (query.includes('max-width')) return compact;
      return false;
    },
    addEventListener: () => {},
    removeEventListener: () => {},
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

describe('Button activation', () => {
  it('fires once per Enter or Space and never while loading or disabled', async () => {
    const user = userEvent.setup();
    const onClick = vi.fn();
    const { rerender } = render(<Button onClick={onClick}>保存</Button>);
    const button = screen.getByRole('button', { name: '保存' });
    button.focus();
    await user.keyboard('{Enter}');
    await user.keyboard(' ');
    expect(onClick).toHaveBeenCalledTimes(2);
    rerender(<Button loading onClick={onClick}>保存</Button>);
    await user.keyboard('{Enter} ');
    await user.click(button);
    rerender(<Button disabled onClick={onClick}>保存</Button>);
    await user.click(button);
    expect(onClick).toHaveBeenCalledTimes(2);
    expect(button).toBeDisabled();
  });

  it('submits a form once from the keyboard and not at all while loading', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn((event: SubmitEvent | React.FormEvent) => event.preventDefault());
    const { rerender } = render(
      <form onSubmit={onSubmit}><input aria-label="名称" /><Button type="submit">提交</Button></form>,
    );
    await user.type(screen.getByRole('textbox'), '团队{Enter}');
    expect(onSubmit).toHaveBeenCalledTimes(1);
    rerender(<form onSubmit={onSubmit}><input aria-label="名称" /><Button type="submit" loading>提交</Button></form>);
    await user.type(screen.getByRole('textbox'), '{Enter}');
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });
});

describe('Field with long Chinese text', () => {
  it('keeps the label, hint and error associated with the control', () => {
    const long = '组织名称只能包含中文、英文字母、数字和连字符，且长度不能超过六十四个字符，请重新输入一个更短的名称后再提交';
    render(
      <Field label={'显示在成员目录与邀请链接中的' + long} htmlFor="org-name" hint={long} error={long} required>
        <input id="org-name" aria-describedby="external-note" />
      </Field>,
    );
    const input = screen.getByRole('textbox', { name: /显示在成员目录/ });
    expect(input).toHaveAttribute('aria-describedby', 'external-note org-name-hint org-name-error');
    expect(input).toHaveAttribute('aria-errormessage', 'org-name-error');
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(input).toBeRequired();
    expect(screen.getByRole('alert')).toHaveTextContent(long);
  });
});

function DialogFromPopover() {
  const [popover, setPopover] = useState(false);
  const [dialog, setDialog] = useState(false);
  return (
    <>
      <Anchored open={popover} onClose={() => setPopover(false)} trigger={
        <button type="button" aria-expanded={popover} onClick={() => setPopover(!popover)}>当前组织</button>
      }>
        <button type="button" onClick={() => { setPopover(false); setDialog(true); }}>加入或创建组织</button>
      </Anchored>
      <Dialog open={dialog} title="加入组织" onClose={() => setDialog(false)}><input aria-label="邀请链接" /></Dialog>
    </>
  );
}

describe('Dialog focus and closing', () => {
  it('returns focus to the popover trigger when the element that opened it is gone', async () => {
    const user = userEvent.setup();
    render(<DialogFromPopover />);
    await user.click(screen.getByRole('button', { name: '当前组织' }));
    await user.click(screen.getByRole('button', { name: '加入或创建组织' }));
    expect(screen.getByRole('dialog', { name: '加入组织' }).contains(document.activeElement)).toBe(true);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('button', { name: '当前组织' })).toHaveFocus();
  });

  it('keeps an outside press from closing unless opted in, and lets a nested handler keep Escape', () => {
    const onClose = vi.fn();
    render(<Dialog open title="设置" onClose={onClose}><input aria-label="名称" onKeyDown={event => event.key === 'Escape' && event.preventDefault()} /></Dialog>);
    fireEvent.mouseDown(screen.getByRole('dialog').parentElement as HTMLElement);
    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
  });
});

function AnchoredMenu({ placement }: { placement?: 'below-start' | 'above-start' }) {
  const [open, setOpen] = useState(false);
  return (
    <MotionProvider>
      <Anchored open={open} onClose={() => setOpen(false)} placement={placement} trigger={
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>我的账号</button>
      }>
        <Menu label="账号" autoFocus items={[{ id: 'a', label: '通讯录', onSelect: () => setOpen(false) }]} />
      </Anchored>
      <button type="button">外部</button>
    </MotionProvider>
  );
}

function AnchoredPanel() {
  const [open, setOpen] = useState(false);
  return (
    <Anchored open={open} onClose={() => setOpen(false)} trigger={
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>通知</button>
    }>
      <section aria-label="通知面板"><h2>通知</h2><button type="button">全部</button></section>
    </Anchored>
  );
}

describe('Anchored popover and sheet', () => {
  it('closes on Escape and on an outside touch, returning focus to the trigger after a selection', async () => {
    const user = userEvent.setup();
    reduced = true;
    render(<AnchoredMenu />);
    const trigger = screen.getByRole('button', { name: '我的账号' });
    await user.click(trigger);
    expect(screen.getByRole('menuitem', { name: '通讯录' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    fireEvent.pointerDown(screen.getByRole('button', { name: '外部' }));
    expect(screen.queryByRole('menu')).toBeNull();

    await user.click(trigger);
    await user.keyboard('{Enter}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('moves keyboard focus into a panel that does not focus itself', async () => {
    const user = userEvent.setup();
    render(<AnchoredPanel />);
    screen.getByRole('button', { name: '通知' }).focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('button', { name: '全部' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: '通知' })).toHaveFocus();
  });

  it('enters from the anchor on a desktop, rises as a sheet on a phone and keeps the exit layer inert', async () => {
    const user = userEvent.setup();
    const view = render(<AnchoredMenu />);
    const trigger = screen.getByRole('button', { name: '我的账号' });
    await user.click(trigger);
    const layer = document.querySelector('.app-anchored__layer') as HTMLElement;
    expect(layer).toHaveClass('app-popover');
    expect(play).toHaveBeenLastCalledWith(layer, { opacity: [0, 1], transform: ['translateY(-4px)', 'none'] }, { duration: 0.18, ease: [0.16, 1, 0.3, 1] });
    await user.keyboard('{Escape}');
    expect(trigger).toHaveFocus();
    expect(layer).toHaveAttribute('inert');
    expect(layer).toHaveAttribute('aria-hidden', 'true');
    expect(play).toHaveBeenLastCalledWith(layer, { opacity: [1, 0] }, { duration: 0.12, ease: [0.2, 0.8, 0.2, 1] });
    await act(async () => play.mock.results.at(-1)!.value.finish());
    expect(document.querySelector('.app-anchored__layer')).toBeNull();
    view.unmount();

    render(<AnchoredMenu placement="above-start" />);
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    expect(play.mock.lastCall?.[1]).toEqual({ opacity: [0, 1], transform: ['translateY(4px)', 'none'] });
  });

  it('uses the sheet preset on a phone and renders the final state when motion is reduced', async () => {
    const user = userEvent.setup();
    compact = true;
    const view = render(<AnchoredMenu />);
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    expect(play).toHaveBeenLastCalledWith(expect.any(HTMLElement), { opacity: [0, 1], transform: ['translateY(8px)', 'none'] }, { duration: 0.26, ease: [0.16, 1, 0.3, 1] });
    view.unmount();
    play.mockClear();
    reduced = true;
    render(<AnchoredMenu />);
    await user.click(screen.getByRole('button', { name: '我的账号' }));
    await user.keyboard('{Escape}');
    expect(play).not.toHaveBeenCalled();
    expect(document.querySelector('.app-anchored__layer')).toBeNull();
  });
});

describe('Dialog motion', () => {
  function Toggle() {
    const [open, setOpen] = useState(false);
    return (
      <MotionProvider>
        <button type="button" onClick={() => setOpen(true)}>打开</button>
        <Dialog open={open} title="设置" onClose={() => setOpen(false)}><p>内容</p></Dialog>
      </MotionProvider>
    );
  }

  it('fades the backdrop and panel in together, returns focus at once and keeps the exit inert', async () => {
    const user = userEvent.setup();
    render(<Toggle />);
    await user.click(screen.getByRole('button', { name: '打开' }));
    const layer = document.querySelector('.ui-dialog-layer') as HTMLElement;
    expect(layer.querySelector('.ui-dialog-backdrop')).not.toBeNull();
    expect(play).toHaveBeenLastCalledWith(layer, { opacity: [0, 1] }, { duration: 0.18, ease: [0.2, 0.8, 0.2, 1] });
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: '打开' })).toHaveFocus();
    expect(layer).toHaveAttribute('inert');
    expect(screen.queryByRole('dialog')).toBeNull();
    await act(async () => play.mock.results.at(-1)!.value.finish());
    expect(document.querySelector('.ui-dialog-layer')).toBeNull();
  });
});

describe('Menu keys', () => {
  it('moves to the first and last item with Home and End', async () => {
    const user = userEvent.setup();
    render(<Menu label="新建" autoFocus items={['创建 Agent', '新建群聊', '加入组织'].map(label => ({ id: label, label, onSelect: () => {} }))} />);
    screen.getByRole('menuitem', { name: '新建群聊' }).focus();
    await user.keyboard('{End}');
    expect(screen.getByRole('menuitem', { name: '加入组织' })).toHaveFocus();
    await user.keyboard('{Home}');
    expect(screen.getByRole('menuitem', { name: '创建 Agent' })).toHaveFocus();
  });
});

describe('Anchored reopened during its exit', () => {
  it('focuses the first menu item again instead of reviving the closing content', async () => {
    const user = userEvent.setup();
    render(<AnchoredMenu placement="above-start" />);
    const trigger = screen.getByRole('button', { name: '我的账号' });
    await user.click(trigger);
    await act(async () => play.mock.results.at(-1)!.value.finish());
    fireEvent.pointerDown(screen.getByRole('button', { name: '外部' }));
    expect(document.querySelector('.app-anchored__layer')).toHaveAttribute('inert');
    trigger.focus();
    await user.keyboard('{Enter}');
    expect(document.querySelectorAll('.app-anchored__layer')).toHaveLength(1);
    expect(screen.getByRole('menuitem', { name: '通讯录' })).toHaveFocus();
  });
});

describe('Dialog reopened during its exit', () => {
  it('starts from fresh content instead of reviving the closing form', async () => {
    const user = userEvent.setup();
    function Reopen() {
      const [open, setOpen] = useState(false);
      return (
        <MotionProvider>
          <button type="button" onClick={() => setOpen(true)}>打开</button>
          <Dialog open={open} title="设置" onClose={() => setOpen(false)}><input aria-label="名称" /></Dialog>
        </MotionProvider>
      );
    }
    render(<Reopen />);
    await user.click(screen.getByRole('button', { name: '打开' }));
    await user.type(screen.getByRole('textbox', { name: '名称' }), '草稿');
    await user.keyboard('{Escape}');
    expect(document.querySelector('.ui-dialog-layer')).toHaveAttribute('inert');
    await user.keyboard('{Enter}');
    expect(document.querySelectorAll('.ui-dialog-layer')).toHaveLength(1);
    expect(screen.getByRole('textbox', { name: '名称' })).toHaveValue('');
    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);
  });
});
