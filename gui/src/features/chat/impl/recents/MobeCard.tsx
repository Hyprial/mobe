/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1, decision d-agent-journey):
 * - The sidebar identity slot is the main Agent: the `agent.list` row marked `main`. It shows that Agent's display
 *   name and avatar and opens its conversation directly; there is no local dialog and no recipient picker.
 * - The main Agent's conversations do not appear in recents; their unread count, read from the same conversation
 *   directory the recent list uses, shows on this slot. It reads as selected while one of them is open.
 * - While the list is being read the slot says so. A failed read, or a list without a main row, is a retryable
 *   read error. The slot never shows 「未配置」 or a stand-in mobe that could be opened.
 * - Without a signed-in session the slot keeps the static, non-interactive mobe mark.
 * - Desktop and phone render this same component (the compact layout switches containers only).
 */
import { useGuiCapabilities } from '../../../../app/capabilities';
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import { Button } from '../../../../components/primitives';
import type { GuiRoute } from '../../../../state/routes';
import { avatarKey, useAvatars } from '../../../avatar';
import { mainAgentRecents, type MainAgent } from '../main-agent/main-agent';
import { useMainAgent } from '../main-agent/use-main-agent';
import type { ConversationPorts } from '../ports';
import { useConversationDirectory } from './use-conversation-directory';
import './recents.css';
import '../main-agent/main-agent.css';

type Ports = Pick<ConversationPorts, 'avatar' | 'unread' | 'people'>;

interface MobeCardProps {
  readonly connected?: boolean;
  readonly navigate?: (route: GuiRoute) => void;
  readonly ports?: Ports;
  readonly route?: GuiRoute;
}

function StaticMark() {
  return (
    <div className="mobe-card" data-mobe-card="true">
      <Avatar subject={{ kind: 'agent', name: 'mobe', look: defaultMobeLook('mobe') }} size={56} decorative />
      <span className="mobe-card__name">mobe</span>
    </div>
  );
}

function ReadState({ status, retry }: { readonly status: 'loading' | 'missing' | 'error' | 'unavailable'; readonly retry?: () => void }) {
  if (status === 'loading') {
    return <div className="mobe-card mobe-card--status" data-mobe-card="loading" role="status">
      <p>正在读取主 Agent</p>
    </div>;
  }
  return <div className="mobe-card mobe-card--status" data-mobe-card="error" role="alert">
    <p>{status === 'missing' ? '还没有读到主 Agent' : '主 Agent 读取失败'}</p>
    {status !== 'unavailable' && retry && <Button variant="ghost" size="sm" onClick={retry}>重新读取</Button>}
  </div>;
}

function MainAgentEntry({ agent, navigate, ports, route }: Omit<MobeCardProps, 'connected'> & { readonly agent: MainAgent }) {
  const capabilities = useGuiCapabilities();
  const directory = useConversationDirectory({ capabilities, ports });
  const { conversationIds, unread } = mainAgentRecents(directory.rows, agent);
  const key = avatarKey({ kind: 'agent', agentId: agent.agentId });
  const resolved = useAvatars(ports?.avatar, [key]).get(key);
  const open = route?.page === 'chat'
    && ((route.targetUri !== undefined && (route.targetUri === agent.uri || route.targetUri === agent.agentId))
      || (route.conversationId !== undefined && conversationIds.includes(route.conversationId)));
  const avatar = <Avatar subject={{ kind: 'agent', name: agent.name, image: resolved?.image ?? null,
    look: resolved?.look ?? defaultMobeLook(agent.agentId) }} size={56} decorative />;
  return (
    <Button variant="ghost" className={`mobe-card${open ? ' is-selected' : ''}`} data-mobe-card="true"
      aria-label={unread > 0 ? `和 ${agent.name} 对话，${unread} 条未读` : `和 ${agent.name} 对话`}
      aria-current={open ? 'true' : undefined} disabled={!navigate}
      onClick={() => navigate?.({ page: 'chat', targetUri: agent.uri })}>
      {avatar}
      <span className="mobe-card__name">{agent.name}</span>
      {unread > 0 && <span className="ui-list-row__badge" aria-hidden="true">{unread > 99 ? '99+' : unread}</span>}
    </Button>
  );
}

export function MobeCard({ connected, ...props }: MobeCardProps) {
  const capabilities = useGuiCapabilities();
  const main = useMainAgent(capabilities);
  if (!(connected ?? Boolean(capabilities.chatSession?.actor))) return <StaticMark />;
  if (main.status === 'ready') return <MainAgentEntry agent={main.agent} {...props} />;
  return <ReadState status={main.status} retry={main.retry} />;
}
