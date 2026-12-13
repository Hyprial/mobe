/**
 * Decision record (dev session selectors, gui-dev-product-parity-2026-11-09):
- The unconfigured channel row is always present in fixture projections so a
  newly created Agent renders its channel state in the same commit that adds it.
- Chat replies here are development simulation data; they never claim a real
  host acknowledged a message.
- Retired projections (GUI rework F-d1, 2026-12-08): the first-run state and the
  organization, machine and topology view models are no longer projected. Those
  pages read their models from other sources; the session keeps only the slices
  that Agent, chat and message-connection previews still read.
 */
import type { ChatSeed } from '../../state/types';
import type { AgentSeed } from '../../state/agent-selectors';
import type { SessionAgent } from '../../state/gui-view-model';
import type { ConnectionSummary } from '../../state/gui-view-model';
import type { LinkedSession } from './session-types';

const SQUIRE_ID = 'agent-squire';
export const FEISHU_CHANNEL_ID = 'channel-feishu';

const CHANNEL_OPEN_ID = 'channel-linked-open';

export function selectConnections(session: LinkedSession): readonly ConnectionSummary[] {
  const hasUnconnected = true;
  return [
    ...session.modelServices.map((service) => ({
      id: service.id,
      kind: 'model' as const,
      label: service.label,
      detail: '已连接',
      status: 'connected' as const,
      usedBy: session.agents.filter(
        (agent) => agent.modelServiceId === service.id,
      ).length,
    })),
    ...(session.messageConnection === 'connected'
      ? [
          {
            id: FEISHU_CHANNEL_ID,
            kind: 'adapter' as const,
            label: '消息连接',
            detail: '已连接',
            status: 'connected' as const,
            usedBy: 1,
          },
        ]
      : []),
    ...(hasUnconnected
      ? [
          {
            id: CHANNEL_OPEN_ID,
            kind: 'adapter' as const,
            label: '消息连接',
            detail: '未配置',
            status: 'unconfigured' as const,
            usedBy: 0,
          },
        ]
      : []),
  ];
}

export function selectAgentSeed(session: LinkedSession): AgentSeed {
  const connections = selectConnections(session);
  const modelLabel =
    session.modelServices[0]?.label ?? '未绑定模型服务';
  return {
    connections,
    organizations: session.org ? [{ id: session.org.id, label: session.org.name }] : [],
    agents: session.agents.map((agent) => ({
      id: agent.id,
      displayName: agent.name,
      role: agent.role,
      avatarTone: agent.id === SQUIRE_ID ? 'green' : 'lilac',
      modelServiceId: agent.modelServiceId ?? undefined,
      channelServiceId:
        session.messageConnection === 'connected' &&
        session.messageConnectionAgentId === agent.id
          ? FEISHU_CHANNEL_ID
          : CHANNEL_OPEN_ID,
      organizationId: session.org?.id ?? null,
      modelLabel,
      capabilities: [],
    })),
  };
}

export function selectChatSeed(session: LinkedSession): ChatSeed {
  return {
    availableTargetId: SQUIRE_ID,
    sendMode: 'reply',
    replyText: '收到，我会继续整理。',
    threads: {
      [SQUIRE_ID]: session.messages.map((message) => ({
        id: message.id,
        targetId: SQUIRE_ID,
        author: message.author === 'me' ? ('user' as const) : ('assistant' as const),
        text: message.text,
        delivery: 'sent' as const,
      })),
    },
  };
}

/** J4 projections: one source, two read-only views. */
export function selectMessageConnection(session: LinkedSession): {
  readonly state: 'not-connected' | 'connected' | 'unavailable';
  readonly agentId: string | null;
  readonly authorizeOutcome: 'success' | 'failure';
} {
  return {
    state:
      session.flowScenarios.feishu === 'unavailable'
        ? 'unavailable'
        : session.messageConnection,
    agentId: session.messageConnectionAgentId,
    authorizeOutcome:
      session.flowScenarios.feishu === 'ready' ||
      session.flowScenarios.feishu === 'unavailable'
        ? 'success'
        : 'failure',
  };
}

/**
 * Chat targets projected from the session. An Agent is sendable only when its
 * model service is connected, so the linked session and the product fixtures
 * never disagree about availability.
 */
export function selectChatTargets(session: LinkedSession): readonly SessionAgent[] {
  const connected = new Set(
    session.modelServices
      .filter((service) => service.state === 'connected')
      .map((service) => service.id),
  );
  return session.agents.map((agent) => ({
    id: agent.id,
    kind: 'agent' as const,
    displayName: agent.name,
    role: agent.role,
    availability:
      agent.modelServiceId !== null && connected.has(agent.modelServiceId)
        ? ('available' as const)
        : ('needs-connection' as const),
    avatarTone: agent.id === SQUIRE_ID ? ('green' as const) : ('lilac' as const),
    modelServiceId: agent.modelServiceId ?? undefined,
    modelLabel:
      session.modelServices.find(
        (service) => service.id === agent.modelServiceId,
      )?.label ?? '未绑定模型服务',
    capabilities: [],
  }));
}
