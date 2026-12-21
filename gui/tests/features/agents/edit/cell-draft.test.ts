/**
 * GUI rework P2 (2026-12-09; P2-plan §2.4, §1.6): the cell draft and the review diff.
 * The update request always carries the full parameter map with untouched keys byte-for-byte; member data keeps
 * fields the GUI does not edit; removing a member removes its connections and moves the entry; adapter routes
 * live on `user` connections; unreadable connections survive edits; a rebase keeps both sides' changes and
 * reports overlaps; the diff follows the prototype wording.
 */
import { describe, expect, it } from 'vitest';

import {
  addConnection,
  addHarnessMember,
  addMember,
  cellUpdateParams,
  draftFromCell,
  draftUnchanged,
  editConnection,
  edges,
  effectiveEntry,
  emptyDraft,
  rebaseDraft,
  removeConnection,
  removeMember,
  setAdapterRoute,
  setEntry,
  setMemberData,
  setResponsibility,
  uniqueRef,
  type CellDocument,
} from '../../../../src/features/agents/impl/edit/cell-draft';
import { diffGroups } from '../../../../src/features/agents/impl/edit/cell-diff';

function cell(overrides: Partial<CellDocument['params']> = {}, revision = 4): CellDocument {
  return {
    cellId: 'c.1',
    revision,
    members: [
      { ref: 'lead', role: 'harness' },
      { ref: 'helper', role: 'harness' },
      { ref: 'lark', role: 'adapter' },
    ],
    params: {
      'agent.template': 'default',
      'cell.failOpen': 'lead',
      'cell.members': {
        lead: { kind: 'claude', model: 'opus', allow: ['Bash(ls)'], note: 'kept' },
        helper: { kind: 'codex', model: 'gpt' },
        lark: { adapter: 'lark-research' },
      },
      'cell.entry': 'lead',
      'cell.connections': [
        { from: 'lead', on: 'user', to: 'lark', route: 'chat-a' },
        { from: 'lead', on: ['done'], to: 'helper' },
        42,
      ],
      responsibility: '整理周报',
      ...overrides,
    },
  };
}

describe('draftFromCell and cellUpdateParams', () => {
  it('writes the base back unchanged when nothing was edited', () => {
    const base = cell();
    const draft = draftFromCell(base);
    expect(draftUnchanged(base, draft)).toBe(true);
    expect(cellUpdateParams('a.x', base, draft)).toEqual({
      name: 'a.x',
      expectedRevision: 4,
      members: base.members,
      params: base.params,
    });
  });

  it('keeps every other parameter and every member field it does not edit', () => {
    const base = cell();
    const draft = setMemberData(draftFromCell(base), 'lead', { model: 'sonnet' });
    const update = cellUpdateParams('a.x', base, draft);
    expect(update.params?.['agent.template']).toBe('default');
    expect(update.params?.['cell.failOpen']).toBe('lead');
    expect((update.params?.['cell.members'] as Record<string, unknown>).lead).toEqual({
      kind: 'claude', model: 'sonnet', allow: ['Bash(ls)'], note: 'kept',
    });
    expect(update.params?.['cell.connections']).toBe(base.params['cell.connections']);
  });

  it('removes the responsibility key for empty input instead of sending an empty string', () => {
    const base = cell();
    const update = cellUpdateParams('a.x', base, setResponsibility(draftFromCell(base), '   '));
    expect(update.params).not.toHaveProperty('responsibility');
    const set = cellUpdateParams('a.x', base, setResponsibility(draftFromCell(base), '值班'));
    expect(set.params?.responsibility).toBe('值班');
  });

  it('reads a cell without cell.* keys and writes no cell.* keys for it', () => {
    const base: CellDocument = { cellId: 'c.2', revision: 1, members: [{ ref: 'solo', role: 'harness' }], params: {} };
    const draft = draftFromCell(base);
    expect(effectiveEntry(draft)).toBe('solo');
    expect(cellUpdateParams('a.y', base, draft).params).toEqual({});
  });
});

describe('unreadable connections', () => {
  it('writes a non-list cell.connections back as the same value when another key changes', () => {
    const base = cell({ 'cell.connections': 'broken' });
    const update = cellUpdateParams('a.x', base, setResponsibility(draftFromCell(base), '值班'));
    expect(update.params!['cell.connections']).toBe('broken');
  });
});

