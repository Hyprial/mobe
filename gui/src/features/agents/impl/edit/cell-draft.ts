/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §1.2, §1.3, §2.4, §3.3-C3):
 * - The draft is the editable part of one cell document: members, `cell.members` data, `cell.entry`,
 *   `cell.connections` and the `responsibility` parameter. Every other parameter is carried untouched.
 * - `agent.cell.update` replaces `params` as a whole, so the update always carries the base map with only the
 *   keys the draft changed rewritten; a key the draft did not change keeps its exact base value, including data
 *   the GUI cannot read (a malformed connection is kept in place as opaque).
 * - Member data keeps every field it had (`kind`, `model`, `adapter`, `allow`, `deny`, unknown fields).
 * - An adapter member's route lives on the `user` connections that push to it (the daemon has no member route);
 *   setting it rewrites those connections, as the prototype does.
 * - Removing a member removes the connections it ends and, when it was the entry, moves the entry to the first
 *   remaining harness member while two or more remain (one remaining harness is the entry by default).
 * - No structural judgement: the daemon's parser decides what is valid and the GUI shows its refusal.
 * - `rebaseDraft` replays what the draft changed relative to the old base onto a newer base. Where both sides
 *   changed the same thing the draft wins and the overlap is reported for the review page.
 */
import type { AgentCellGetResult, AgentCellUpdateParams } from '../../../../client/generated/types';

export type CellDocument = AgentCellGetResult['cell'];
export type MemberData = Readonly<Record<string, unknown>>;

export const HARNESS_ROLE = 'harness';
export const ADAPTER_ROLE = 'adapter';
export const RESPONSIBILITY_PARAM = 'responsibility';

export interface MemberDraft {
  readonly ref: string;
  readonly role: string;
  readonly data: MemberData | null;
}

export interface ConnectionDraft {
  readonly from: string;
  readonly on: readonly string[];
  readonly to: string;
  readonly route: string | null;
  readonly extra: Readonly<Record<string, unknown>>;
}

export type ConnectionItem =
  | ({ readonly kind: 'edge' } & ConnectionDraft)
  | { readonly kind: 'opaque'; readonly raw: unknown; readonly whole?: true };

export interface CellDraft {
  readonly members: readonly MemberDraft[];
  readonly entry: string | null;
  readonly connections: readonly ConnectionItem[] | null;
  readonly responsibility: string | null;
}

