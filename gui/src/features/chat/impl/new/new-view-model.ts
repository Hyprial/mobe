/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.2, §1.12, §1.15, §2.2, §2.3, §5.1, layer E):
 * - `chat-new` is a target picker only (P1 owner decision 2026-12-09): picking a deliverable target navigates to
 *   `{ page: 'chat', targetUri }`, where `ChatView` owns the empty state, suggestion chips and composer.
 * - `group-new` shares `validateGroupTitle` (trimmed 1..200 chars) with group rename (§1.15), plus requires at least
 *   one selected member before calling `conversations.create` (§1.12). Both missing-title and missing-member cases
 *   yield the exact toast strings specified in §1.12.
 * - Member rows format agent candidates as `名 · Agent` and person candidates as `名` (§1.12).
 * - Avatars resolve through `features/avatar` keys and fall back cleanly to `defaultMobeLook`.
 */
import { defaultMobeLook, type AvatarSubject } from '../../../../components/avatar';
import { avatarKey, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import type { GroupCreateMutationState } from '../../../chat-channels';
import type { SessionTarget } from '../../../../state/gui-view-model';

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
  readonly role: string | null;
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

/** Projects deliverable targets onto the new-chat picker view model. */
export function chatNewViewModel(
  source: ChatNewSource | null,
  avatars?: ReadonlyMap<AvatarKey, ResolvedAvatar>,
): ChatNewViewModel {
  if (!source) return { status: 'unavailable', targets: [], error: null };
  const items: ChatNewTargetItem[] = source.targets
    .filter((target) => target.kind !== 'group')
    .map((target) => {
      const kind: 'agent' | 'person' = target.kind === 'human' ? 'person' : 'agent';
      const title = target.displayName || target.id;
      const key = targetAvatarKey(target);
      const resolved = avatars?.get(key);
      const stableId = target.agentId ?? target.id;
      return {
        id: target.id,
        title,
        kind,
        role: target.role || null,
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
  readonly id: string;
  readonly name: string;
  readonly kind: 'agent' | 'user';
}

export interface GroupNewCandidateItem {
  readonly id: string;
  readonly name: string;
  readonly kind: 'agent' | 'user';
  readonly label: string;
  readonly checked: boolean;
  readonly avatar: AvatarSubject;
}

export type GroupNewStatus = 'loading' | 'ready' | 'error' | 'unavailable';

export interface GroupNewViewModel {
  readonly status: GroupNewStatus;
  readonly error: string | null;
  readonly name: string;
  readonly candidates: readonly GroupNewCandidateItem[];
  readonly busy: boolean;
  readonly unknown: { readonly message: string } | null;
  readonly canCreate: boolean;
}

export interface GroupNewActions {
  readonly onName: (name: string) => void;
  readonly onToggle: (candidateId: string, checked: boolean) => void;
  readonly onCreate?: () => void;
  readonly onRetryCreate?: () => void;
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
  readonly selectedIds: readonly string[];
  readonly createState: GroupCreateMutationState;
  readonly avatars?: ReadonlyMap<AvatarKey, ResolvedAvatar>;
}

/** Avatar key for one group-creation candidate. */
export function candidateAvatarKey(candidate: Pick<GroupCandidateSeed, 'id' | 'kind'>): AvatarKey {
  if (candidate.kind === 'user') {
    const owner = candidate.id.startsWith('user:') ? candidate.id.slice('user:'.length) : candidate.id;
    return avatarKey({ kind: 'user', owner });
  }
  return avatarKey({ kind: 'agent', agentId: candidate.id });
}

/** Projects candidate loading state, form inputs and create-mutation state onto the new-group view model. */
export function groupNewViewModel(input: GroupNewModelInput): GroupNewViewModel {
  if (!input.available) {
    return {
      status: 'unavailable',
      error: null,
      name: input.name,
      candidates: [],
      busy: false,
      unknown: null,
      canCreate: false,
    };
  }
  const selected = new Set(input.selectedIds);
  const candidates: GroupNewCandidateItem[] = input.candidates.map((candidate) => {
    const key = candidateAvatarKey(candidate);
    const resolved = input.avatars?.get(key);
    const avatarKind = candidate.kind === 'user' ? 'person' : 'agent';
    return {
      id: candidate.id,
      name: candidate.name,
      kind: candidate.kind,
      label: candidate.kind === 'agent' ? `${candidate.name} · Agent` : candidate.name,
      checked: selected.has(candidate.id),
      avatar: {
        kind: avatarKind,
        name: candidate.name,
        image: resolved?.image ?? null,
        look: resolved ? resolved.look : defaultMobeLook(candidate.id),
      },
    };
  });

  const status: GroupNewStatus = candidates.length > 0
    ? 'ready'
    : input.candidateStatus === 'loading'
      ? 'loading'
      : input.candidateStatus === 'error'
        ? 'error'
        : 'ready';

  const busy = input.createState.status === 'pending';
  const unknown = input.createState.status === 'unknown' ? { message: input.createState.message } : null;

  return {
    status,
    error: status === 'error' ? input.candidateError ?? null : null,
    name: input.name,
    candidates,
    busy,
    unknown,
    canCreate: status === 'ready' && candidates.length > 0 && !busy && unknown === null,
  };
}
