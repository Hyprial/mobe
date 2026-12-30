/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.7, layer B):
 * - Candidates are the group's current members as `conversations.get` names them, people and agents alike, without
 *   the reader; the contract takes any current member's id in `mentions`. A candidate reads 「提及 <名>，Agent」 or
 *   「提及 <名>，人」.
 * - Typing `@` where a word starts opens the list; the query is what follows up to the caret, and a space, a line
 *   break or a second `@` ends it. An address like a@b does not open it.
 * - The query filters by name, by id and by the kind's label (Agent / 人), ignoring case.
 * - Choosing a member replaces `@query` with `@Name ` and puts the caret after the space. A mention stays selected
 *   while its `@Name` is still in the draft; deleting the text drops the mention, so what is sent matches what is
 *   read.
 */

import { hasMentionToken } from '../../../chat-channels';

export type MentionKind = 'agent' | 'person';

export interface MentionCandidate {
  readonly id: string;
  readonly name: string;
  readonly kind: MentionKind;
}

export interface MentionCandidatesModel {
  readonly status: 'loading' | 'ready' | 'error';
  readonly items: readonly MentionCandidate[];
  readonly error?: string;
}

export interface MentionQuery {
  readonly start: number;
  readonly end: number;
  readonly query: string;
}

export interface MemberSource {
  readonly memberId: string;
  readonly kind: 'user' | 'agent';
  readonly displayName: string;
}

const KIND_LABEL: Readonly<Record<MentionKind, string>> = { agent: 'Agent', person: '人' };

export function mentionKindLabel(kind: MentionKind): string {
  return KIND_LABEL[kind];
}

/** The option's accessible name: 提及 <名>，Agent / 提及 <名>，人. */
export function mentionOptionLabel(candidate: MentionCandidate): string {
  return `提及 ${candidate.name}，${KIND_LABEL[candidate.kind]}`;
}

/** The group's members the reader can mention: everyone but the reader. */
export function mentionCandidates(members: readonly MemberSource[], self: string | undefined): readonly MentionCandidate[] {
  return members
    .filter(member => member.memberId !== self)
    .map(member => ({
      id: member.memberId,
      name: member.displayName || member.memberId,
      kind: member.kind === 'agent' ? 'agent' : 'person',
    }));
}

/** The `@query` the caret is in, or null. */
export function mentionQuery(draft: string, caret: number): MentionQuery | null {
  const end = Math.max(0, Math.min(caret, draft.length));
  for (let index = end - 1; index >= 0; index -= 1) {
    const char = draft[index] ?? '';
    if (/\s/.test(char)) return null;
    if (char === '@') {
      if (index > 0 && /[A-Za-z0-9_.@-]/.test(draft[index - 1] ?? '')) return null;
      return { start: index, end, query: draft.slice(index + 1, end) };
    }
  }
  return null;
}

/** The candidates whose name, id or kind label contains the query, ignoring case. */
export function filterMentionCandidates(
  candidates: readonly MentionCandidate[],
  query: string,
): readonly MentionCandidate[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return candidates;
  return candidates.filter(candidate => candidate.name.toLowerCase().includes(needle)
    || candidate.id.toLowerCase().includes(needle)
    || KIND_LABEL[candidate.kind].toLowerCase().includes(needle));
}

/** Replaces the `@query` with `@Name ` and returns the new draft and caret. */
export function insertMention(draft: string, query: MentionQuery, name: string): { draft: string; caret: number } {
  const token = `@${name} `;
  const after = draft.slice(query.end).replace(/^ /, '');
  return { draft: `${draft.slice(0, query.start)}${token}${after}`, caret: query.start + token.length };
}

/** The selected mention ids whose `@Name` is still in the draft. */
export function mentionsStillInDraft(
  draft: string,
  selected: readonly { readonly id: string; readonly label: string }[],
): readonly string[] {
  return selected.filter(mention => hasMentionToken(draft, `@${mention.label}`)).map(mention => mention.id);
}
