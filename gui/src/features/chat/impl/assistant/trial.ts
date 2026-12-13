import type { ConnectedChatController } from '../../../chat-channels';

export async function prepareTrialChat(
  controller: ConnectedChatController,
  agentId: string,
  active: () => boolean = () => true,
): Promise<string | null> {
  const available = () => {
    const state = controller.getSnapshot();
    return active() && !state.recoveryPending
      && !Object.values(state.entries).some(entry => entry.operation?.status === 'in-flight');
  };
  if (!available()) return null;
  await controller.start();
  if (!available()) return null;
  const matches = () => controller.getSnapshot().targets.filter(row => row.kind === 'agent' && row.agentId === agentId);
  if (!matches().length) await controller.retry();
  if (!available() || controller.getSnapshot().status !== 'ready') return null;
  const targets = matches();
  const target = targets[0];
  if (targets.length !== 1 || !target || target.availability !== 'available') return null;
  if (!controller.getSnapshot().drafts[target.id]) {
    controller.setDraft(target.id, '今天订会议室，周五整理材料。帮我排一下先后顺序。');
  }
  return target.id;
}
