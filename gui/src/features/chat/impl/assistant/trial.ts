import type { ConnectedChatController } from '../../../chat-channels';

export async function prepareTrialChat(
  controller: ConnectedChatController,
  agentId: string,
  active: () => boolean = () => true,
  readEntry?: () => Promise<{ uri: string; matches: (uri: string) => boolean } | null>,
): Promise<string | null> {
  const available = () => {
    const state = controller.getSnapshot();
    return active() && !state.recoveryPending
      && !Object.values(state.entries).some(entry => entry.operation?.status === 'in-flight');
  };
  if (!available()) return null;
  const retry = controller.getSnapshot().status === 'error';
  if (!retry) await controller.start();
  if (!available()) return null;
  const [, entry] = await Promise.all([retry ? controller.retry() : controller.refreshTargets(), readEntry?.()]);
  const state = controller.getSnapshot();
  if (!available() || state.status !== 'ready' || state.targetRefresh || entry === null) return null;
  const agents = state.targets.filter(row => row.kind === 'agent');
  const targets = agents.filter(row => row.agentId === agentId);
  const target = targets[0];
  if (targets.length !== 1 || !target || (entry && entry.uri !== target.id)) return null;
  const endpoints = agents.filter(row => entry ? entry.matches(row.id) : row.id === target.id);
  if (endpoints.length !== 1 || endpoints[0]?.availability !== 'available') return null;
  if (!state.drafts[target.id]) {
    controller.setDraft(target.id, '今天订会议室，周五整理材料。帮我排一下先后顺序。');
  }
  return target.id;
}
