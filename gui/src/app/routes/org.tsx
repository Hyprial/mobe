/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P3):
 * - Pages contacts, org and org-manage. F mounts the existing contacts and organisation pages unchanged;
 *   org-manage is a placeholder until P3 builds it.
 * - `available.contacts` needs an Agent source (directory api, or outside a live runtime an injected seed or
 *   gateway). The organisation page's availability reads the domain that the shell owns (its provider and the
 *   signed-in unwired probe live there, P3-F3), so it stays in `shell/Shell.tsx`; P3 moves it here together
 *   with the domain when it rewrites the organisation pages.
 * - P3 owns this file from here: org pill, org switcher, org dialog, account org line and the object org pill.
 */
import { PlaceholderPage } from '../../components/shell';
import { ContactsPage } from '../../pages/ContactsPage';
import { OrgPage } from '../../pages/OrgPage';
import { defineRouteModule } from './types';

export const orgModule = defineRouteModule<undefined>({
  id: 'org',
  pages: {
    contacts: ({ state, dispatch, composition }) => {
      const live = Boolean(composition.chat.live);
      return (
        <ContactsPage
          state={state}
          dispatch={dispatch}
          seed={live ? undefined : composition.agentSeed}
          gateway={live ? undefined : composition.agentGateway}
        />
      );
    },
    org: ({ dispatch }) => <OrgPage dispatch={dispatch} />,
    'org-manage': () => <PlaceholderPage title="管理组织" />,
  },
  available: {
    contacts: ({ capabilities, composition }) => capabilities.agents?.list !== undefined
      || (!composition.chat.live && (composition.agentSeed !== undefined || composition.agentGateway !== undefined)),
  },
});
