import { fireEvent, render, screen } from '@testing-library/react';
import { ApplyForGroup, GroupNewView, groupNewViewModel } from '../../../src/features/chat';

it('explains how an Agent in the group can handle a preapproved application', () => {
  const model = groupNewViewModel({
    available: true, candidateStatus: 'ready', candidates: [{ id: 'a.test', name: '小林', kind: 'agent' }],
    selectedIds: [], name: '', createState: { status: 'idle' },
  });
  render(<GroupNewView model={model} actions={{ onName: vi.fn(), onToggle: vi.fn() }} />);
  const members = screen.getByRole('group', { name: '选择群成员' });
  expect(members).toHaveTextContent(/接待 Agent.*群成员.*预批.*60 秒/);
});

it('confirms a specific receptionist and root before submitting one request', async () => {
  const send = vi.fn().mockResolvedValue({ ok: true, items: [] });
  const recipient = 'agent:owner:desk:a.' + 'b'.repeat(26);
  const conversationId = 'g.' + 'a'.repeat(26);
  const onClose = vi.fn();
  render(<ApplyForGroup via={{ send, org: 'support', owner: '阿明', machine: '工作站' }}
    recipient={recipient} name="接待" onClose={onClose} />);
  expect(screen.getByRole('group', { name: /接待/ })).toHaveTextContent(/阿明.*工作站/);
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
  expect(onClose).not.toHaveBeenCalled();
});

it('closes the form when the application is cancelled before sending', () => {
  const onClose = vi.fn();
  render(<ApplyForGroup via={{ send: vi.fn(), org: 'support', owner: '阿明', machine: '工作站' }}
    recipient="agent:owner:desk:a.peer" name="接待" onClose={onClose} />);
  fireEvent.click(screen.getByRole('button', { name: '取消' }));
  expect(onClose).toHaveBeenCalledTimes(1);
});
