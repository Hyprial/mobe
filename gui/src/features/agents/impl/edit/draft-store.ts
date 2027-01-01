/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.2, §2.1):
 * - The edit page keeps its unpublished work here, in memory, keyed by `create` or the agent id, so a trip to the
 *   avatar page or back to chat leaves the draft in place. Nothing is written to localStorage: a reload starts over.
 * - The avatar choice is not kept here; it travels through `shell.avatarDraft`, which the avatar page writes.
 * - The stored base is the cell the draft was made against, so a later read can rebase instead of overwriting.
 * - One store per daemon client: a new client (another account or home) never sees the previous client's drafts.
 */
import type { AgentEditTab } from '../../../../state/routes';
import type { AgentModelConfigureRequest } from '../api/model-binding';
import { emptyDraft, type CellDocument, type CellDraft } from './cell-draft';
import type { ModelEdits } from './model/publication';
import type { CreationResult } from '../launch/creation';

export type DraftKey = 'create' | `agent:${string}`;

export interface AgentEditDraft {
  readonly assistantTask?: { readonly kind: 'todo' | 'packing'; readonly owner: string };
  readonly base: CellDocument | null;
  readonly draft: CellDraft;
  readonly displayName: string;
  readonly pendingRename?: string;
  readonly createUnknown?: true;
  readonly modelEdits?: ModelEdits;
  readonly pendingModel?: AgentModelConfigureRequest;
  readonly overlaps?: readonly string[];
  readonly cwd: string;
  readonly baseCwd?: string;
  readonly startAfterCreate: boolean;
  readonly tab: AgentEditTab;
}

export interface AgentDraftStore {
  creation?: CreationResult;
  readonly get: (key: DraftKey) => AgentEditDraft | undefined;
  readonly set: (key: DraftKey, value: AgentEditDraft) => void;
  readonly clear: (key: DraftKey) => void;
}

/** The store key of one edit page. */
export function draftKey(agentId: string | null, owner?: string | null): DraftKey {
  if (agentId === null) return 'create';
  return owner ? `agent:${JSON.stringify([owner, agentId])}` : `agent:${agentId}`;
}

/** A fresh, empty draft store. */
export function createAgentDraftStore(): AgentDraftStore {
  const drafts = new Map<DraftKey, AgentEditDraft>();
  return {
    get: (key) => drafts.get(key),
    set: (key, value) => {
      drafts.set(key, value);
    },
    clear: (key) => {
      drafts.delete(key);
    },
  };
}

export function prepareAssistantDraft(client: object, task: 'todo' | 'packing', owner: string): boolean {
  const store = draftStoreFor(client);
  if (store.get('create')) return false;
  const packing = task === 'packing';
  store.set('create', {
    base: null, assistantTask: { kind: task, owner },
    displayName: packing ? '行李助手' : '待办助手',
    draft: { ...emptyDraft(), responsibility: packing ? '按行程和天气整理行李清单' : '整理待办并安排先后顺序' },
    cwd: '', startAfterCreate: false, tab: 'basics',
  });
  return true;
}

export function clearPendingModel(store: AgentDraftStore | undefined, key: DraftKey, request: AgentModelConfigureRequest): void {
  const saved = store?.get(key);
  if (!store || !saved || saved.pendingModel?.operationId !== request.operationId) return;
  const { pendingModel: _, ...remaining } = saved;
  store.set(key, remaining);
}

const stores = new WeakMap<object, AgentDraftStore>();

/** The draft store of one daemon client; the same client always gets the same store. */
export function draftStoreFor(client: object): AgentDraftStore {
  let store = stores.get(client);
  if (!store) {
    store = createAgentDraftStore();
    stores.set(client, store);
  }
  return store;
}
