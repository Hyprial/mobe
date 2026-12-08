/**
 * Decision record (GUI rework F, 2026-12-08; interface F-interfaces.md §1, §8):
 * - A route is a page plus its own parameters; `GuiPage` is only the page name of a route. Every page of the
 *   prototype has one route; parameters are optional so `{ page: 'org' }` still means "the current org".
 * - `chat` is the default route; on a phone a chat route without a conversation is the recent-conversation list.
 *   `targetUri` opens or starts the conversation with a target (通讯录「发消息」); `focusMessageId` asks the chat
 *   page to scroll to one message. The shell only passes them on.
 * - Shell popovers split into anchored popovers and modal hosts (`org-dialog`, `logout-confirm`); the shell
 *   renders the frame, the owning route module supplies the content.
 * - The shell remembers the last chat route in memory only so 「返回对话」 can go back to it.
 * - The organisation being viewed (owner item 15) is GUI-local shell state: P3's switcher writes it, every slice
 *   reads it, nothing writes it to the daemon. null = the daemon's current organisation.
 * - A shared post is a mobe:// reference (an OrgFS path, owner item 40); `feed.shareLink` carries it as is. The
 *   shell reads no URL fragment; any page that meets such a reference navigates to the feed with it.
 */

export type ObjectPanelSubject =
  | { readonly kind: 'agent'; readonly agentId: string }
  | { readonly kind: 'group'; readonly conversationId: string }
  | { readonly kind: 'person'; readonly userId: string };

export type AvatarPageSubject =
  | { readonly kind: 'user' }
  | { readonly kind: 'agent'; readonly agentId: string | null }
  | { readonly kind: 'group'; readonly conversationId: string | null };

export type FeedFilter =
  | { readonly kind: 'tag'; readonly tag: string }
  | { readonly kind: 'conversation'; readonly conversationId: string }
  | { readonly kind: 'liked' }
  | { readonly kind: 'saved' }
  | { readonly kind: 'related' };

export type AgentEditTab = 'basics' | 'members' | 'flow' | 'run';
export type OrgTab = 'overview' | 'members' | 'sub-orgs' | 'machines' | 'topology' | 'files' | 'invites';
export type OrgManageTab = 'basics' | 'roster' | 'sub-orgs';
export type DeviceSection = 'overview' | 'provider-keys' | 'platforms' | 'diagnostics' | 'updates';
export type SettingsSection = 'profile' | 'display-name' | 'appearance' | 'language' | 'account';

export type ChatRoute = {
  readonly page: 'chat';
  readonly conversationId?: string;
  readonly targetUri?: string;
  readonly focusMessageId?: string;
};

export type GuiRoute =
  | ChatRoute
  | { readonly page: 'chat-new' }
  | { readonly page: 'group-new' }
  | { readonly page: 'contacts' }
  | { readonly page: 'agent-create' }
  | { readonly page: 'agent-edit'; readonly agentId: string; readonly tab?: AgentEditTab }
  | { readonly page: 'avatar'; readonly subject: AvatarPageSubject }
  | { readonly page: 'feed'; readonly filter?: FeedFilter; readonly postId?: string; readonly shareLink?: string }
  | { readonly page: 'notifications' }
  | { readonly page: 'device'; readonly deviceId?: string; readonly section?: DeviceSection }
  | { readonly page: 'settings'; readonly section?: SettingsSection }
  | { readonly page: 'org'; readonly orgId?: string; readonly tab?: OrgTab }
  | { readonly page: 'org-manage'; readonly orgId?: string; readonly tab?: OrgManageTab };

export type GuiPage = GuiRoute['page'];

export function pageRoute(page: GuiPage): GuiRoute {
  return { page } as GuiRoute;
}

export const GUI_PAGES: readonly GuiPage[] = [
  'chat',
  'chat-new',
  'group-new',
  'contacts',
  'agent-create',
  'agent-edit',
  'avatar',
  'feed',
  'notifications',
  'device',
  'settings',
  'org',
  'org-manage',
];

export const DEFAULT_ROUTE: GuiRoute = { page: 'chat' };

export type ShellAnchoredPopover = 'plus' | 'account' | 'notifications' | 'devices' | 'org-switcher' | 'search';
export type ShellModal = 'org-dialog' | 'logout-confirm';
export type ShellPopover = ShellAnchoredPopover | ShellModal;

export const SHELL_MODALS: readonly ShellModal[] = ['org-dialog', 'logout-confirm'];

export function isShellModal(popover: ShellPopover): popover is ShellModal {
  return (SHELL_MODALS as readonly string[]).includes(popover);
}

export interface ShellState {
  readonly popover: ShellPopover | null;
  readonly panel: ObjectPanelSubject | null;
  readonly sidebarCollapsed: boolean;
  readonly lastChat: ChatRoute | null;
  readonly currentOrgId: string | null;
}

export const INITIAL_SHELL_STATE: ShellState = {
  popover: null,
  panel: null,
  sidebarCollapsed: false,
  lastChat: null,
  currentOrgId: null,
};

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value === null || typeof value !== 'object') return value;
  return Object.keys(value)
    .filter((key) => (value as Record<string, unknown>)[key] !== undefined)
    .sort()
    .map((key) => [key, canonical((value as Record<string, unknown>)[key])]);
}

export function routeEquals(a: GuiRoute, b: GuiRoute): boolean {
  return JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));
}

export function routeOf<T extends { readonly type: string }>(action: T & GuiRoute): GuiRoute {
  const { type: _type, ...route } = action;
  return route as unknown as GuiRoute;
}

export function backToChatRoute(lastChat: ChatRoute | null): ChatRoute {
  if (!lastChat) return { page: 'chat' };
  const { focusMessageId: _focus, ...rest } = lastChat;
  return rest;
}
