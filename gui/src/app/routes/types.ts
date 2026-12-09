/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.3, §8.3, §8.7, §8.8):
 * - A route module is the only place a slice (P1–P5) registers pages, availability, popovers, panels, sidebar
 *   slots and its own ports. Each slice edits only its own module file; the shell never names a feature.
 * - Ports: `createPorts` runs once per connection with the same client the capabilities use, so the Contract
 *   Mock preview and the formal entry share one path. A module sees only its own ports as `ctx.ports`.
 * - Slot functions may use hooks: the shell renders each one as a component.
 * - An avatar draft keeps the uploaded image as the id `avatar.image.upload.commit` returned, never a URL or a
 *   data URL (P2-plan v2.2).
 * - `defineRouteModule` erases a module's port type once, where it is defined; the registry and the shell only
 *   hand a module back its own ports, so the erased type is never mixed between modules.
 * - A missing slot means the shell renders no entry for it; nothing is faked.
 * - `available` functions may use hooks: the shell calls every registered one on every render, in registry
 *   order, inside the shell's providers (organisation domain, account session).
 * - A popover is registered as its render function, or as `{ render, gatedBy }` when it belongs to a page of another
 *   name (P5, 2026-12-09, for P4's `devices` → `device`). It is offered only while its gate page is not hidden by
 *   `available`; without `gatedBy` the gate is the page of the same name, and a popover named like no page has none.
 * - `composition` carries what an entry injects for the old pages (legacy chat runtime, Agent seed and
 *   gateway). It shrinks as the slices replace those pages; new pages read capabilities and ports only.
 */
import type { Dispatch, ReactNode } from 'react';
import type { MethodAccess } from '../../client';
import type { GeneratedClient } from '../../client/generated';
import type { MobeLook } from '../../components/avatar';
import type { NotifyInput } from '../../components/notifications';
import type {
  ChatRoute,
  GuiPage,
  GuiRoute,
  ObjectPanelSubject,
  ShellPopover,
} from '../../state/routes';
import type { AgentMutationGateway } from '../../features/agents';
import type { LiveRuntime } from '../../pages/live';
import type { ChatPageRuntime } from '../../pages/live/LiveChatPage';
import type { AgentSeed } from '../../state/agent-selectors';
import type { AppAction, AppState, NoticeAction } from '../../state/types';
import type { GuiCapabilities } from '../capabilities';

export type RouteModuleId = 'conversations' | 'agents' | 'org' | 'device' | 'feed';

/** The action a toast may offer; the same shape on `shell.toast` and on the queued notice. */
export type ToastAction = NoticeAction;

export interface AvatarDraft {
  readonly look: MobeLook | null;
  readonly imageId: string | null;
}

export interface AvatarDraftStore {
  readonly get: (subjectKey: string) => AvatarDraft | undefined;
  readonly set: (subjectKey: string, draft: AvatarDraft) => void;
  readonly clear: (subjectKey: string) => void;
}

export interface ShellApi {
  readonly route: GuiRoute;
  readonly navigate: (route: GuiRoute) => void;
  readonly backToChat: () => void;
  readonly lastChat: ChatRoute | null;
  readonly openPanel: (subject: ObjectPanelSubject | null) => void;
  readonly openPopover: (popover: ShellPopover) => void;
  readonly closePopover: () => void;
  /** The popover or modal now open, read-only: a trigger reads it for `aria-expanded`. */
  readonly popover: ShellPopover | null;
  readonly compact: boolean;
  readonly notify: (input: NotifyInput) => void;
  readonly toast: (message: string, action?: ToastAction) => void;
  readonly avatarDraft: AvatarDraftStore;
  readonly currentOrgId: string | null;
  readonly setCurrentOrgId: (orgId: string | null) => void;
  readonly beginTransition?: () => void;
}

export interface PortInput {
  readonly client: GeneratedClient;
  readonly methodAccess: MethodAccess;
}

export interface AvailabilityContext<Ports = unknown> {
  readonly capabilities: GuiCapabilities;
  readonly ports: Ports | undefined;
  readonly authenticated: boolean;
  readonly canCall: (method: string) => boolean;
  readonly composition: CompositionInputs;
}

export interface RouteContext<Ports = unknown> {
  readonly shell: ShellApi;
  readonly capabilities: GuiCapabilities;
  readonly ports: Ports | undefined;
  readonly canCall: (method: string) => boolean;
  readonly authenticated: boolean;
  readonly state: AppState;
  readonly dispatch: Dispatch<AppAction>;
  readonly composition: CompositionInputs;
}

export type PageRenderers<Ports> = Partial<{
  readonly [P in GuiPage]: (ctx: RouteContext<Ports> & { readonly route: Extract<GuiRoute, { page: P }> }) => ReactNode;
}>;

export interface SidebarSlots<Ports> {
  readonly mobeCard?: (ctx: RouteContext<Ports>) => ReactNode;
  readonly recents?: (ctx: RouteContext<Ports>) => ReactNode;
  readonly orgPill?: (ctx: RouteContext<Ports>) => ReactNode;
  readonly accountOrgLine?: (ctx: RouteContext<Ports>) => string | null;
  readonly accountIdentity?: (ctx: RouteContext<Ports>) => {
    readonly name: string;
    readonly image?: string | null;
    readonly look?: MobeLook | null;
  } | null;
  readonly notificationsUnread?: (ctx: RouteContext<Ports>) => number | boolean;
  readonly feedUnread?: (ctx: RouteContext<Ports>) => number | boolean;
  readonly deviceLabel?: (ctx: RouteContext<Ports>) => string | null;
}

export type SidebarSlotName = keyof SidebarSlots<unknown>;

export type PopoverRender<Ports> = (ctx: RouteContext<Ports>) => ReactNode;

export interface PopoverRegistration<Ports> {
  readonly render: PopoverRender<Ports>;
  readonly gatedBy?: GuiPage;
}

export type PopoverSlot<Ports> = PopoverRender<Ports> | PopoverRegistration<Ports>;

/** The render function of a popover slot, whichever form it was registered in. */
export function popoverRender<Ports>(slot: PopoverSlot<Ports>): PopoverRender<Ports> {
  return typeof slot === 'function' ? slot : slot.render;
}

export interface RouteModule<Ports = unknown> {
  readonly id: RouteModuleId;
  readonly createPorts?: (input: PortInput) => Ports;
  readonly pages: PageRenderers<Ports>;
  readonly available?: Partial<Record<GuiPage, (ctx: AvailabilityContext<Ports>) => boolean>>;
  readonly popovers?: Partial<Record<ShellPopover, PopoverSlot<Ports>>>;
  readonly panels?: Partial<Record<ObjectPanelSubject['kind'], (ctx: RouteContext<Ports> & { readonly subject: ObjectPanelSubject }) => ReactNode>>;
  readonly objectOrgPill?: (ctx: RouteContext<Ports> & { readonly subject: ObjectPanelSubject }) => ReactNode;
  readonly sidebar?: SidebarSlots<Ports>;
}

export type RoutePorts = Partial<Record<RouteModuleId, unknown>>;

export function defineRouteModule<Ports>(module: RouteModule<Ports>): RouteModule {
  return module as unknown as RouteModule;
}

export interface LegacyChatInputs {
  readonly connected: boolean;
  readonly live?: LiveRuntime | null;
  readonly chatContract?: ChatPageRuntime | null;
}

export interface CompositionInputs {
  readonly chat: LegacyChatInputs;
  readonly agentSeed?: AgentSeed;
  readonly agentGateway?: AgentMutationGateway;
}
