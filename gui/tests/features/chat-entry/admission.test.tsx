import { fireEvent, render, screen, within } from '@testing-library/react';
import { ChatNewView, GroupNewView, groupNewViewModel } from '../../../src/features/chat';

it('explains how an Agent in the group can handle a preapproved application', () => {
  const model = groupNewViewModel({
    available: true, candidateStatus: 'ready', candidates: [{ id: 'a.test', name: '小林', kind: 'agent' }],
    selectedIds: [], name: '', createState: { status: 'idle' },
  });
  render(<GroupNewView model={model} actions={{ onName: vi.fn(), onToggle: vi.fn() }} />);
  const members = screen.getByRole('group', { name: '选择群成员' });
  expect(members).toHaveTextContent(/接待 Agent.*群成员.*预批.*60 秒/);
});

it('keeps both the application action and the form attached to their own Agent', () => {
  const targets = ['小林', '小乔'].map(title => ({
    id: title, title, role: 'agent:long-id', kind: 'agent' as const,
    avatar: { kind: 'agent' as const, name: title },
  }));
  render(<ChatNewView model={{ status: 'ready', error: null, targets }}
    actions={{ onPickTarget: vi.fn(), applicationFor: () => ({
      send: vi.fn(), org: 'support', owner: '阿明', machine: '工作站',
    }) }} />);
  const [first, second] = screen.getAllByRole('listitem');
  expect(within(second).getByText(/阿明.*工作站/)).toBeVisible();
  fireEvent.click(within(second).getByRole('button', { name: /申请加入服务群.*小乔/ }));
  expect(within(second).getByRole('group', { name: /小乔/ })).toBeVisible();
  expect(within(first).queryByLabelText('完整群名')).toBeNull();
});

it('confirms a specific receptionist and root before submitting one request', async () => {
  const send = vi.fn().mockResolvedValue({ ok: true, items: [] });
  const recipient = 'agent:owner:desk:a.' + 'b'.repeat(26);
  const conversationId = 'g.' + 'a'.repeat(26);
  const onPickTarget = vi.fn();
  render(<ChatNewView model={{ status: 'ready', error: null, targets: [{
    id: recipient, title: '接待', role: null, kind: 'agent', avatar: { kind: 'agent', name: '接待' },
  }] }} actions={{ onPickTarget, applicationFor: () => ({
    send, org: 'support', owner: 'owner', machine: 'desk',
  }) }} />);
  fireEvent.click(screen.getByText('申请加入服务群'));
  fireEvent.change(screen.getByLabelText('完整群名'), { target: { value: 'support' } });
  fireEvent.change(screen.getByLabelText(/群编号/), { target: { value: conversationId } });
  fireEvent.click(screen.getByText('核对申请'));
  expect(send).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText('确认并发送申请'));
  expect(await screen.findByRole('status')).toHaveTextContent(/已提交.*support.*接待/);
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith({
    action: 'apply', confirm: true, org: 'support', title: 'support', conversationId,
    recipient, request: expect.stringMatching(/^[a-f0-9]{32}$/),
  });
  expect(onPickTarget).not.toHaveBeenCalled();
});
