/**
 * Decision record (GUI deep modules C2, 2026-11-08): fixture state construction
 * moved to `dev/fixtures/fixture-state.ts`; this module keeps only formal
 * state. `confirm-logout` resets to the formal empty state; development
 * compositions install the dev fixture reducer wrapper to keep the historical
 * fixture reset.
 * Decision record (GUI rework F-d1, 2026-12-08): the start page, the first-run
 * wizard and their reducer state and actions are deleted; `chat` is the default
 * page and a signed-out visitor is handled by the shell's login-required page.
 * Decision record (GUI rework F, 2026-12-08): a route is a page plus its parameters and lives in
 * `state/routes.ts`. `navigate` carries the whole route; the shell state (open popover, object panel,
 * sidebar width, last chat route, organisation being viewed) is reducer state too, reset on logout.
 * A target-selection action opens the chat route of that target so `page` and `route` never disagree.
 * Decision record (GUI rework F, critic-486, 2026-12-09): an action that opens a conversation records the whole
 * chat route, with its new target, so the remembered route and the page agree after the conversation is replaced
 * (M5). A change of session identity keeps the account-bound data and resets the shell state: open popover,
 * object panel, last chat route and the organisation being viewed (m4).
 * Decision record (GUI rework P1, 2026-12-09, coordinator approval): `open-agent-chat` (开始对话) names its target
 * as the route's `targetUri`, not as `conversationId`, which is reserved for a conversation (`c.` / `g.` id). The
 * chat page resolves the target and moves the route to the conversation's document id once one is known.
 * `open-chat` (通讯录 and organisation members) does the same (coordinator ruling 2026-12-09: `conversationId`
 * holds conversation ids only).
 * Decision record (GUI rework P1 layer G, 2026-12-09): `select-target` (dispatched only by the deleted fixture chat
 * page) and `open-chat-draft` (dispatched by nothing) are removed with the old chat paths. The remaining fixture
 * chat actions that no product code dispatches any more are listed in the P1 report and are not removed here.
 * Decision record (#2241, 2026-12-23): opening another conversation closes the object panel in the same update, so
 * its buttons never act on the conversation just left. `move-chat` is the chat page moving within the conversation
 * already open (its address resolved to a document, another tab of the same Agent) and keeps the panel.
 * Decision record (WP1 product composition, 2026-11-09): `applyStateSeed`
 * overlays a composition-supplied presentation seed onto the reducer state;
 * only seed keys that are present replace reducer values, so the reducer keeps
 * authority over everything the composition did not inject.
 * Historical baselines supply their own chat lists; empty product/journey
 * states track explicitly opened targets separately from the Agent directory.
 * Decision record (artifact-neutral composition inputs, 2026-11-10): the
 * baseline type is named `StateBaseline`; the product composition interface
 * carries no fixture/mock vocabulary, so the release bundle cannot leak
 * mock-composition identifiers (production copy gate scans dist content).
 */
import { upsertMessage, type ConversationMessage } from './gui-view-model';
import type { ChatRoute, GuiRoute, ShellState } from './routes';
import type {
  NoticeItem,
  AppAction,
  AppState,
  ChatSeed,
  StateSeed,
  TargetChatState,
} from './types';
import { isChatTarget } from './types';
import { DEFAULT_ROUTE, INITIAL_SHELL_STATE } from './routes';

export function applyStateSeed(state: AppState, seed: StateSeed | undefined): AppState {
  if (!seed) {
    return state;
  }
  return {
    ...state,
    ...(seed.targets ? { targets: seed.targets } : {}),
    ...(seed.connections ? { connections: seed.connections } : {}),
    ...(seed.threads ? { threads: seed.threads } : {}),
  };
}

let noticeSeq = 0;

function nextNoticeId(): number {
  noticeSeq += 1;
  return noticeSeq;
}
export const LOGOUT_NOTICE = '已清空当前会话。账号登出暂不可用。';

