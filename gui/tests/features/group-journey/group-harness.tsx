import { vi } from 'vitest';
import type { GuiCapabilities } from '../../../src/app/capabilities';
import {
  GroupNewView,
  GroupPanel,
  useGroupNewController,
  useGroupPanel,
  type ConversationPorts,
} from '../../../src/features/chat';
import type { GuiRoute, ObjectPanelSubject } from '../../../src/state/routes';

export const GROUP_ID = 'g.journeygroupaaaaaaaaaaaaaa';
export const STATIC_PEOPLE = async () => [
  { createdAtMs: 0, updatedAtMs: 0, userKey: 'u-alice', displayName: 'Alice', nickname: null, realName: null, owner: 'alice', kind: 'member' as const },
  { createdAtMs: 0, updatedAtMs: 0, userKey: 'u-zhou', displayName: '小周', nickname: null, realName: null, owner: 'zhou', kind: 'member' as const },
];

export function GroupNewHarness({
  currentOrgId,
  capabilities,
  navigate = vi.fn(),
  toast = vi.fn(),
  backToChat,
  people = STATIC_PEOPLE,
  onCreateOrg,
}: {
  readonly currentOrgId?: string;
  readonly capabilities: GuiCapabilities;
  readonly navigate?: (route: GuiRoute) => void;
  readonly toast?: Parameters<typeof useGroupNewController>[0]['notify'];
  readonly backToChat?: () => void;
  readonly people?: Parameters<typeof useGroupNewController>[0]['people'];
  readonly onCreateOrg?: () => void;
}) {
  const view = useGroupNewController({ currentOrgId, capabilities, navigate, notify: toast, backToChat, people, onCreateOrg });
  return <GroupNewView {...view} />;
}

export function GroupPanelHarness({
  capabilities,
  ports,
  canCall = () => true,
  canChangeAvatar = false,
  navigate = vi.fn(),
  openPanel = vi.fn(),
  toast = vi.fn(),
}: {
  readonly capabilities: GuiCapabilities;
  readonly ports?: Partial<ConversationPorts>;
  readonly canCall?: (method: string) => boolean;
  readonly canChangeAvatar?: boolean;
  readonly navigate?: (route: GuiRoute) => void;
  readonly openPanel?: (subject: ObjectPanelSubject | null) => void;
  readonly toast?: Parameters<typeof useGroupPanel>[0]['notify'];
}) {
  const view = useGroupPanel({
    conversationId: GROUP_ID,
    capabilities,
    ports: ports as ConversationPorts | undefined,
    canCall,
    canChangeAvatar,
    navigate,
    openPanel,
    notify: toast,
  });
  return <GroupPanel {...view} />;
}
