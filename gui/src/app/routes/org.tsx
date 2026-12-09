/**
 * Decision record (GUI rework F, 2026-12-08; owner slice P3):
 * - Pages contacts, org and org-manage. F mounts the existing contacts and organisation pages unchanged;
 *   org-manage is a placeholder until P3 builds it.
 * - `available.contacts` needs an Agent source (directory api, or outside a live runtime an injected seed or
 *   gateway).
 * - `available.org` is the organisation page's one rule and lives here (critic-486 m7, 2026-12-09): the shell
 *   adds none of its own, so a later slice can loosen or tighten it in this file alone. It reads the
 *   organisation domain that the shell still provides (P3-F3): an availability function may use hooks and runs
 *   inside that provider, so `useOrgDomain()` there is the shell's own domain. The page is shown while the
 *   domain's snapshot is anything but `unwired`; the provider is the single source, so the shell's own probe of
 *   the snapshot (signed in, the live source read an empty organisation list) is gone with the rule. A
 *   composition that brings its own provider is read the same way.
 * - P3 owns this file from here: org pill, org switcher, org dialog, account org line and the object org pill.
 *
 * Decision record (GUI rework P3 layer A, 2026-12-09; P3-plan §1.1, §1.2, §1.7, §2.1):
 * - The entry slots hand the shell to `features/org` screens; the feature owns the views and controllers, this
 *   file only names the slots. `accountOrgLine` is a hook the shell calls on every render, so it also carries
 *   the effect that clears a viewed organisation a refresh no longer lists.
 */
import {
  ObjectOrgPillScreen,
  OrgDialogScreen,
  OrgPillScreen,
  OrgSwitcherScreen,
  useAccountOrgLine,
  useOrgDomain,
} from '../../features/org';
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
    org: () => useOrgDomain().snapshot.status !== 'unwired',
  },
  popovers: {
    'org-switcher': ({ shell }) => <OrgSwitcherScreen shell={shell} />,
    'org-dialog': ({ shell }) => <OrgDialogScreen shell={shell} />,
  },
  objectOrgPill: ({ shell, subject }) => <ObjectOrgPillScreen shell={shell} subject={subject} />,
  sidebar: {
    orgPill: ({ shell }) => <OrgPillScreen shell={shell} />,
    accountOrgLine: ({ shell }) => useAccountOrgLine(shell),
  },
});
