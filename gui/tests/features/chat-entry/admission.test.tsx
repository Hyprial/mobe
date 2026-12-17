import { fireEvent, render, screen } from '@testing-library/react';
import { ChatNewView } from '../../../src/features/chat';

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
  await screen.findByText(/已提交/);
  expect(send).toHaveBeenCalledTimes(1);
  expect(send).toHaveBeenCalledWith({
    action: 'apply', confirm: true, org: 'support', title: 'support', conversationId,
    recipient, request: expect.stringMatching(/^[a-f0-9]{32}$/),
  });
  expect(onPickTarget).not.toHaveBeenCalled();
});
