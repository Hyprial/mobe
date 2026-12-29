/**
 * Decision record (DEV-UI-04 group pickers, 2026-12-12):
 * - Unsubmitted new-group drafts (title and memberIds only, never credentials) are stored per owner/session
 *   in the current browser history entry via `history.replaceState` merged with existing `history.state`,
 *   with no URL rewrite and zero web-storage access.
 * - An in-memory `WeakMap<GroupAdminApi, StoredGroupDraft>` preserves drafts across in-app navigation within
 *   the same connection while keeping independent test connections isolated.
 * - Shared factual attribution and search helpers avoid duplicating URI parsing and query matching across
 *   `new/` and `panel/`.
 */
import { isCanonicalAgentUri, type GroupAdminApi } from '../../../chat-channels';

export interface GroupDraftScope {
  readonly actor: string;
  readonly generation: string;
}

export interface GroupNewDraft {
  readonly orgId?: string | null;
  readonly title: string;
  readonly memberIds: readonly string[];
}

interface StoredGroupDraft extends GroupNewDraft {
  readonly version: 1;
  readonly actor: string;
  readonly generation: string;
}

const HISTORY_DRAFTS_KEY = 'mobeGroupNewDrafts';
const memoryDrafts = new WeakMap<GroupAdminApi, StoredGroupDraft>();

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function scopeKey(scope: GroupDraftScope): string {
  return `${scope.actor}\0${scope.generation}`;
}

function sanitizeMemberIds(value: unknown): readonly string[] | null {
  if (!Array.isArray(value)) return null;
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const item of value) {
    if (typeof item !== 'string' || item.length === 0 || seen.has(item)) continue;
    seen.add(item);
    ids.push(item);
  }
  return ids;
}

function parseStoredDraft(raw: unknown, scope: GroupDraftScope): StoredGroupDraft | null {
  if (!isPlainRecord(raw)) return null;
  if (raw.version !== 1 || raw.actor !== scope.actor || raw.generation !== scope.generation) return null;
  if (typeof raw.title !== 'string') return null;
  const memberIds = sanitizeMemberIds(raw.memberIds);
  if (memberIds === null) return null;
  const orgId = typeof raw.orgId === 'string' ? raw.orgId : null;
  return { version: 1, actor: scope.actor, generation: scope.generation, orgId, title: raw.title, memberIds };
}

function readHistoryState(): Record<string, unknown> {
  try {
    const current = globalThis.history?.state;
    return isPlainRecord(current) ? { ...current } : {};
  } catch {
    return {};
  }
}

function writeHistoryState(next: Record<string, unknown>): void {
  try {
    globalThis.history?.replaceState(next, '');
  } catch {
    return;
  }
}

function readHistoryDraftMap(): Record<string, unknown> {
  const state = readHistoryState();
  const map = state[HISTORY_DRAFTS_KEY];
  return isPlainRecord(map) ? { ...map } : {};
}

export function readGroupDraft(
  api: GroupAdminApi | undefined,
  scope: GroupDraftScope | undefined,
): { readonly draft: GroupNewDraft; readonly fromHistory: boolean } | null {
  if (api) {
    const cached = memoryDrafts.get(api);
    if (cached && (!scope || (cached.actor === scope.actor && cached.generation === scope.generation))) {
      return { draft: { title: cached.title, memberIds: cached.memberIds, orgId: cached.orgId }, fromHistory: false };
    }
  }
  if (!scope?.actor) return null;
  const map = readHistoryDraftMap();
  const parsed = parseStoredDraft(map[scopeKey(scope)], scope);
  if (!parsed) return null;
  return { draft: { title: parsed.title, memberIds: parsed.memberIds, orgId: parsed.orgId }, fromHistory: true };
}

export function saveGroupDraft(
  api: GroupAdminApi | undefined,
  scope: GroupDraftScope | undefined,
  draft: GroupNewDraft,
  persistHistory: boolean,
): void {
  const memberIds = sanitizeMemberIds(draft.memberIds) ?? [];
  const stored: StoredGroupDraft = {
    version: 1,
    actor: scope?.actor ?? '',
    generation: scope?.generation ?? '',
    orgId: draft.orgId,
    title: draft.title,
    memberIds,
  };
  if (api) memoryDrafts.set(api, stored);
  if (!persistHistory || !scope?.actor) return;
  const state = readHistoryState();
  const map = readHistoryDraftMap();
  map[scopeKey(scope)] = stored;
  writeHistoryState({ ...state, [HISTORY_DRAFTS_KEY]: map });
}

export function clearGroupDraft(
  api: GroupAdminApi | undefined,
  scope: GroupDraftScope | undefined,
  orgId?: string | null,
): void {
  const cached = api && memoryDrafts.get(api);
  if (api && cached && cached.actor === (scope?.actor ?? '') && cached.generation === (scope?.generation ?? '')
    && (orgId === undefined || cached.orgId === orgId)) memoryDrafts.delete(api);
  if (!scope?.actor) return;
  const state = readHistoryState();
  const rawMap = state[HISTORY_DRAFTS_KEY];
  if (!isPlainRecord(rawMap)) return;
  const key = scopeKey(scope);
  if (!(key in rawMap)) return;
  if (orgId !== undefined && parseStoredDraft(rawMap[key], scope)?.orgId !== orgId) return;
  const nextMap = { ...rawMap };
  delete nextMap[key];
  const nextState = { ...state };
  if (Object.keys(nextMap).length === 0) {
    delete nextState[HISTORY_DRAFTS_KEY];
  } else {
    nextState[HISTORY_DRAFTS_KEY] = nextMap;
  }
  writeHistoryState(nextState);
}

export function revalidateDraftMembers(
  memberIds: readonly string[],
  eligibleIds: ReadonlySet<string>,
): readonly string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const id of memberIds) {
    if (!eligibleIds.has(id) || seen.has(id)) continue;
    seen.add(id);
    out.push(id);
  }
  return out;
}

export function parseAgentUriAttribution(uri: string | null | undefined): {
  readonly owner: string | null;
  readonly device: string | null;
} {
  if (!uri || !isCanonicalAgentUri(uri)) return { owner: null, device: null };
  const parts = uri.split(':');
  return { owner: parts[1] || null, device: parts[2] || null };
}

export function formatAgentAttribution(
  ownerLabel: string | null | undefined,
  deviceLabel: string | null | undefined,
): string | null {
  const parts: string[] = [];
  if (ownerLabel) parts.push(`${ownerLabel} 的 Agent`);
  if (deviceLabel) parts.push(`设备 ${deviceLabel}`);
  return parts.length > 0 ? parts.join(' · ') : null;
}

export function matchesMemberQuery(
  query: string,
  fields: readonly (string | null | undefined)[],
): boolean {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return true;
  return fields.some((field) => typeof field === 'string' && field.toLocaleLowerCase().includes(needle));
}