function getTargetChat(
  state: AppState,
  targetId: string,
): TargetChatState {
  return (
    state.targetChat[targetId] ?? {
      selectedMessageId: null,
      focusIntent: null,
    }
  );
}

function isSelectableMessage(
  state: AppState,
  targetId: string,
  messageId: string,
): boolean {
  if (messageId.startsWith('local-')) {
    return false;
  }
  if (!state.targets.some((target) => target.id === targetId)) {
    return false;
  }
  return (state.threads[targetId] ?? []).some(
    (message) => message.id === messageId,
  );
}

/** Two notices that read the same are shown once, as the newer one. An action the older one offered is kept. */
function withNotice(notices: AppState['notices'], next: NoticeItem): NoticeItem[] {
  const same = notices.filter((item) => item.text === next.text && item.tone === next.tone);
  const action = next.action ?? same.find((item) => item.action)?.action;
  return [...notices.filter((item) => !same.includes(item)), action ? { ...next, action } : next].slice(-4);
}

export function createEmptyState(notice: string | null = null): AppState {
  return {
    page: 'chat',
    targets: [],
    connections: [],
    threads: {},
    activeTargetId: '',
    drafts: {},
    targetChat: {},
    openedChatTargetIds: [],
    infoCollapsed: false,
    chatSendMode: 'unavailable',
    chatReplyText: '',
    messageSeq: 1,
    lastChatTargetId: null,
    chatIntentTargetId: null,
    selectedAgentId: null,
    agentPanel: { kind: 'list' },
    agentQuery: '',
    agentFilter: 'all',
    accountMenuOpen: false,
    logoutDialogOpen: false,
    notice,
    notices: [],
    navigationInstance: 0,
  };
}

export type StateBaseline = Pick<AppState, 'targets' | 'connections' | 'threads'>;

export function createStateFromBaseline(
  baseline: StateBaseline,
  chatSeed: ChatSeed = {},
): AppState {
  const seedThreads = chatSeed.threads ?? {};
  const agents = chatSeed.targets ?? baseline.targets;
  if (agents.length === 0) throw new RangeError('Chat seed targets must be nonempty.');
  const targetIds = new Set(agents.map((agent) => agent.id));
  const threads: Record<string, readonly ConversationMessage[]> = {};
  for (const targetId of targetIds) {
    const seeded = seedThreads[targetId];
    threads[targetId] = seeded
      ? seeded.map((message) => ({ ...message }))
      : (baseline.threads[targetId] ?? []).map((message) => ({ ...message }));
  }
  return {
    ...createEmptyState(),
    openedChatTargetIds: undefined,
    targets: agents.map((agent) => ({
      ...agent,
      availability: agent.id === chatSeed.availableTargetId ? 'available' : agent.availability,
      capabilities: [...agent.capabilities],
    })),
    connections: baseline.connections.map((connection) => ({ ...connection })),
    threads,
    activeTargetId: targetIds.has(chatSeed.activeTargetId ?? 'agent-squire')
      ? (chatSeed.activeTargetId ?? 'agent-squire')
      : agents[0].id,
    chatSendMode: chatSeed.sendMode ?? 'unavailable',
    chatReplyText: chatSeed.replyText ?? '',
  };
}

function withRoute(state: AppState, route: GuiRoute, shell: Partial<ShellState> = {}): AppState {
  return {
    ...state,
    navigationInstance: (state.navigationInstance ?? 0) + 1,
    page: route.page,
    route,
    shell: {
      ...(state.shell ?? INITIAL_SHELL_STATE),
      popover: null,
      returnToGroupForm: (route.page === 'org' || route.page === 'org-manage')
        && (state.page === 'group-new' || state.shell?.returnToGroupForm === true),
      ...shell,
      ...(state.page === 'chat' && route.page !== 'chat' ? { panel: null } : {}),
    },
    accountMenuOpen: false,
    notice: null,
  };
}

