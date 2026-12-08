/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P2):
 * - Pages agent-create, agent-edit and avatar are placeholders (page name only) until P2 builds them.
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
});