describe('draft edits', () => {
  it('preserves the current harness as entry when adding another harness to an implicit draft', () => {
    const base: CellDocument = { cellId: 'c.2', revision: 1, members: [{ ref: 'lead', role: 'harness' }], params: {} };
    const draft = addHarnessMember(draftFromCell(base), { ref: 'helper', role: 'harness', data: null });
    expect(draft.entry).toBe('lead');
    expect(draft.members.map((member) => member.ref)).toEqual(['lead', 'helper']);
    expect(cellUpdateParams('a.y', base, draft).params?.['cell.entry']).toBe('lead');
  });

  it('removing a member drops its connections and moves the entry', () => {
    const base = cell();
    const withThird = addMember(draftFromCell(base), { ref: 'third', role: 'harness', data: { kind: 'pi' } });
    const draft = removeMember(withThird, 'lead');
    expect(draft.entry).toBe('helper');
    expect(edges(draft)).toEqual([]);
    expect(draft.connections).toEqual([{ kind: 'opaque', raw: 42 }]);
    const params = cellUpdateParams('a.x', base, draft).params!;
    expect(params['cell.connections']).toEqual([42]);
    expect(params['cell.members']).not.toHaveProperty('lead');
    expect(params['cell.entry']).toBe('helper');
  });

  it('leaves the entry implicit when one harness member remains', () => {
    const draft = removeMember(draftFromCell(cell()), 'lead');
    expect(draft.entry).toBeNull();
    expect(effectiveEntry(draft)).toBe('helper');
    expect(cellUpdateParams('a.x', cell(), draft).params).not.toHaveProperty('cell.entry');
  });

  it('sets an adapter route on the user connections that push to it', () => {
    const base = cell();
    const routed = setAdapterRoute(draftFromCell(base), 'lark', 'chat-b');
    expect((cellUpdateParams('a.x', base, routed).params!['cell.connections'] as unknown[])[0])
      .toEqual({ from: 'lead', on: 'user', to: 'lark', route: 'chat-b' });
    const fallback = setAdapterRoute(draftFromCell(base), 'lark', null);
    expect((cellUpdateParams('a.x', base, fallback).params!['cell.connections'] as unknown[])[0])
      .toEqual({ from: 'lead', on: 'user', to: 'lark' });
  });

  it('leaves non-user connections to the adapter alone when its route changes', () => {
    const base = cell({ 'cell.connections': [{ from: 'lead', on: 'done', to: 'lark', route: 'ops' }] });
    const routed = setAdapterRoute(draftFromCell(base), 'lark', 'chat-b');
    expect(draftUnchanged(base, routed)).toBe(true);
  });

  it('adds, edits and removes readable connections by their visible index and keeps the unreadable one', () => {
    const base = cell();
    let draft = addConnection(draftFromCell(base), { from: 'helper', on: ['ask'], to: 'lead', route: null });
    draft = editConnection(draft, 1, { on: ['ask'] });
    draft = removeConnection(draft, 0);
    expect(cellUpdateParams('a.x', base, draft).params!['cell.connections']).toEqual([
      { from: 'lead', on: 'ask', to: 'helper' },
      42,
      { from: 'helper', on: 'ask', to: 'lead' },
    ]);
  });

  it('picks member refs that are not taken', () => {
    const draft = draftFromCell(cell());
    expect(uniqueRef(draft, 'claude')).toBe('claude');
    expect(uniqueRef(draft, 'lead')).toBe('lead-2');
    expect(uniqueRef(emptyDraft(), ' ')).toBe('member');
  });
});

describe('rebaseDraft', () => {
  it('replays the draft onto a newer base and keeps what the other side changed', () => {
    const oldBase = cell();
    const mine = setResponsibility(setMemberData(draftFromCell(oldBase), 'helper', { model: 'gpt-5' }), '新职责');
    const newBase = cell({ 'cell.failOpen': 'helper', 'cell.entry': 'helper' }, 5);
    const { draft, overlaps } = rebaseDraft(oldBase, mine, newBase);
    expect(overlaps).toEqual([]);
    const update = cellUpdateParams('a.x', newBase, draft);
    expect(update.expectedRevision).toBe(5);
    expect(update.params!['cell.failOpen']).toBe('helper');
    expect(update.params!['cell.entry']).toBe('helper');
    expect(update.params!.responsibility).toBe('新职责');
    expect((update.params!['cell.members'] as Record<string, { model?: string }>).helper!.model).toBe('gpt-5');
  });

  it('reports what both sides changed and keeps the draft there', () => {
    const oldBase = cell();
    const mine = setEntry(setMemberData(draftFromCell(oldBase), 'lead', { model: 'mine' }), 'helper');
    const theirsMembers = { ...(oldBase.params['cell.members'] as Record<string, unknown>), lead: { kind: 'claude', model: 'theirs' } };
    const newBase = cell({ 'cell.members': theirsMembers, 'cell.entry': 'lark' }, 5);
    const { draft, overlaps } = rebaseDraft(oldBase, mine, newBase);
    expect(overlaps).toEqual(['成员 lead', '入口成员']);
    expect(draft.members.find((m) => m.ref === 'lead')?.data?.model).toBe('mine');
    expect(draft.entry).toBe('helper');
  });

  it('keeps connections the other side added and drops the ones the draft removed', () => {
    const oldBase = cell();
    const mine = removeConnection(draftFromCell(oldBase), 1);
    const newBase = cell({
      'cell.connections': [
        { from: 'lead', on: 'user', to: 'lark', route: 'chat-a' },
        { from: 'lead', on: ['done'], to: 'helper' },
        42,
        { from: 'helper', on: 'ask', to: 'lead' },
      ],
    }, 5);
    const { draft } = rebaseDraft(oldBase, mine, newBase);
    expect(cellUpdateParams('a.x', newBase, draft).params!['cell.connections']).toEqual([
      { from: 'lead', on: 'user', to: 'lark', route: 'chat-a' },
      42,
      { from: 'helper', on: 'ask', to: 'lead' },
    ]);
  });
});

