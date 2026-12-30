/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.2, §1.12, §1.15, §2.2, §2.3, §5.1, layer E):
 * - `chat-new` is a target picker only (P1 owner decision 2026-12-09): picking a deliverable target navigates to
 *   `{ page: 'chat', targetUri }`, where `ChatView` owns the empty state, suggestion chips and composer.
 * - `group-new` shares `validateGroupTitle` (trimmed 1..200 chars) with group rename (§1.15), plus requires at least
 *   one selected member before calling `conversations.create` (§1.12). Both missing-title and missing-member cases
 *   yield the exact toast strings specified in §1.12.
 * - Member rows format agent candidates as `名 · Agent` and person candidates as `名` (§1.12).
 * - (#2565) A picker row never shows an address: titles come from `directNames`, and the subtitle says 本机, another
 *   device or the owner's name. This device lists first; rows still alike add the address's last four characters.
 * - Avatars resolve through `features/avatar` keys and fall back cleanly to `defaultMobeLook`.
 * - DEV-UI-04 (2026-12-12): adds search filtering (`visibleCandidates`), search-independent `selectedItems`,
 *   factual `attribution` (owner/device when available), and surfaced rejection detail (`rejected`, distinguishing
 *   `UNSUPPORTED_TARGET` cross-owner refusals).
 */
import { defaultMobeLook, type AvatarSubject } from '../../../../components/avatar';
import { avatarKey, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import { directNames, type GroupCreateMutationState } from '../../../chat-channels';
import { sameUser } from '../../../org';
import type { ConversationPerson } from '../ports';
import type { SessionTarget } from '../../../../state/gui-view-model';
import { formatAgentAttribution, matchesMemberQuery, parseAgentUriAttribution } from './group-draft';
import { deviceText, ownerName, type SelfDevice } from './peer-identity';

export const GROUP_TITLE_MAX_LENGTH = 200;

export type GroupTitleError =
  | { readonly kind: 'empty-title'; readonly toast: '先给群聊起个名字' }
  | { readonly kind: 'title-too-long'; readonly toast: '群聊名称最多 200 个字符' };

export type GroupValidationError =
  | GroupTitleError
  | { readonly kind: 'no-members'; readonly toast: '至少选择一位成员' };

export type GroupTitleValidation =
  | { readonly ok: true; readonly title: string }
  | { readonly ok: false; readonly error: GroupTitleError };

export type GroupCreateValidation =
  | { readonly ok: true; readonly title: string; readonly members: readonly string[] }
  | { readonly ok: false; readonly error: GroupValidationError };

/** Validates a group title (trimmed, 1..200 chars); shared between group creation and group rename. */
export function validateGroupTitle(rawTitle: string): GroupTitleValidation {
  const title = rawTitle.trim();
  if (title.length === 0) {
    return { ok: false, error: { kind: 'empty-title', toast: '先给群聊起个名字' } };
  }
  if (title.length > GROUP_TITLE_MAX_LENGTH) {
    return { ok: false, error: { kind: 'title-too-long', toast: '群聊名称最多 200 个字符' } };
  }
  return { ok: true, title };
}

/** Validates group creation form inputs: valid title and at least one selected member. */
export function validateGroupCreate(
  rawTitle: string,
  selectedMemberIds: readonly string[],
): GroupCreateValidation {
  const titleResult = validateGroupTitle(rawTitle);
  if (!titleResult.ok) return titleResult;
  if (selectedMemberIds.length === 0) {
    return { ok: false, error: { kind: 'no-members', toast: '至少选择一位成员' } };
  }
  return { ok: true, title: titleResult.title, members: selectedMemberIds };
}

export interface ChatNewTargetItem {
  readonly id: string;
  readonly title: string;
  readonly kind: 'agent' | 'person';
  readonly subtitle: string;
  readonly avatar: AvatarSubject;
}

export type ChatNewStatus = 'loading' | 'ready' | 'empty' | 'error' | 'unavailable';

export interface ChatNewViewModel {
  readonly status: ChatNewStatus;
  readonly targets: readonly ChatNewTargetItem[];
  readonly error: string | null;
}

export interface ChatNewActions {
  readonly onPickTarget: (targetId: string) => void;
  readonly onRetry?: () => void;
  readonly onBack?: () => void;
}

export interface ChatNewSource {
  readonly status: 'loading' | 'ready' | 'error';
  readonly error?: string | null;
  readonly targets: readonly SessionTarget[];
}

/** Avatar key for one direct chat target. */
export function targetAvatarKey(target: Pick<SessionTarget, 'id' | 'kind' | 'agentId'>): AvatarKey {
  if (target.kind === 'human') {
    const owner = target.id.startsWith('user:') ? target.id.slice('user:'.length) : target.id;
    return avatarKey({ kind: 'user', owner });
  }
  return avatarKey({ kind: 'agent', agentId: target.agentId ?? target.id });
}

export interface PickerIdentity {
  readonly self: SelfDevice | null;
  readonly local: ReadonlySet<string>;
  readonly people: readonly ConversationPerson[];
}

function placeOf(target: SessionTarget, { self, local, people }: PickerIdentity): { subtitle: string; here: boolean } {
  if (target.kind === 'human') return { subtitle: target.role || '成员', here: false };
  if (local.has(target.id) || (target.agentId && local.has(target.agentId))) return { subtitle: '本机', here: true };
  const { owner, device } = parseAgentUriAttribution(target.id);
  if (!self || !owner || !device) return { subtitle: 'Agent', here: false };
  if (!sameUser(owner, self.owner)) return { subtitle: `${ownerName(owner, people)} 的 Agent`, here: false };
  return device === self.id ? { subtitle: '本机', here: true } : { subtitle: deviceText(device), here: false };
}

/** Projects deliverable targets onto the new-chat picker view model. */
export function chatNewViewModel(
  source: ChatNewSource | null,
  avatars?: ReadonlyMap<AvatarKey, ResolvedAvatar>,
  identity: PickerIdentity = { self: null, local: new Set(), people: [] },
): ChatNewViewModel {
  if (!source) return { status: 'unavailable', targets: [], error: null };
  const listed = source.targets.filter((target) => target.kind !== 'group');
  const names = directNames(listed.map((target) => target.id), listed, undefined);
  const rows = listed.map((target) => ({ target, title: names.get(target.id)!.title, ...placeOf(target, identity) }));
  const alike = (row: (typeof rows)[number]) =>
    rows.filter((other) => other.title === row.title && other.subtitle === row.subtitle).length > 1;
  const items: ChatNewTargetItem[] = [...rows]
    .sort((left, right) => Number(right.here) - Number(left.here))
    .map((row) => {
      const { target, title } = row;
      const kind: 'agent' | 'person' = target.kind === 'human' ? 'person' : 'agent';
      const key = targetAvatarKey(target);
      const resolved = avatars?.get(key);
      const stableId = target.agentId ?? target.id;
      return {
        id: target.id,
        title,
        kind,
        subtitle: alike(row) ? `${row.subtitle} · ${target.id.slice(-4)}` : row.subtitle,
        avatar: {
          kind,
          name: title,
          image: resolved?.image ?? null,
          look: resolved ? resolved.look : defaultMobeLook(stableId),
        },
      };
    });

  if (items.length > 0) return { status: 'ready', targets: items, error: null };
  if (source.status === 'loading') return { status: 'loading', targets: [], error: null };
  if (source.status === 'error') return { status: 'error', targets: [], error: source.error ?? null };
  return { status: 'empty', targets: [], error: null };
}

export interface GroupCandidateSeed {
  readonly seat?: string;
  readonly blocked?: string;
  readonly reference?: string;
  readonly id: string;
  readonly name: string;
  readonly kind: 'agent' | 'user';
  readonly ownerLabel?: string | null;
  readonly deviceLabel?: string | null;
}

export interface GroupNewCandidateItem {
  readonly blocked?: string;
  readonly id: string;
  readonly name: string;
  readonly kind: 'agent' | 'user';
  readonly label: string;
  readonly attribution: string | null;
  readonly checked: boolean;
  readonly avatar: AvatarSubject;
}

export interface GroupSelectedItem {
  readonly id: string;
  readonly name: string;
  readonly label: string;
}

export type GroupNewStatus = 'loading' | 'ready' | 'error' | 'unavailable';

export interface GroupNewViewModel {
  readonly partial?: string;
  readonly rosterHint?: string;
  readonly verification?: string;
  readonly retryConfirmation?: { readonly title: string; readonly organization?: string; readonly members: readonly string[] };
  readonly status: GroupNewStatus;
  readonly error: string | null;
  readonly name: string;
  readonly searchQuery: string;
  readonly candidates: readonly GroupNewCandidateItem[];
  readonly visibleCandidates: readonly GroupNewCandidateItem[];
  readonly selectedItems: readonly GroupSelectedItem[];
  readonly busy: boolean;
  readonly unknown: { readonly message: string } | null;
  readonly rejected: { readonly code?: string; readonly message: string; readonly crossOwner: boolean } | null;
  readonly canCreate: boolean;
  readonly orgSetupLabel: string | null;
}

export interface GroupNewActions {
  readonly onName: (name: string) => void;
  readonly onSearch?: (query: string) => void;
  readonly onToggle: (candidateId: string, checked: boolean) => void;
  readonly onCreate?: () => void;
  readonly onCancel?: () => void;
  readonly onOpenOrgSetup?: () => void;
  readonly onRetryCreate?: () => void;
  readonly onOpenCreated?: () => void;
  readonly onVerifyCreate?: () => void;
  readonly onConfirmRetry?: () => void;
  readonly onCancelRetry?: () => void;
  readonly onRefreshRoster?: () => void;
  readonly onDismissCreate?: () => void;
  readonly onRetryCandidates?: () => void;
  readonly onBack?: () => void;
}

export interface GroupNewModelInput {
  readonly available: boolean;
  readonly candidateStatus: 'loading' | 'ready' | 'error';
  readonly candidateError?: string | null;
  readonly candidates: readonly GroupCandidateSeed[];
  readonly name: string;
  readonly searchQuery?: string;
  readonly selectedIds: readonly string[];
  readonly createState: GroupCreateMutationState;
  readonly avatars?: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly orgSetupLabel?: string | null;
}

export function candidateAvatarKey(candidate: Pick<GroupCandidateSeed, 'id' | 'kind'>): AvatarKey {
  if (candidate.kind === 'user') {
    const owner = candidate.id.startsWith('user:') ? candidate.id.slice('user:'.length) : candidate.id;
    return avatarKey({ kind: 'user', owner });
  }
  return avatarKey({ kind: 'agent', agentId: candidate.id });
}

export function groupNewViewModel(input: GroupNewModelInput): GroupNewViewModel {
  const searchQuery = input.searchQuery ?? '';
  if (!input.available) {
    return {
      status: 'unavailable',
      error: null,
      name: input.name,
      searchQuery,
      candidates: [],
      visibleCandidates: [],
      selectedItems: [],
      busy: false,
      unknown: null,
      rejected: null,
      canCreate: false,
      orgSetupLabel: null,
    };
  }
  const selected = new Set(input.selectedIds);
  const candidates: GroupNewCandidateItem[] = input.candidates.map((candidate) => {
    const key = candidateAvatarKey(candidate);
    const resolved = input.avatars?.get(key);
    const avatarKind = candidate.kind === 'user' ? 'person' : 'agent';
    const attribution = candidate.kind === 'agent'
      ? formatAgentAttribution(candidate.ownerLabel, candidate.deviceLabel)
      : candidate.reference ? `@${candidate.id.slice(5)}` : candidate.ownerLabel && candidate.ownerLabel !== candidate.name
        ? candidate.ownerLabel
        : null;
    return {
      id: candidate.id,
      name: candidate.name,
      kind: candidate.kind,
      label: candidate.kind === 'agent' ? `${candidate.name} · Agent`
        : candidate.reference ? `${candidate.name} ${attribution}` : candidate.name,
      blocked: candidate.blocked,
      attribution,
      checked: selected.has(candidate.id),
      avatar: {
        kind: avatarKind,
        name: candidate.name,
        image: resolved?.image ?? null,
        look: resolved ? resolved.look : defaultMobeLook(candidate.id),
      },
    };
  });

  const candidateById = new Map(candidates.map((candidate) => [candidate.id, candidate]));
  const selectedItems: GroupSelectedItem[] = [];
  const seenSelected = new Set<string>();
  for (const id of input.selectedIds) {
    if (seenSelected.has(id)) continue;
    const item = candidateById.get(id);
    if (!item) continue;
    seenSelected.add(id);
    selectedItems.push({ id: item.id, name: item.name, label: item.label });
  }

  const visibleCandidates = candidates.filter((candidate) =>
    matchesMemberQuery(searchQuery, [candidate.name, candidate.label, candidate.id, candidate.attribution]),
  );

  const status: GroupNewStatus = candidates.length > 0
    ? 'ready'
    : input.candidateStatus === 'loading'
      ? 'loading'
      : input.candidateStatus === 'error'
        ? 'error'
        : 'ready';

  const busy = input.createState.status === 'pending';
  const unknown = input.createState.status === 'unknown' ? { message: input.createState.message } : null;
  const rejected = input.createState.status === 'rejected'
    ? {
      code: input.createState.code,
      message: input.createState.message,
      crossOwner: input.createState.code === 'UNSUPPORTED_TARGET',
    }
    : null;

  return {
    status,
    error: status === 'error' ? input.candidateError ?? null : null,
    name: input.name,
    searchQuery,
    candidates,
    visibleCandidates,
    selectedItems,
    busy,
    unknown,
    rejected,
    canCreate: status === 'ready' && candidates.length > 0 && !busy && unknown === null,
    orgSetupLabel: input.orgSetupLabel ?? null,
  };
}