function chatRoute(state: AppState, route: ChatRoute): AppState {
  const last = state.shell?.lastChat;
  const same = last != null && last.conversationId === route.conversationId
    && last.targetUri === route.targetUri && last.draftId === route.draftId;
  return withRoute(state, route, { lastChat: route, ...(same ? {} : { panel: null }) });
}

function targetChatRoute(state: AppState, targetUri: string): Pick<AppState, 'page' | 'route' | 'shell'> {
  return chatRoute(state, { page: 'chat', targetUri });
}

function contactsRoute(state: AppState, tab: 'detail' | 'create'): Pick<AppState, 'page' | 'route' | 'shell'> {
  return withRoute(state, { page: tab === 'create' ? 'agent-create' : 'contacts' }, { panel: tab === 'create' ? null : state.shell?.panel });
}

export function appReducer(state: AppState, action: AppAction): AppState {
  switch (action.type) {
    case 'navigate': {
      const { type: _type, ...route } = action;
      return route.page === 'chat' ? chatRoute(state, route) : withRoute(state, route);
    }

    case 'move-chat':
      return withRoute(state, action.route, { lastChat: action.route });

    case 'shell-popover':
      return { ...state, shell: { ...(state.shell ?? INITIAL_SHELL_STATE), popover: action.popover } };

    case 'shell-panel':
      return { ...state, shell: { ...(state.shell ?? INITIAL_SHELL_STATE), panel: action.subject } };

    case 'shell-sidebar-collapsed':
      return {
        ...state,
        shell: { ...(state.shell ?? INITIAL_SHELL_STATE), sidebarCollapsed: action.collapsed },
      };

    case 'shell-current-org': {
      const shell = state.shell ?? INITIAL_SHELL_STATE;
      if (shell.currentOrgId === action.orgId && !action.scopeChanged) return state;
      return {
        ...state,
        ...(state.page === 'chat' ? { route: { page: 'chat' } as const } : {}),
        activeTargetId: '',
        lastChatTargetId: null,
        chatIntentTargetId: null,
        shell: {
          ...shell,
          currentOrgId: action.orgId,
          lastChat: null,
          panel: null,
          popover: shell.popover === 'org-switcher' || shell.popover === 'search' ? null : shell.popover,
        },
      };
    }

    case 'open-chat': {
      const target = state.targets.find(
        (candidate) => candidate.id === action.targetId,
      );
      if (!target) {
        return state;
      }
      return {
        ...state,
        ...targetChatRoute(state, target.id),
        chatIntentTargetId: null,
        activeTargetId: target.id,
        lastChatTargetId: target.id,
        accountMenuOpen: false,
        notice: null,
      };
    }

    case 'open-agent-chat':
      return {
        ...state,
        ...targetChatRoute(state, action.targetId),
        chatIntentTargetId: action.targetId,
        openedChatTargetIds: [...new Set([...(state.openedChatTargetIds ?? []), action.targetId])],
        activeTargetId: action.targetId,
        lastChatTargetId: action.targetId,
        accountMenuOpen: false,
        notice: null,
      };

    case 'agent-deleted':
      return {
        ...state,
        targets: state.targets.filter(target => target.id !== action.targetId),
        openedChatTargetIds: state.openedChatTargetIds?.filter(id => id !== action.targetId),
        activeTargetId: state.activeTargetId === action.targetId ? '' : state.activeTargetId,
        lastChatTargetId: state.lastChatTargetId === action.targetId ? null : state.lastChatTargetId,
        chatIntentTargetId: state.chatIntentTargetId === action.targetId ? null : state.chatIntentTargetId,
      };

    case 'clear-chat-intent':
      return state.chatIntentTargetId === null
        ? state
        : { ...state, chatIntentTargetId: null };

    case 'open-agent': {
      const target = state.targets.find(
        (candidate) => candidate.id === action.agentId,
      );
      if (!target) {
        return state;
      }
      return {
        ...state,
        ...contactsRoute(state, 'detail'),
        selectedAgentId: target.id,
        agentPanel: { kind: 'detail', agentId: target.id },
        agentQuery: '',
        agentFilter: 'all',
        accountMenuOpen: false,
        notice: null,
      };
    }

    case 'open-agent-detail':
      return {
        ...state,
        ...contactsRoute(state, 'detail'),
        agentPanel: { kind: 'detail', agentId: action.agentId },
        accountMenuOpen: false,
        notice: null,
      };

    case 'open-agent-create':
      return {
        ...state,
        ...contactsRoute(state, 'detail'),
        selectedAgentId: null,
        agentPanel: { kind: 'create' },
        agentQuery: '',
        agentFilter: 'all',
        accountMenuOpen: false,
        notice: null,
      };

    case 'close-agent-panel':
      return {
        ...state,
        agentPanel: { kind: 'list' },
        selectedAgentId: null,
      };

    case 'set-draft': {
      const targetId = action.targetId ?? state.activeTargetId;
      if (!state.targets.some((target) => target.id === targetId)) {
        return state;
      }
      return {
        ...state,
        drafts: {
          ...state.drafts,
          [targetId]: action.value,
        },
      };
    }

    case 'chat-send': {
      const target = state.targets.find(
        (candidate) => candidate.id === action.targetId,
      );
      const text = action.text.trim();
      if (!target || !text || !isChatTarget(target)) {
        return state;
      }
      const existing = state.threads[target.id] ?? [];
      if (existing.some((message) => message.delivery === 'pending')) {
        return state;
      }

      const message: ConversationMessage = {
        id: `local-${target.id}-${state.messageSeq}`,
        targetId: target.id,
        author: 'user',
        text,
        delivery: 'pending',
      };

      return {
        ...state,
        messageSeq: state.messageSeq + 1,
        drafts: {
          ...state.drafts,
          [target.id]: '',
        },
        threads: {
          ...state.threads,
          [target.id]: upsertMessage(existing, message),
        },
        lastChatTargetId: target.id,
        notice: null,
      };
    }

    case 'chat-resolve': {
      const thread = state.threads[action.targetId] ?? [];
      const pending = thread.find(
        (message) =>
          message.id === action.messageId && message.delivery === 'pending',
      );
      if (!pending) {
        return state;
      }

      if (action.outcome === 'failed') {
        const currentDraft = state.drafts[action.targetId] ?? '';
        return {
          ...state,
          drafts: {
            ...state.drafts,
            [action.targetId]: currentDraft || pending.text,
          },
          threads: {
            ...state.threads,
            [action.targetId]: upsertMessage(thread, {
              ...pending,
              delivery: 'failed',
            }),
          },
        };
      }

      if (!state.chatReplyText) {
        return {
          ...state,
          threads: {
            ...state.threads,
            [action.targetId]: upsertMessage(thread, {
              ...pending,
              delivery: 'failed',
            }),
          },
        };
      }

      const sent = upsertMessage(thread, { ...pending, delivery: 'sent' });
      const reply: ConversationMessage = {
        id: `local-${action.targetId}-reply-${state.messageSeq}`,
        targetId: action.targetId,
        author: 'assistant',
        text: state.chatReplyText,
        delivery: 'sent',
      };

      return {
        ...state,
        messageSeq: state.messageSeq + 1,
        threads: {
          ...state.threads,
          [action.targetId]: upsertMessage(sent, reply),
        },
      };
    }

    case 'chat-retry': {
      const thread = state.threads[action.targetId] ?? [];
      const failed = thread.find(
        (message) =>
          message.id === action.messageId && message.delivery === 'failed',
      );
      if (!failed) {
        return state;
      }
      const draft = (state.drafts[action.targetId] ?? '').trim();
      return {
        ...state,
        drafts: {
          ...state.drafts,
          [action.targetId]: '',
        },
        threads: {
          ...state.threads,
          [action.targetId]: upsertMessage(thread, {
            ...failed,
            text: draft || failed.text,
            delivery: 'pending',
          }),
        },
      };
    }

    case 'select-message': {
      if (
        !isSelectableMessage(state, action.targetId, action.messageId)
      ) {
        return state;
      }
      const current = getTargetChat(state, action.targetId);
      return {
        ...state,
        targetChat: {
          ...state.targetChat,
          [action.targetId]: {
            ...current,
            selectedMessageId: action.messageId,
          },
        },
      };
    }

    case 'set-focus-intent': {
      if (!state.targets.some((target) => target.id === action.targetId)) {
        return state;
      }
      if (
        action.intent.kind === 'message' &&
        !isSelectableMessage(
          state,
          action.targetId,
          action.intent.messageId,
        )
      ) {
        return state;
      }
      const current = getTargetChat(state, action.targetId);
      return {
        ...state,
        targetChat: {
          ...state.targetChat,
          [action.targetId]: {
            ...current,
            focusIntent: action.intent,
          },
        },
      };
    }

    case 'clear-focus-intent': {
      if (!state.targets.some((target) => target.id === action.targetId)) {
        return state;
      }
      const current = getTargetChat(state, action.targetId);
      return {
        ...state,
        targetChat: {
          ...state.targetChat,
          [action.targetId]: {
            ...current,
            focusIntent: null,
          },
        },
      };
    }

    case 'set-info-collapsed':
      return { ...state, infoCollapsed: action.collapsed };

    case 'set-agent-query':
      return { ...state, agentQuery: action.value };

    case 'set-agent-filter':
      return { ...state, agentFilter: action.filter };

    case 'clear-agent-filters':
      return { ...state, agentQuery: '', agentFilter: 'all' };

    case 'toggle-account-menu':
      return { ...state, accountMenuOpen: action.open };

    case 'request-logout':
      return {
        ...state,
        accountMenuOpen: false,
        logoutDialogOpen: true,
      };

    case 'cancel-logout':
      return { ...state, logoutDialogOpen: false };

    case 'confirm-logout': {
      const fresh = createEmptyState(LOGOUT_NOTICE);
      return {
        ...fresh,
        notices: [
          { id: nextNoticeId(), tone: 'info' as const, text: LOGOUT_NOTICE },
        ],
      };
    }

    case 'set-notice':
      return {
        ...state,
        notice: action.text,
        notices: withNotice(state.notices, { id: nextNoticeId(), tone: 'info', text: action.text }),
      };

    case 'push-notice':
      return {
        ...state,
        notices: withNotice(state.notices, {
          id: nextNoticeId(), tone: action.tone, text: action.text, source: action.source, autoDismiss: action.autoDismiss, action: action.action,
        }),
      };

    case 'dismiss-notice':
      return {
        ...state,
        notices: state.notices.filter((item) => item.id !== action.id),
      };

    case 'session-identity': {
      const previous = state.sessionIdentity;
      const next = action.identity;
      if (previous === next) return state;
      const changed = previous !== undefined && previous !== null
        && (next === null || (next !== '' && previous !== '' && next !== previous));
      const sessionIdentity = next === '' && previous ? previous : next;
      if (changed && next === null) {
        return { ...withRoute(state, DEFAULT_ROUTE, INITIAL_SHELL_STATE), sessionIdentity, notices: [] };
      }
      return changed
        ? {
          ...state,
          sessionIdentity,
          navigationInstance: (state.navigationInstance ?? 0) + 1,
          notices: [],
          shell: INITIAL_SHELL_STATE,
        }
        : { ...state, sessionIdentity };
    }

    case 'clear-notice':
      return { ...state, notice: null, notices: [] };
  }
}
