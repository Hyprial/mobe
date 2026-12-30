/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.7, §5.1, layer B):
 * - Pure functions behind mentions: who can be mentioned, when `@` opens the list, how the query filters, what
 *   choosing inserts, which mentions survive an edit, and how a sent message's mentions render as tokens.
 */
import {
  chatViewModel,
  filterMentionCandidates,
  insertMention,
  mentionCandidates,
  mentionOptionLabel,
  mentionQuery,
  mentionsStillInDraft,
  messageSegments,
  type ChatSubjectModel,
} from '../../../src/features/chat';

const MEMBERS = [
  { memberId: 'user:owner', kind: 'user' as const, displayName: 'Owner' },
  { memberId: 'a.researchaaaaaaaaaaaaaaaaaa', kind: 'agent' as const, displayName: 'Research' },
  { memberId: 'a.codeaaaaaaaaaaaaaaaaaaaaaa', kind: 'agent' as const, displayName: 'Code' },
  { memberId: 'user:zhou', kind: 'user' as const, displayName: '小周' },
];

describe('mention candidates', () => {
  it('lists every member but the reader, agents and people alike', () => {
    const list = mentionCandidates(MEMBERS, 'user:owner');
    expect(list.map(candidate => [candidate.name, candidate.kind])).toEqual([
      ['Research', 'agent'], ['Code', 'agent'], ['小周', 'person'],
    ]);
    expect(list.map(mentionOptionLabel)).toEqual(['提及 Research，Agent', '提及 Code，Agent', '提及 小周，人']);
  });

  it('filters by name, id and kind label, ignoring case', () => {
    const list = mentionCandidates(MEMBERS, 'user:owner');
    expect(filterMentionCandidates(list, 'res').map(c => c.name)).toEqual(['Research']);
    expect(filterMentionCandidates(list, 'zhou').map(c => c.name)).toEqual(['小周']);
    expect(filterMentionCandidates(list, 'agent').map(c => c.name)).toEqual(['Research', 'Code']);
    expect(filterMentionCandidates(list, '人').map(c => c.name)).toEqual(['小周']);
    expect(filterMentionCandidates(list, '').length).toBe(3);
  });
});

describe('mention query', () => {
  it('opens where a word starts and ends at whitespace', () => {
    expect(mentionQuery('@', 1)).toEqual({ start: 0, end: 1, query: '' });
    expect(mentionQuery('看 @Re', 5)).toEqual({ start: 2, end: 5, query: 'Re' });
    expect(mentionQuery('看 @Re 好', 7)).toBeNull();
    expect(mentionQuery('mail a@b', 8)).toBeNull();
    expect(mentionQuery('没有', 2)).toBeNull();
  });

  it('inserts @Name and a space and puts the caret after it', () => {
    const draft = '请 @Re 看看';
    const query = mentionQuery(draft, 5);
    expect(query).not.toBeNull();
    expect(insertMention(draft, query!, 'Research')).toEqual({ draft: '请 @Research 看看', caret: 12 });
  });

  it('keeps only the mentions whose @Name is still in the draft', () => {
    const selected = [{ id: 'a', label: 'Research' }, { id: 'b', label: 'Code' }];
    expect(mentionsStillInDraft('@Research 看看', selected)).toEqual(['a']);
    expect(mentionsStillInDraft('@Research2 @Code ', selected)).toEqual(['b']);
  });
});

describe('message mention tokens', () => {
  it('turns @Name of a mentioned member into a token and leaves the rest', () => {
    expect(messageSegments('@Research 对比 mobe://x。', ['Research'])).toEqual([
      { kind: 'mention', name: 'Research' },
      { kind: 'text', text: ' 对比 ' },
      { kind: 'reference', ref: 'mobe://x' },
      { kind: 'text', text: '。' },
    ]);
  });

  it('prefers the longest name and ignores an address', () => {
    expect(messageSegments('@Code Review 和 a@Code', ['Code', 'Code Review'])).toEqual([
      { kind: 'mention', name: 'Code Review' },
      { kind: 'text', text: ' 和 a@Code' },
    ]);
  });

  it('is plain text without mentions', () => {
    expect(messageSegments('@Research', [])).toEqual([{ kind: 'text', text: '@Research' }]);
  });
});

describe('composer model', () => {
  const group: ChatSubjectModel = { kind: 'group', id: 'g.x', title: '群', avatar: { kind: 'group', name: '群', members: [] },
    panel: null };
  const candidates = { status: 'ready' as const, items: [] };

  it('has candidates only in a group the reader can post to', () => {
    const base = { subject: group, now: 0, history: { status: 'ready' as const, messages: [] }, mentionCandidates: candidates };
    expect(chatViewModel({ ...base, composer: 'ready' }).composer.mentionCandidates).toEqual(candidates);
    expect(chatViewModel({ ...base, composer: 'readonly' }).composer.mentionCandidates).toBeNull();
    expect(chatViewModel({ ...base, composer: 'ready', membership: 'not-member' }).composer.mentionCandidates).toBeNull();
    expect(chatViewModel({ ...base, subject: { ...group, kind: 'direct' }, composer: 'ready' }).composer.mentionCandidates)
      .toBeNull();
  });
});
