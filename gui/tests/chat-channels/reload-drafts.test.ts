import { beforeEach, expect, it, vi } from 'vitest';
import {
  ConnectedChatController, GroupSendController, TabDrafts, type ChatSendApi, type GroupPostOutcome,
} from '../../src/features/chat-channels';

const peer = 'agent:owner:node:worker';
const identity = 'user:owner';
const groups = [{ conversationId: 'group', title: 'team', memberCount: 2, lastMessageAtMs: 1 }];
const entries = ['one', 'two'].map(conversationId => ({
  peer, conversationId, documentId: 'c.' + conversationId, lastMessageAtMs: 1,
}));
const store = () => new TabDrafts(sessionStorage, identity, true);
const direct = (draftStore: TabDrafts, send?: ChatSendApi) => new ConnectedChatController({
  identity, draftStore, includeGroups: true, send,
  conversations: async () => ({ entries, groups, nextCursor: null }),
});
const post = vi.fn<() => Promise<GroupPostOutcome>>();
const group = (draftStore: TabDrafts) => new GroupSendController({ identity, draftStore, post: { post } });

function sender(send: ChatSendApi['send']): ChatSendApi {
  return {
    send, storageName: 'test', pendingOperationKey: () => null, clear: vi.fn(),
    recover: async () => ({ status: 'idle', notice: '' }), sendWithKey: vi.fn(), recoverKey: vi.fn(),
  };
}

beforeEach(() => {
  sessionStorage.clear();
  post.mockReset();
});

it('restores each listed conversation after recreating both controllers without a send', async () => {
  const a = store();
  const chat = direct(a);
  await chat.start();
  chat.selectConversation(peer, 'one');
  chat.setDraft(peer, 'one draft');
  chat.setRecapDraft(peer, { enabled: true, tags: 'a, b' });
  chat.selectConversation(peer, 'two');
  chat.setDraft(peer, 'two draft');
  const team = group(a);
  team.setDraft('group', 'group draft');
  team.setRecapDraft('group', { enabled: true, tags: 'z' });
  team.setDraft('not listed', 'never save');
  const b = store();
  const after = direct(b);
  await after.start();
  after.selectConversation(peer, 'two');
  expect(after.getSnapshot().drafts[peer]).toBe('two draft');
  after.selectConversation(peer, 'one');
  expect(after.getSnapshot().drafts[peer]).toBe('one draft');
  expect(after.getSnapshot().recapDrafts[peer]?.tags).toBe('a, b');
  const reopened = group(b);
  reopened.restore('group');
  expect(reopened.getSnapshot().drafts.group).toBe('group draft');
  expect(reopened.getSnapshot().recapDrafts.group?.tags).toBe('z');
  expect(post).not.toHaveBeenCalled();
  expect(JSON.stringify(sessionStorage)).not.toContain('never save');
});

it('honors an explicit listed conversation when another conversation is the default', async () => {
  const draftStore = store();
  const chat = direct(draftStore);
  await chat.start();
  chat.selectConversation(peer, 'two');
  chat.selectConversation(peer, 'one');
  chat.select(peer, undefined, 'two');
  expect(chat.getSnapshot().entries[peer]?.conversationId).toBe('two');
  expect(chat.getSnapshot().activeTargetId).toBe(peer);
  draftStore.retire(true);
});

it('keeps newer input while an older group send is accepted and never restores an unknown result', async () => {
  const a = store();
  await direct(a).start();
  const team = group(a);
  team.setDraft('group', 'old');
  let finish!: (result: GroupPostOutcome) => void;
  post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const sending = team.send('group', 'old');
  expect(JSON.stringify(sessionStorage)).not.toContain('old');
  team.setDraft('group', 'new');
  finish({ status: 'accepted', operationKey: 'test', messageId: 'm', conversationId: 'group', notice: 'accepted', duplicate: false });
  await sending;
  expect(a.read(['group','group'])?.text).toBe('new');
  post.mockResolvedValueOnce({ status: 'unknown', operationKey: 'test2', notice: 'unknown', reason: 'dispatch-unknown' });
  await team.send('group', 'new');
  expect(a.read(['group','group'])).toBeUndefined();
  expect(post).toHaveBeenCalledTimes(2);
});

it('restores a direct refusal, clears on acceptance, and does not resurrect a cleared draft', async () => {
  const a = store();
  const send = vi.fn().mockResolvedValueOnce({ status: 'refused', operationKey: 'a', notice: 'no' })
    .mockResolvedValueOnce({ status: 'accepted', conversationId: 'one', messageId: 'id', operationKey: 'b' });
  const chat = direct(a, sender(send));
  await chat.start();
  chat.selectConversation(peer, 'one');
  chat.setDraft(peer, 'draft');
  await chat.send(peer, 'draft');
  expect(a.read(['direct', peer, 'one'])?.text).toBe('draft');
  await chat.send(peer, 'draft');
  expect(a.read(['direct', peer, 'one'])).toBeUndefined();
  chat.setDraft(peer, 'remove');
  chat.setDraft(peer, '');
  expect(a.read(['direct', peer, 'one'])).toBeUndefined();
});

it('drops memory and storage when a complete directory revokes a conversation', async () => {
  const draftStore = store();
  let listed = true;
  const a = new ConnectedChatController({
    identity, draftStore, includeGroups: true,
    conversations: async () => ({ entries: listed ? entries : [], groups: listed ? groups : [], nextCursor: null }),
  });
  await a.start();
  const team = group(draftStore);
  team.setDraft('group', 'private team');
  a.selectConversation(peer, 'one');
  a.setDraft(peer, 'private direct');
  listed = false;
  await a.refreshDirectory();
  expect(team.getSnapshot().drafts.group).toBeUndefined();
  expect(a.getSnapshot().drafts[peer]).toBeFalsy();
  expect(sessionStorage.length).toBe(0);
});

it('does not revive accepted text when switching direct conversations during send', async () => {
  const a = store();
  const chat = direct(a, sender(vi.fn().mockResolvedValue({
    status: 'accepted', conversationId: 'one', messageId: 'id', operationKey: 'b',
  })));
  await chat.start();
  chat.selectConversation(peer, 'one');
  chat.setDraft(peer, 'first');
  const receipt = chat.send(peer, 'first');
  chat.selectConversation(peer, 'two');
  chat.setDraft(peer, 'keep');
  await receipt;
  chat.selectConversation(peer, 'one');
  expect(chat.getSnapshot().drafts[peer]).toBeFalsy();
  chat.selectConversation(peer, 'two');
  expect(chat.getSnapshot().drafts[peer]).toBe('keep');
});
