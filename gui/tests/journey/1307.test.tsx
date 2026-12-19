import { authenticatedTestActions } from "../support/demo-baseline";
import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import type { GuiCapabilities } from '../../src/app/capabilities';
import { ChatNewView, useChatNewController } from '../../src/features/chat';

const { directory } = vi.hoisted(() => ({
  directory: [
    { mine: true, name: '个人笔记', ownerLabel: '我', machineLabel: '甲', id: 'a.' + 'a'.repeat(26), chatTargetId: 'agent:me:desk:notes' },
    { mine: false, name: '普通翻译', ownerLabel: '小林', machineLabel: '乙', id: 'a.' + 'b'.repeat(26), chatTargetId: 'agent:lin:desk:translate' },
  ],
}));
vi.mock('../../src/features/org', async original => ({
  ...await original<typeof import('../../src/features/org')>(),
  useOrgDomain: () => ({ snapshot: {
    currentOrgId: 'group-demo', orgs: [{ id: 'group-demo' }], orgAgentDirectory: { 'group-demo': directory },
  } }),
}));

it.each(directory)('#1307 $name 只提供普通私聊入口', async agent => {
  const navigate = vi.fn();
  const admission = vi.fn();
  const capabilities: GuiCapabilities = {
    account: authenticatedTestActions(),
    chatSend: { storageName: 'test', pendingOperationKey: () => null, send: vi.fn(),
      recover: vi.fn(), sendWithKey: vi.fn(), recoverKey: vi.fn(), clear: vi.fn() },
    chatSession: { actor: 'user:me', generation: 'one' },
    groupAdmin: { admission, createGroup: vi.fn(), getGroup: vi.fn(), addMember: vi.fn(), removeMember: vi.fn() },
    chatTargets: async () => directory.map(row => ({
      targetKind: 'agent' as const, targetUri: row.chatTargetId, actor: row.chatTargetId,
      deliverable: true, agentId: row.id, displayName: row.name,
    })),
  };
  function Picker() {
    const view = useChatNewController({ capabilities, navigate });
    return <ChatNewView {...view} />;
  }
  render(<Picker />);
  const label = await screen.findByText(agent.name);
  const row = within(label.closest('li')!);
  console.info(agent.name, row.getAllByRole('button').map(el => el.textContent));
  expect.soft(row.queryByRole('button', { name: /申请加入服务群/ })).toBeNull();
  fireEvent.click(label);
  expect(navigate).toHaveBeenCalledWith({ page: 'chat', targetUri: agent.chatTargetId });
  expect(admission).not.toHaveBeenCalled();
});
