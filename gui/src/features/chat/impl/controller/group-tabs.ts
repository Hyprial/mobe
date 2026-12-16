import type { GuiCapabilities } from '../../../../app/capabilities';
import type { GuiRoute } from '../../../../state/routes';

export interface GroupTabs {
  items?: readonly { conversationId: string; title: string }[];
  busy?: boolean;
  error?: string;
  onSelect?: (conversationId: string) => void;
  onCreate?: (title: string) => Promise<boolean>;
  onRefresh?: () => void;
}

export function useGroupTabs(
  _capabilities: GuiCapabilities,
  _conversationId: string | null,
  _navigate: (route: GuiRoute) => void,
  _refreshDirectory: () => Promise<void>,
): GroupTabs {
  return {};
}