export interface RebaseResult {
  readonly draft: CellDraft;
  readonly overlaps: readonly string[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (isRecord(value)) {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join(',')}}`;
  }
  return JSON.stringify(value) ?? 'undefined';
}

/** Deep equality on JSON-shaped values, ignoring key order. */
export function sameValue(a: unknown, b: unknown): boolean {
  return canonical(a) === canonical(b);
}

function labelsOf(value: unknown): readonly string[] | null {
  if (typeof value === 'string') return value ? [value] : null;
  if (Array.isArray(value) && value.length > 0 && value.every((label) => typeof label === 'string' && label)) {
    return value as string[];
  }
  return null;
}

function connectionOf(raw: unknown): ConnectionItem {
  if (!isRecord(raw)) return { kind: 'opaque', raw };
  const { from, to, on, route, ...extra } = raw;
  const labels = labelsOf(on);
  if (typeof from !== 'string' || typeof to !== 'string' || !labels || (route != null && typeof route !== 'string')) {
    return { kind: 'opaque', raw };
  }
  return { kind: 'edge', from, to, on: labels, route: typeof route === 'string' ? route : null, extra };
}

function connectionRaw(item: ConnectionItem): unknown {
  if (item.kind === 'opaque') return item.raw;
  const on = item.on.length === 1 ? item.on[0] : [...item.on];
  return { ...item.extra, from: item.from, on, to: item.to, ...(item.route === null ? {} : { route: item.route }) };
}

/** The draft for one cell document as `agent.cell.get` returned it. */
export function draftFromCell(cell: CellDocument): CellDraft {
  const data = isRecord(cell.params['cell.members']) ? cell.params['cell.members'] : {};
  const rawConnections = cell.params['cell.connections'];
  const entry = cell.params['cell.entry'];
  const responsibility = cell.params[RESPONSIBILITY_PARAM];
  return {
    members: cell.members.map(({ ref, role }) => ({
      ref,
      role,
      data: isRecord(data[ref]) ? (data[ref] as MemberData) : null,
    })),
    entry: typeof entry === 'string' ? entry : null,
    connections: rawConnections === undefined
      ? null
      : Array.isArray(rawConnections) ? rawConnections.map(connectionOf) : [{ kind: 'opaque', raw: rawConnections, whole: true }],
    responsibility: typeof responsibility === 'string' ? responsibility : null,
  };
}

/** An empty draft for an agent that does not exist yet. */
export function emptyDraft(): CellDraft {
  return { members: [], entry: null, connections: null, responsibility: null };
}

function membersMap(members: readonly MemberDraft[]): Record<string, MemberData> {
  return Object.fromEntries(members.flatMap((member) => (member.data ? [[member.ref, member.data]] : [])));
}

function serializeConnections(items: readonly ConnectionItem[] | null): unknown {
  if (items === null) return undefined;
  const [first] = items;
  if (items.length === 1 && first!.kind === 'opaque' && first!.whole) return first!.raw;
  return items.map(connectionRaw);
}

function setOrDelete(params: Record<string, unknown>, key: string, value: unknown): void {
  if (value === undefined || value === null) delete params[key];
  else params[key] = value;
}

/** The complete `agent.cell.update` request for a draft over its base document. */
export function cellUpdateParams(name: string, base: CellDocument, draft: CellDraft): AgentCellUpdateParams & Pick<CellDocument, 'members' | 'params'> {
  const before = draftFromCell(base);
  const params: CellDocument['params'] = { ...base.params };
  if (!sameValue(before.members.map((m) => [m.ref, m.data]), draft.members.map((m) => [m.ref, m.data]))) {
    const map = membersMap(draft.members);
    setOrDelete(params, 'cell.members', Object.keys(map).length > 0 || 'cell.members' in base.params ? map : undefined);
  }
  if (draft.entry !== before.entry) setOrDelete(params, 'cell.entry', draft.entry);
  if (!sameValue(before.connections, draft.connections)) {
    setOrDelete(params, 'cell.connections', serializeConnections(draft.connections));
  }
  if (draft.responsibility !== before.responsibility) setOrDelete(params, RESPONSIBILITY_PARAM, draft.responsibility);
  return {
    name,
    expectedRevision: base.revision,
    members: draft.members.map(({ ref, role }) => ({ ref, role })),
    params,
  };
}

/** True when the draft would write nothing new over its base. */
export function draftUnchanged(base: CellDocument | null, draft: CellDraft): boolean {
  return sameValue(base ? draftFromCell(base) : emptyDraft(), draft);
}

export function harnessRefs(draft: CellDraft): readonly string[] {
  return draft.members.filter((member) => member.role === HARNESS_ROLE).map((member) => member.ref);
}

/** The entry the daemon would use: a valid explicit entry, else the only harness member. */
export function effectiveEntry(draft: CellDraft): string | null {
  const harness = harnessRefs(draft);
  if (draft.entry !== null && harness.includes(draft.entry)) return draft.entry;
  return harness.length === 1 ? harness[0]! : null;
}

/** The daemon keys a member start by program and member name on the whole device, so default names must differ. */
export function harnessStem(): string {
  return `harness-${Math.random().toString(36).slice(2, 6).padEnd(4, '0')}`;
}

/** A member ref not used yet, from a preferred stem. */
export function uniqueRef(draft: CellDraft, stem: string): string {
  const base = stem.trim() || 'member';
  const taken = new Set(draft.members.map((member) => member.ref));
  if (!taken.has(base)) return base;
  for (let index = 2; ; index += 1) {
    if (!taken.has(`${base}-${index}`)) return `${base}-${index}`;
  }
}

export function edges(draft: CellDraft): readonly ConnectionDraft[] {
  return (draft.connections ?? []).flatMap((item) => (item.kind === 'edge' ? [item] : []));
}

export function addMember(draft: CellDraft, member: MemberDraft): CellDraft {
  return { ...draft, members: [...draft.members, member] };
}

export function addHarnessMember(draft: CellDraft, member: MemberDraft): CellDraft {
  const currentHarness = harnessRefs(draft);
  return {
    ...addMember(draft, member),
    ...(draft.entry === null && currentHarness.length > 0 ? { entry: currentHarness[0]! } : {}),
  };
}

export function setMemberData(draft: CellDraft, ref: string, patch: Readonly<Record<string, unknown>>): CellDraft {
  return {
    ...draft,
    members: draft.members.map((member) => {
      if (member.ref !== ref) return member;
      const data: Record<string, unknown> = { ...(member.data ?? {}) };
      for (const [key, value] of Object.entries(patch)) {
        if (value === null || value === undefined) delete data[key];
        else data[key] = value;
      }
      return { ...member, data };
    }),
  };
}

export function removeMember(draft: CellDraft, ref: string): CellDraft {
  const members = draft.members.filter((member) => member.ref !== ref);
  const connections = draft.connections === null
    ? null
    : draft.connections.filter((item) => item.kind === 'opaque' || (item.from !== ref && item.to !== ref));
  let entry = draft.entry;
  if (entry === ref) {
    const harness = members.filter((member) => member.role === HARNESS_ROLE);
    entry = harness.length >= 2 ? harness[0]!.ref : null;
  }
  return { ...draft, members, connections, entry };
}

export function setEntry(draft: CellDraft, ref: string): CellDraft {
  return { ...draft, entry: ref };
}

export function setResponsibility(draft: CellDraft, text: string): CellDraft {
  return { ...draft, responsibility: text.trim() === '' ? null : text };
}

/** The route of the first `user` connection pushing to an adapter member; null is the default route. */
export function adapterRoute(draft: CellDraft, ref: string): string | null {
  return edges(draft).find((edge) => edge.to === ref && edge.on.includes('user'))?.route ?? null;
}

export function setAdapterRoute(draft: CellDraft, ref: string, route: string | null): CellDraft {
  if (draft.connections === null) return draft;
  return {
    ...draft,
    connections: draft.connections.map((item) => (
      item.kind === 'edge' && item.to === ref && item.on.includes('user') ? { ...item, route } : item
    )),
  };
}

function edgeIndexes(draft: CellDraft): readonly number[] {
  return (draft.connections ?? []).flatMap((item, index) => (item.kind === 'edge' ? [index] : []));
}

export function addConnection(draft: CellDraft, connection: Omit<ConnectionDraft, 'extra'>): CellDraft {
  return { ...draft, connections: [...(draft.connections ?? []), { kind: 'edge', ...connection, extra: {} }] };
}

/** Edits the n-th readable connection (the index the views show). */
export function editConnection(
  draft: CellDraft,
  index: number,
  patch: Partial<Omit<ConnectionDraft, 'extra'>>,
): CellDraft {
  const at = edgeIndexes(draft)[index];
  if (at === undefined || draft.connections === null) return draft;
  return {
    ...draft,
    connections: draft.connections.map((item, position) => (position === at && item.kind === 'edge' ? { ...item, ...patch } : item)),
  };
}

export type ConnectionTrigger = 'user' | 'done' | 'ask';
export type ConnectionChange = Partial<Pick<ConnectionDraft, 'from' | 'to' | 'route'>> & { readonly on?: ConnectionTrigger };

export function connectionTargets(draft: CellDraft, from: string, on: string | undefined): readonly string[] {
  return on === 'done' || on === 'ask'
    ? harnessRefs(draft).filter((ref) => ref !== from)
    : draft.members.filter((member) => member.role === ADAPTER_ROLE).map((member) => member.ref);
}

export function reviseConnection(draft: CellDraft, index: number, change: ConnectionChange): CellDraft {
  const previous = edges(draft)[index];
  if (!previous) return draft;
  const from = change.from ?? previous.from;
  const on = change.on ?? previous.on[0];
  const targets = connectionTargets(draft, from, on);
  const candidate = change.to ?? previous.to;
  const to = targets.includes(candidate) ? candidate : targets[0];
  if (to === undefined) return draft;
  const route = on === 'done' || on === 'ask' || to !== previous.to
    ? null
    : change.route === undefined ? previous.route : change.route;
  return editConnection(draft, index, { from, to, route, on: change.on ? [change.on] : previous.on });
}

export function removeConnection(draft: CellDraft, index: number): CellDraft {
  const at = edgeIndexes(draft)[index];
  if (at === undefined || draft.connections === null) return draft;
  return { ...draft, connections: draft.connections.filter((_, position) => position !== at) };
}

function memberIn(members: readonly MemberDraft[], ref: string): MemberDraft | undefined {
  return members.find((member) => member.ref === ref);
}

function rebaseMembers(
  old: readonly MemberDraft[],
  mine: readonly MemberDraft[],
  theirs: readonly MemberDraft[],
  overlaps: string[],
): MemberDraft[] {
  let result = [...theirs];
  for (const member of mine) {
    const before = memberIn(old, member.ref);
    if (before && sameValue(before, member)) continue;
    const now = memberIn(result, member.ref);
    const theirsChanged = before ? !sameValue(before, now) : now !== undefined && !sameValue(now, member);
    if (theirsChanged) overlaps.push(`成员 ${member.ref}`);
    result = now ? result.map((entry) => (entry.ref === member.ref ? member : entry)) : [...result, member];
  }
  for (const before of old) {
    if (memberIn(mine, before.ref)) continue;
    const now = memberIn(result, before.ref);
    if (now && !sameValue(now, before)) overlaps.push(`成员 ${before.ref}`);
    result = result.filter((entry) => entry.ref !== before.ref);
  }
  return result;
}

function rebaseConnections(
  old: readonly ConnectionItem[] | null,
  mine: readonly ConnectionItem[] | null,
  theirs: readonly ConnectionItem[] | null,
): readonly ConnectionItem[] | null {
  if (sameValue(old, mine)) return theirs;
  const keyOf = (item: ConnectionItem) => canonical(connectionRaw(item));
  const oldKeys = new Set((old ?? []).map(keyOf));
  const mineKeys = new Set((mine ?? []).map(keyOf));
  const kept = (theirs ?? []).filter((item) => !oldKeys.has(keyOf(item)) || mineKeys.has(keyOf(item)));
  const keptKeys = new Set(kept.map(keyOf));
  const added = (mine ?? []).filter((item) => !oldKeys.has(keyOf(item)) && !keptKeys.has(keyOf(item)));
  return mine === null && theirs === null ? null : [...kept, ...added];
}

function rebaseScalar<T>(old: T, mine: T, theirs: T, label: string, overlaps: string[]): T {
  if (mine === old) return theirs;
  if (theirs !== old && theirs !== mine) overlaps.push(label);
  return mine;
}

/** Replays the draft's changes relative to `oldBase` onto `newBase`. */
export function rebaseDraft(oldBase: CellDocument, draft: CellDraft, newBase: CellDocument): RebaseResult {
  const old = draftFromCell(oldBase);
  const theirs = draftFromCell(newBase);
  const overlaps: string[] = [];
  const members = rebaseMembers(old.members, draft.members, theirs.members, overlaps);
  const entry = rebaseScalar(old.entry, draft.entry, theirs.entry, '入口成员', overlaps);
  const responsibility = rebaseScalar(old.responsibility, draft.responsibility, theirs.responsibility, '职责', overlaps);
  const connections = rebaseConnections(old.connections, draft.connections, theirs.connections);
  return { draft: { members, entry, connections, responsibility }, overlaps };
}
