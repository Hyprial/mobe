/*
 * Decision record (GUI rework F, 2026-12-09): `ShellPage` shows the way back at every width, in its title row,
 * worded by the shell (「返回对话」 on a desktop, 「返回」 on a phone), as in the prototype. Before, a desktop page
 * had none and, with the recent list still empty, no way back to the chat page at all.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  ObjectOrgPill,
  ObjectOrgPillContext,
  ObjectPanelFrame,
  PlaceholderPage,
  PopoverFrame,
  ShellLayoutContext,
  ShellPage,
} from '../../src/components/shell';

describe('shell frames', () => {
  it('shows only the page name on a placeholder page', () => {
    const { container } = render(<PlaceholderPage title="动态" />);
    expect(screen.getByRole('heading', { level: 1, name: '动态' })).toBeInTheDocument();
    expect(container.textContent).toBe('动态');
  });

  it('shows the way back at every width, worded by the shell', async () => {
    const back = vi.fn();
    const { rerender } = render(
      <ShellLayoutContext.Provider value={{ compact: false, back, backLabel: '返回对话' }}><ShellPage title="通讯录" /></ShellLayoutContext.Provider>,
    );
    expect(screen.queryByRole('button', { name: '返回' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '返回对话' }));
    expect(back).toHaveBeenCalledTimes(1);
    rerender(<ShellLayoutContext.Provider value={{ compact: true, back, backLabel: '返回' }}><ShellPage title="通讯录" /></ShellLayoutContext.Provider>);
    expect(screen.queryByRole('button', { name: '返回对话' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(back).toHaveBeenCalledTimes(2);
  });

  it('draws no way back where the shell offers none', () => {
    render(<ShellLayoutContext.Provider value={{ compact: false, back: null, backLabel: '返回对话' }}><ShellPage title="通讯录" /></ShellLayoutContext.Provider>);
    expect(screen.queryByRole('button', { name: /返回/ })).toBeNull();
    expect(document.querySelector('.ui-shell-back')).toBeNull();
  });

  it('lets a page override the back target and centre a custom title', async () => {
    const own = vi.fn();
    render(
      <ShellLayoutContext.Provider value={{ compact: true, back: vi.fn(), backLabel: '返回' }}>
        <ShellPage title={<button type="button">Research</button>} titleAlign="center" onBack={own} actions={<span>动作</span>} />
      </ShellLayoutContext.Provider>,
    );
    await userEvent.click(screen.getByRole('button', { name: '返回' }));
    expect(own).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button', { name: 'Research' }).closest('header')).toHaveClass('ui-shell-page__header--center');
    expect(screen.getByText('动作')).toBeInTheDocument();
  });

  it('names a way back that does not lead to the chat, when the page says where it leads', async () => {
    const back = vi.fn();
    const { rerender } = render(
      <ShellLayoutContext.Provider value={{ compact: false, back, backLabel: '返回对话' }}>
        <ShellPage title="设备详情" backLabel="返回设备" />
      </ShellLayoutContext.Provider>,
    );
    expect(screen.queryByRole('button', { name: '返回对话' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '返回设备' }));
    expect(back).toHaveBeenCalledTimes(1);
    rerender(
      <ShellLayoutContext.Provider value={{ compact: true, back, backLabel: '返回' }}>
        <ShellPage title="设备详情" backLabel="返回设备" />
      </ShellLayoutContext.Provider>,
    );
    expect(screen.queryByRole('button', { name: '返回' })).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '返回设备' }));
    expect(back).toHaveBeenCalledTimes(2);
  });

  it('keeps the wording of a sub-page that overrides the back target under the label it passes', async () => {
    const own = vi.fn();
    render(
      <ShellLayoutContext.Provider value={{ compact: false, back: vi.fn(), backLabel: '返回对话' }}>
        <ShellPage title="凭据" onBack={own} backLabel="返回详情" />
      </ShellLayoutContext.Provider>,
    );
    await userEvent.click(screen.getByRole('button', { name: '返回详情' }));
    expect(own).toHaveBeenCalledTimes(1);
  });

  it('frames an object panel with close, header, actions and tabs', async () => {
    const onClose = vi.fn();
    render(
      <ObjectPanelFrame title="Research" onClose={onClose} header={<p>头部</p>} actions={<button type="button">编辑</button>} tabs={<p>页签</p>}>
        内容
      </ObjectPanelFrame>,
    );
    expect(screen.getByRole('complementary', { name: 'Research' })).toBeInTheDocument();
    expect(screen.getByText('头部')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '编辑' })).toBeInTheDocument();
    expect(screen.getByText('页签')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '关闭面板' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('frames popover content with a name and footer', () => {
    render(<PopoverFrame label="通知" footer={<span>底部</span>}>列表</PopoverFrame>);
    expect(screen.getByRole('group', { name: '通知' })).toHaveTextContent('列表底部');
  });

  it('renders the object organisation pill only when a renderer is registered', () => {
    const subject = { kind: 'agent', agentId: 'a.1' } as const;
    const { container, rerender } = render(<ObjectOrgPill subject={subject} />);
    expect(container.textContent).toBe('');
    rerender(
      <ObjectOrgPillContext.Provider value={(s) => (s.kind === 'agent' ? `org of ${s.agentId}` : null)}>
        <ObjectOrgPill subject={subject} />
      </ObjectOrgPillContext.Provider>,
    );
    expect(container.textContent).toBe('org of a.1');
  });
});