describe('diffGroups', () => {
  it('is empty when nothing changed', () => {
    expect(diffGroups(cell(), draftFromCell(cell()))).toEqual([]);
  });

  it.each([false, true])('shows the first explicit entry alongside the exact changes being published (duty edit: %s)', (withDuty) => {
    const base = cell();
    delete base.params['cell.entry'];
    const selected = setEntry(draftFromCell(base), 'helper');
    const draft = withDuty ? setResponsibility(selected, '核对') : selected;
    const groups = diffGroups(base, draft);
    expect(groups.map((group) => group.section)).toEqual(withDuty ? ['basics', 'members'] : ['members']);
    expect(groups.flatMap((group) => group.lines)).toEqual([
      ...(withDuty ? [{ label: '职责', value: '整理周报 → 核对' }] : []),
      { label: '入口成员', value: '— → helper' },
    ]);
    expect(cellUpdateParams('a.x', base, draft).params!['cell.entry']).toBe('helper');
    expect(diffGroups(base, draftFromCell(base))).toEqual([]);
  });

  it('shows an explicit selection even when the same member used to be the implicit sole entry', () => {
    const original = cell();
    const base = { ...original, params: {}, members: original.members.slice(0, 1) };
    const expanded = addMember(draftFromCell(base), { ref: 'peer', role: 'harness', data: null });
    expect(diffGroups(base, expanded)[0]!.lines).toHaveLength(1);
    const draft = setEntry(expanded, 'lead');
    expect(diffGroups(base, draft)[0]!.lines).toContainEqual({ label: '入口成员', value: '— → lead' });
  });

  it('keeps an explicit selection visible after removing the other member', () => {
    const base = cell();
    delete base.params['cell.entry'];
    const draft = removeMember(setEntry(draftFromCell(base), 'helper'), 'lead');
    expect(cellUpdateParams('a.x', base, draft).params!['cell.entry']).toBe('helper');
    expect(diffGroups(base, draft)[0]!.lines).toContainEqual({ label: '入口成员', value: '— → helper' });
  });

  it('lists changes in prototype wording, grouped by tab', () => {
    const base = cell();
    let draft = draftFromCell(base);
    draft = setMemberData(draft, 'helper', { model: 'gpt-5' });
    draft = addMember(draft, { ref: 'pi', role: 'harness', data: { kind: 'pi', model: 'm' } });
    draft = setEntry(draft, 'helper');
    draft = setResponsibility(draft, '新职责');
    draft = setAdapterRoute(draft, 'lark', 'chat-b');
    const groups = diffGroups(base, draft, {
      name: ['研究', '研究助手'],
      look: [{ shape: 'bean', hue: 'blue' }, { shape: 'oval', hue: 'pink' }],
      image: 'removed',
    }, { adapter: (id) => (id === 'lark-research' ? '飞书 · Research 机器人' : id) });
    expect(groups.map((group) => group.title)).toEqual(['身份', '运行', '平台接入']);
    expect(groups[0]!.lines).toEqual([
      { label: '名字', value: '研究 → 研究助手' },
      { label: '职责', value: '整理周报 → 新职责' },
      { label: '头像图片', value: '移除图片' },
      { label: '头像 mobé', value: '弯豆 · 蓝 → 矮椭圆 · 粉' },
    ]);
    expect(groups[1]!.lines).toEqual([
      { label: '成员 helper', value: 'codex · gpt → codex · gpt-5' },
      { label: '成员 lark', value: '平台接入 · 飞书 · Research 机器人 · chat-a → 平台接入 · 飞书 · Research 机器人 · chat-b' },
      { label: '＋ 成员 pi', value: 'pi · m' },
      { label: '入口成员', value: 'lead → helper' },
    ]);
    expect(groups[2]!.lines).toEqual([
      { label: '＋ 连接', value: 'lead → lark · 推送给你 · chat-b' },
      { label: '－ 连接', value: 'lead → lark · 推送给你 · chat-a' },
    ]);
  });

  it('lists removed members and treats a creation draft as all additions', () => {
    const removed = diffGroups(cell(), removeMember(draftFromCell(cell()), 'helper'));
    expect(removed[0]!.lines[0]).toEqual({ label: '－ 成员 helper', value: 'codex · gpt' });
    const lastHarness = diffGroups(cell(), removeMember(draftFromCell(cell()), 'lead'));
    expect(lastHarness.flatMap((group) => group.lines.map((line) => line.label))).not.toContain('入口成员');
    const created = diffGroups(null, addMember(emptyDraft(), { ref: 'lark', role: 'adapter', data: { adapter: 'x' } }), { cwd: ['', '~/work'] });
    expect(created.map((group) => [group.section, group.lines])).toEqual([
      ['members', [
        { label: '＋ 成员 lark', value: '平台接入 · x · 默认路由' },
        { label: '工作目录', value: '— → ~/work' },
      ]],
    ]);
  });
});
