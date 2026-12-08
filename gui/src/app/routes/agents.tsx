/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P2):
 * - Pages agent-create, agent-edit and avatar are placeholders (page name only) until P2 builds them.
 * - A placeholder offers no entry (coordinator ruling, critic-486 m8, 2026-12-09): `agent-create` is
 *   `available: () => false` until P2 builds it, so the shell's ＋ menu lists no 创建 Agent item. The Agent
 *   page's own 创建 Agent button is the form's entry meanwhile. P2 removes the line with the placeholder.
 * - P2 owns this file from here: the agent object panel, its ports and availability go here.
 */
import { PlaceholderPage } from '../../components/shell';
import { defineRouteModule } from './types';

export const agentsModule = defineRouteModule<undefined>({
  id: 'agents',
  pages: {
    'agent-create': () => <PlaceholderPage title="创建 Agent" />,
    'agent-edit': () => <PlaceholderPage title="编辑 Agent" />,
    avatar: () => <PlaceholderPage title="更换头像" />,
  },
  available: {
    'agent-create': () => false,
  },
});
