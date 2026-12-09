import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {
  Chip,
  ConfirmDialog,
  IconButton,
  ListRow,
  Menu,
  Switch,
  Tabs,
} from '../../src/components/primitives';

describe('IconButton', () => {
  it('uses the label as its accessible name and shows a badge count', async () => {
    const onClick = vi.fn();
    render(<IconButton icon="bell" label="通知" badge={2} onClick={onClick} />);
    const button = screen.getByRole('button', { name: '通知，2 条未读' });
    await userEvent.click(button);
    expect(onClick).toHaveBeenCalledTimes(1);
    expect(button).toHaveTextContent('2');
  });

  it('is enabled by default and, when disabled, carries the attribute and ignores clicks', async () => {
    const onClick = vi.fn();
    const { rerender } = render(<IconButton icon="paper-plane-tilt" label="发送" onClick={onClick} />);
    expect(screen.getByRole('button', { name: '发送' })).toBeEnabled();
    rerender(<IconButton icon="paper-plane-tilt" label="发送" onClick={onClick} disabled />);
    const button = screen.getByRole('button', { name: '发送' });
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });

  it('hides a zero badge and reflects pressed state', () => {
    render(<IconButton icon="sidebar" label="收起侧栏" badge={0} pressed />);
    const button = screen.getByRole('button', { name: '收起侧栏' });
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(button.textContent).toBe('');
  });
});

describe('Tabs', () => {
  it('renders a tablist and reports the chosen tab', async () => {
    const onChange = vi.fn();
    render(
      <Tabs
        label="组织"
        value="overview"
        onChange={onChange}
        items={[{ id: 'overview', label: '概览' }, { id: 'members', label: '成员' }]}
      />,
    );
    expect(screen.getByRole('tablist', { name: '组织' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '概览' })).toHaveAttribute('aria-selected', 'true');
    await userEvent.click(screen.getByRole('tab', { name: '成员' }));
    expect(onChange).toHaveBeenCalledWith('members');
  });

  it('moves between tabs with the arrow keys', async () => {
    const onChange = vi.fn();
    render(
      <Tabs label="页签" value="a" onChange={onChange} items={[{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }]} />,
    );
    screen.getByRole('tab', { name: 'A' }).focus();
    await userEvent.keyboard('{ArrowRight}');
    expect(onChange).toHaveBeenCalledWith('b');
  });
});

describe('Switch', () => {
  it('is a switch with a name and toggles', async () => {
    const onChange = vi.fn();
    render(<Switch label="启用" checked={false} onChange={onChange} />);
    const control = screen.getByRole('switch', { name: '启用' });
    expect(control).toHaveAttribute('aria-checked', 'false');
    await userEvent.click(control);
    expect(onChange).toHaveBeenCalledWith(true);
  });
});

describe('ConfirmDialog', () => {
  it('confirms and cancels through the caller', async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ConfirmDialog open title="删除 Agent" body="对话记录留在 OrgFS 里" confirmLabel="删除 Agent" tone="danger"
        onConfirm={onConfirm} onCancel={onCancel} />,
    );
    expect(screen.getByRole('dialog', { name: '删除 Agent' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '删除 Agent' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole('button', { name: '取消' }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});

describe('Menu', () => {
  it('lists items as menu items and selects one', async () => {
    const onSelect = vi.fn();
    render(<Menu label="新建" items={[{ id: 'chat', label: '新对话', onSelect }, { id: 'group', label: '新建群聊', onSelect: vi.fn() }]} />);
    expect(screen.getByRole('menu', { name: '新建' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('menuitem', { name: '新对话' }));
    expect(onSelect).toHaveBeenCalledTimes(1);
  });
});

describe('ListRow', () => {
  it('is a button with title, subtitle and meta when clickable', async () => {
    const onClick = vi.fn();
    render(<ListRow title="Research" subtitle="建议 per-agent memory" meta="19:02" selected onClick={onClick} />);
    const row = screen.getByRole('button', { name: /Research/ });
    expect(row).toHaveAttribute('aria-current', 'true');
    expect(row).toHaveTextContent('19:02');
    await userEvent.click(row);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('is plain content without a handler', () => {
    render(<ListRow title="小周" />);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByText('小周')).toBeInTheDocument();
  });
});

describe('Chip', () => {
  it('shows a label and an optional remove control', async () => {
    const onRemove = vi.fn();
    render(<Chip label="#网络架构优化" onRemove={onRemove} />);
    await userEvent.click(screen.getByRole('button', { name: '移除 #网络架构优化' }));
    expect(onRemove).toHaveBeenCalledTimes(1);
  });
});

describe('ListRow badge', () => {
  it('shows a non-zero unread count and names it', () => {
    render(<ListRow title="Research" badge={3} onClick={() => undefined} />);
    const row = screen.getByRole('button', { name: /Research.*3 条未读/ });
    expect(row.querySelector('.ui-list-row__badge')).toHaveTextContent('3');
  });

  it('hides a zero count', () => {
    const { container } = render(<ListRow title="Research" badge={0} />);
    expect(container.querySelector('.ui-list-row__badge')).toBeNull();
  });
});

describe('Menu separators', () => {
  it('draws a separator before a grouped item but never first', () => {
    render(<Menu label="新建" items={[
      { id: 'a', label: 'A', onSelect: vi.fn(), separatorBefore: true },
      { id: 'b', label: 'B', onSelect: vi.fn(), separatorBefore: true },
    ]} />);
    expect(screen.getAllByRole('separator')).toHaveLength(1);
  });
});
