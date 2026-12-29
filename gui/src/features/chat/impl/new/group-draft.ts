/**
 * Decision record (DEV-UI-04 group pickers, 2026-12-12):
 * - Unsubmitted new-group drafts (title and memberIds only, never credentials) are stored per owner/session
 *   in the current browser history entry via `history.replaceState` merged with existing `history.state`,
 *   with no URL rewrite and zero web-storage access.
 * - Shared factual attribution and search helpers avoid duplicating URI parsing and query matching across
 *   `new/` and `panel/`.
 */
import { isCanonicalAgentUri, type GroupAdminApi } from '../../../chat-channels';

export interface GroupDraftScope {
  readonly actor: string;
  readonly generation: string;
}

export interface GroupNewDraft {
  readonly orgId: string | null;
  readonly title: string;
  readonly memberIds: readonly string[];
  readonly awaitingOrg?: boolean;
}

interface StoredGroupDraft extends GroupNewDraft {
  readonly version: 1;
  readonly actor: string;
  readonly generation: string;
}

const HISTORY_DRAFTS_KEY = 'mobeGroupNewDrafts';
const memoryDrafts = new WeakMap<GroupAdminApi, Map<string, StoredGroupDraft>>();

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function scopeKey(scope: GroupDraftScope | undefined, orgId: string | null): string {
  return JSON.stringify([scope?.actor ?? '', scope?.generation ?? '', orgId]);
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
  return { version: 1, actor: scope.actor, generation: scope.generation, orgId, title: raw.title, memberIds,
    awaitingOrg: orgId === null && raw.awaitingOrg === true };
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

function readHistoryDraftMap(state: Record<string, unknown>, scope: GroupDraftScope): Record<string, unknown> {
  const raw = state[HISTORY_DRAFTS_KEY];
  const map = isPlainRecord(raw) ? { ...raw } : {};
  const legacy = `${scope.actor}\0${scope.generation}`;
  const saved = parseStoredDraft(map[legacy], scope);
  if (saved) {
    map[scopeKey(scope, saved.orgId)] ??= saved;
    delete map[legacy];
  }
  return map;
}

export function readGroupDraft(
  api: GroupAdminApi | undefined,
  scope: GroupDraftScope | undefined,
  orgId: string | null,
  allowSetup: boolean,
): GroupNewDraft | null {
  const drafts = api && memoryDrafts.get(api);
  const map = scope?.actor ? readHistoryDraftMap(readHistoryState(), scope) : undefined;
  const find = (id: string | null) => {
    const key = scopeKey(scope, id);
    const cached = drafts?.get(key);
    if (cached) return cached;
    if (!scope || !map) return null;
    const stored = parseStoredDraft(map[key], scope);
    return stored?.orgId === id ? stored : null;
  };
  const own = find(orgId);
  if (own || !orgId || !allowSetup) return own;
  const setup = find(null);
  return setup?.awaitingOrg ? setup : null;
}

export function saveGroupDraft(
  api: GroupAdminApi | undefined,
  scope: GroupDraftScope | undefined,
  draft: GroupNewDraft,
  persistHistory: boolean,
  setup?: 'start' | 'finish',
): void {
  const key = scopeKey(scope, draft.orgId);
  const memberIds = sanitizeMemberIds(draft.memberIds) ?? [];
  const stored: StoredGroupDraft = {
    version: 1,
    actor: scope?.actor ?? '',
    generation: scope?.generation ?? '',
    orgId: draft.orgId,
    title: draft.title,
    memberIds,
    awaitingOrg: setup === 'start' && draft.orgId === null,
  };
  if (api) {
    const drafts = memoryDrafts.get(api) ?? new Map<string, StoredGroupDraft>();
    if (setup === 'finish') drafts.delete(scopeKey(scope, null));
    drafts.set(key, stored);
    memoryDrafts.set(api, drafts);
  }
  if (!scope?.actor) return;
  const state = readHistoryState();
  const map = readHistoryDraftMap(state, scope);
  if (!persistHistory && !(key in map)) return;
  if (setup === 'finish') delete map[scopeKey(scope, null)];
  map[key] = stored;
  writeHistoryState({ ...state, [HISTORY_DRAFTS_KEY]: map });
}

export function clearGroupDraft(
  api: GroupAdminApi | undefined,
  scope: GroupDraftScope | undefined,
  orgId: string | null,
): void {
  if (api) memoryDrafts.get(api)?.delete(scopeKey(scope, orgId));
  if (!scope?.actor) return;
  const state = readHistoryState();
  const nextMap = readHistoryDraftMap(state, scope);
  const key = scopeKey(scope, orgId);
  if (!(key in nextMap)) return;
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
