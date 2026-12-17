/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.10, §2.2, layer D):
 * - Connects the search popover to the shared `useConversationDirectory` hook from `features/chat`'s public surface
 *   so searching issues zero extra daemon requests.
 * - Selecting a conversation or pasting a whole `mobe://` reference closes the popover before navigating.
 */
import { useMemo, useState } from 'react';
import { usePageAvailable } from '../../../app/page-availability';
import type { GuiCapabilities } from '../../../app/capabilities';
import type { GuiRoute } from '../../../state/routes';
import { useConversationDirectory, type ConversationPorts } from '../../chat';
import { searchViewModel, type SearchActions, type SearchViewModel } from './search-view-model';

export interface SearchControllerInput {
  readonly capabilities: GuiCapabilities;
  readonly ports?: Pick<ConversationPorts, 'avatar' | 'unread'>;
  readonly navigate: (route: GuiRoute) => void;
  readonly closePopover: () => void;
}

export interface SearchController {
  readonly model: SearchViewModel;
  readonly actions: SearchActions;
}

/** Controller for the ⌘K conversation search popover. */
export function useSearchController({
  capabilities,
  ports,
  navigate,
  closePopover,
}: SearchControllerInput): SearchController {
  const [query, setQuery] = useState('');
  const directory = useConversationDirectory({ capabilities, ports });

  const model = useMemo(
    () => searchViewModel({
      directoryStatus: directory.status,
      rows: directory.rows,
      query,
      error: directory.error,
    }),
    [directory.status, directory.rows, query, directory.error],
  );

  const settings = usePageAvailable('settings');
  const device = usePageAvailable('device');
  const contacts = usePageAvailable('contacts');
  const org = usePageAvailable('org');
  const feed = usePageAvailable('feed');
  const agents = usePageAvailable('agent-create');
  const needle = query.trim().toLowerCase();
  const targets: readonly [boolean, string, GuiRoute][] = [
    [settings, '用户设置', { page: 'settings' }],
    [device, '设备', { page: 'device' }],
    [contacts, '通讯录', { page: 'contacts' }],
    [org, '组织', { page: 'org' }],
    [feed, '动态', { page: 'feed' }],
    [agents, '创建 Agent', { page: 'agent-create' }],
  ];
  const destinations = needle ? targets
    .filter(([shown, title]) => shown && title.toLowerCase().includes(needle))
    .map(([, title, route]) => ({ title, open: () => { closePopover(); navigate(route); } })) : [];
  if (contacts && needle && model.status === 'empty' && destinations.length === 0) {
    destinations.push({
      title: '在通讯录查找 ' + query.trim(),
      open: () => { closePopover(); navigate({ page: 'contacts', query: query.trim() }); },
    });
  }
  const actions: SearchActions = {
    destinations,
    onQuery: setQuery,
    onOpen: (conversationId) => {
      closePopover();
      navigate({ page: 'chat', conversationId });
    },
    onOpenReference: (shareLink) => {
      closePopover();
      navigate({ page: 'feed', shareLink });
    },
    onRetry: directory.retry,
  };

  return { model, actions };
}
