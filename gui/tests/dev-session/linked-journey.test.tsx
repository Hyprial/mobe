import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { LinkedPreviewComposition } from '../support/linked-composition';
import { openFromPlus } from '../support/shell-navigation';

describe('linked development session', () => {
  it('J2 V-03 creates one more Agent from the linked session and shows both states', async () => {
    const user = userEvent.setup({ delay: null });
    render(<LinkedPreviewComposition />);

    await openFromPlus(user, 'contacts');
    expect(screen.getAllByTestId(/^contact-agent-/)).toHaveLength(1);
    expect(screen.queryByText(/显示 \d+ \/ \d+ 个 Agent/)).toBeNull();

    await user.click(screen.getByRole('button', { name: '创建 Agent' }));
    await user.type(screen.getByLabelText('名称'), '整理助手');
    await user.type(screen.getByLabelText('职责'), '整理');
    expect(screen.queryByLabelText('模型服务')).toBeNull();
    await user.click(screen.getByRole('button', { name: '创建 Agent' }));

    await screen.findByTestId('agent-detail-panel');
    await user.click(screen.getByRole('link', { name: 'Agent' }));
    expect(screen.getAllByTestId(/^contact-agent-/)).toHaveLength(2);
    expect(screen.queryByText(/显示 \d+ \/ \d+ 个 Agent/)).toBeNull();

    await user.click(screen.getByText('整理助手'));
    const detail = document.querySelector('[data-selected="true"]') as HTMLElement;
    expect(detail).not.toHaveTextContent('模型服务');
    expect(detail).toHaveTextContent('未连接渠道');
  }, 20_000);

  it('V-05 offers the account menu with settings only and mounts no Agent settings page', async () => {
    const user = userEvent.setup({ delay: null });
    render(<LinkedPreviewComposition />);

    await user.click(
      screen.getByRole('button', { name: '我的账号' }),
    );
    expect(screen.getByRole('button', { name: '用户设置' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Agent 设置' })).toBeNull();
    expect(document.querySelector('[data-page="connections"]')).toBeNull();
    expect(document.querySelector('[data-module]')).toBeNull();
  }, 20_000);
});
