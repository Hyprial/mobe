import { useLayoutEffect, useReducer, useRef, useState } from 'react';
import type { ConversationMessage } from '../../../../state/gui-view-model';
import type { GroupChatReadApi, GroupPostApi, TabDrafts } from '../../../chat-channels';
import { parseRecapTags } from '../message/recap-model';
import type { RecapPorts } from '../ports';

export interface PublicationInput {
  readonly group: string | null;
  readonly author?: string;
  readonly title: string;
  readonly name: string;
  readonly allowed: boolean;
  readonly scope: object;
  readonly store?: TabDrafts;
  readonly messages: readonly ConversationMessage[];
  readonly post?: GroupPostApi;
  readonly read?: GroupChatReadApi;
  readonly publish?: RecapPorts['setPublished'];
  readonly refresh: () => void;
}

type Address = readonly ['publication', string, string?];
type Draft = {
  address: Address;
  text: string;
  tags: string;
  busy?: boolean;
  retryKey?: string;
  block?: string;
  expectedEditedAtMs?: number | null;
  expectedPublishedVersionMs?: number | null;
  publicationOperationKey?: string;
  awaitingConfirmation?: boolean;
  confirmed?: {
    readonly text: string;
    readonly tags: string;
    readonly retryKey?: string;
    readonly block?: string;
    readonly expectedEditedAtMs?: number | null;
    readonly expectedPublishedVersionMs?: number | null;
    readonly publicationOperationKey?: string;
  };
  notice?: string;
  revision?: number;
};
type Book = Map<string, Draft>;
type Choice = { scope: object; author: string; book: Book; id: string; draft: Draft; source?: string };
const books = new WeakMap<object, Book>();

function select(input: PublicationInput, address: Address, author: string, source?: string): Choice {
  const scope = input.store ?? input.scope;
  let book = books.get(scope);
  if (!book) {
    const records: Book = new Map();
    input.store?.onDiscard(target => {
      for (const [id, draft] of records) {
        if (!target || (target[0] === 'group' && target[1] === draft.address[1])) records.delete(id);
      }
    });
    book = records;
    books.set(scope, book);
  }
  const id = JSON.stringify([author, address]);
  const saved = input.store?.read(address);
  const draft = book.get(id) ?? { address, text: saved?.text ?? '', tags: saved?.recap?.tags ?? '', revision: 0 };
  book.set(id, draft);
  return { scope: input.scope, author, book, id, draft, source };
}

function sourceText(input: PublicationInput, id: string) {
  const message = input.messages.find(m => m.id === id && m.targetId === input.group);
  if (!message || message.membershipEvent || message.author === 'system' || message.delivery
    || message.blockKind === 'recap' || message.bodyNotRecorded) return;
  return message.text || undefined;
}

function valid(choice: Choice, input: PublicationInput) {
  const [, group, source] = choice.draft.address;
  return choice.scope === input.scope && input.group === group && input.author === choice.author
    && choice.book.get(choice.id) === choice.draft
    && (!source || (!!choice.source && choice.source === sourceText(input, source)));
}

function newPublicationOperationKey(): string {
  const cryptoApi = globalThis.crypto;
  if (cryptoApi?.randomUUID) return `publication-${cryptoApi.randomUUID()}`;
  return `publication-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

async function inspect(input: PublicationInput, choice: Choice): Promise<'unavailable' | 'retry' | 'ambiguous' | 'confirmed' | 'confirmed-unpublished'> {
  const { block, text, tags, address: [, group, source] } = choice.draft;
  if (choice.draft.publicationOperationKey && block && input.publish) {
    const operation = await input.publish({
      conversationId: group,
      blockId: block,
      published: true,
      publicationOperationKey: choice.draft.publicationOperationKey,
      confirmOnly: true,
    });
    if (operation.status === 'accepted' && operation.value.operationConfirmed === true) {
      choice.draft.expectedPublishedVersionMs = operation.value.publishedVersionMs ?? null;
      return operation.value.published ? 'confirmed' : 'confirmed-unpublished';
    }
    return 'ambiguous';
  }
  const page = await input.read?.history(group, undefined, 'tail');
  if (!page || page.recordAvailable === false) return 'unavailable';
  if (!block) return 'retry';
  const found = page.entries.find(row => row.messageId === block && row.conversationId === group);
  if (!found || found.kind !== 'recap' || (found.author ?? found.from) !== choice.author
    || (found.blockId && found.blockId !== block) || found.message !== text.trim()
    || found.replyTo?.messageId !== source || JSON.stringify(found.tags ?? []) !== JSON.stringify(parseRecapTags(tags))) {
    return 'unavailable';
  }
  if (choice.draft.expectedEditedAtMs === undefined) choice.draft.expectedEditedAtMs = found.editedAtMs ?? null;
  if (choice.draft.expectedPublishedVersionMs === undefined) choice.draft.expectedPublishedVersionMs = found.publishedVersionMs ?? null;
  if (found.published) return 'ambiguous';
  return 'retry';
}

const VERIFY = '发布结果还不确定，请核对群聊记录。再次确认会先检查原记录。';

function saveConfirmed(draft: Draft): void {
  draft.confirmed = {
    text: draft.text,
    tags: draft.tags,
    ...(draft.retryKey ? { retryKey: draft.retryKey } : {}),
    ...(draft.block ? { block: draft.block } : {}),
    ...(draft.expectedEditedAtMs !== undefined ? { expectedEditedAtMs: draft.expectedEditedAtMs } : {}),
    ...(draft.expectedPublishedVersionMs !== undefined
      ? { expectedPublishedVersionMs: draft.expectedPublishedVersionMs } : {}),
    ...(draft.publicationOperationKey ? { publicationOperationKey: draft.publicationOperationKey } : {}),
  };
}

function restoreConfirmed(draft: Draft): void {
  const confirmed = draft.confirmed;
  if (!confirmed) return;
  draft.text = confirmed.text;
  draft.tags = confirmed.tags;
  draft.retryKey = confirmed.retryKey;
  draft.block = confirmed.block;
  draft.expectedEditedAtMs = confirmed.expectedEditedAtMs;
  draft.expectedPublishedVersionMs = confirmed.expectedPublishedVersionMs;
  draft.publicationOperationKey = confirmed.publicationOperationKey;
  draft.awaitingConfirmation = true;
}

function sameContent(text: string, tags: string, confirmed: Draft['confirmed']): boolean {
  return confirmed !== undefined
    && text.trim() === confirmed.text.trim()
    && JSON.stringify(parseRecapTags(tags)) === JSON.stringify(parseRecapTags(confirmed.tags));
}

export function usePublication(input: PublicationInput) {
  const [selected, setSelected] = useState<Choice>();
  const [, update] = useReducer(n => n + 1, 0);
  const { group, author, post, publish, read, store } = input;
  const enabled = !!(group && author && post && publish && read);
  const current = enabled && selected && valid(selected, input) ? selected : undefined;
  const live = useRef<{ choice?: Choice; allowed: boolean }>({ allowed: false });
  useLayoutEffect(() => {
    live.current = { choice: current, allowed: input.allowed };
    if (!current && selected) setSelected(undefined);
    return () => { live.current = { allowed: false }; };
  }, [current, input.allowed, selected]);

  function open(sourceId?: string) {
    if (!enabled || !group || !author) return;
    const source = sourceId ? sourceText(input, sourceId) : undefined;
    if (sourceId && !source) return;
    setSelected(select(input, sourceId ? ['publication', group, sourceId] : ['publication', group], author, source));
  }

  async function submit(choice: Choice) {
    const { draft, book, id } = choice;
    const revision = draft.revision ?? 0;
    const active = () => live.current.choice === choice && live.current.allowed && book.get(id) === draft
      && (draft.revision ?? 0) === revision;
    if (!active() || !group || !post || !publish || !draft.text.trim() || draft.busy) return;
    if (draft.awaitingConfirmation && !draft.block && !draft.retryKey) {
      draft.notice = VERIFY;
      update();
      return;
    }
    const [, , replyTo] = draft.address;
    const finish = () => {
      if (!active()) return;
      book.delete(id);
      if (live.current.choice === choice) setSelected(undefined);
      input.refresh();
    };
    draft.busy = true;
    draft.notice = undefined;
    update();
    try {
      if (draft.block || draft.retryKey) {
        const status = await inspect(input, choice);
        if (!active()) return;
        if (status === 'confirmed') {
          draft.awaitingConfirmation = false;
          return finish();
        }
        if (status === 'confirmed-unpublished') {
          draft.publicationOperationKey = undefined;
          draft.awaitingConfirmation = true;
        } else if (status === 'ambiguous') {
          draft.notice = VERIFY;
          return;
        }
        if (status === 'unavailable') {
          draft.notice = '暂时无法核对原消息，请回到群聊检查。';
          return;
        }
      }
      if (!draft.block) {
        const settle = store?.sending(draft.address);
        const result = await post.post({
          conversationId: group, kind: 'recap', message: draft.text.trim(),
          tags: parseRecapTags(draft.tags), ...(replyTo ? { replyTo } : {}),
        }, { retryKey: draft.retryKey, onDispatch: key => { draft.retryKey = key; } });
        settle?.(result.status);
        if (result.status === 'unknown') {
          draft.retryKey = result.operationKey ?? draft.retryKey;
          saveConfirmed(draft);
          draft.awaitingConfirmation = true;
          draft.notice = VERIFY;
          if (active()) await inspect(input, choice);
          return;
        }
        if (result.status === 'not-started') {
          draft.notice = 'notice' in result && result.notice ? result.notice : VERIFY;
          return;
        }
        if (result.status !== 'accepted' || result.conversationId !== group) {
          draft.retryKey = undefined;
          draft.notice = '未能发送小结，草稿已保留。请核对权限后再试。';
          return;
        }
        if (draft.retryKey !== undefined && result.operationKey !== draft.retryKey) {
          draft.awaitingConfirmation = true;
          draft.notice = VERIFY;
          return;
        }
        draft.retryKey = result.operationKey;
        draft.block = result.messageId;
        draft.publicationOperationKey = undefined;
        draft.expectedEditedAtMs = null;
        draft.expectedPublishedVersionMs = null;
        saveConfirmed(draft);
        draft.awaitingConfirmation = false;
        input.refresh();
        if (!active()) return;
        const status = await inspect(input, choice);
        if (!active()) return;
        if (status === 'ambiguous') {
          draft.notice = VERIFY;
          return;
        }
        if (status !== 'retry') {
          draft.notice = VERIFY;
          return;
        }
      }
      if (!draft.publicationOperationKey) draft.publicationOperationKey = newPublicationOperationKey();
      draft.awaitingConfirmation = true;
      const result = await publish({
        conversationId: group,
        blockId: draft.block,
        published: true,
        expectedMessage: draft.text.trim(),
        expectedTags: parseRecapTags(draft.tags),
        expectedEditedAtMs: draft.expectedEditedAtMs ?? null,
        expectedPublishedVersionMs: draft.expectedPublishedVersionMs ?? null,
        ...(draft.retryKey ? { expectedOperationKey: draft.retryKey } : {}),
        publicationOperationKey: draft.publicationOperationKey,
      });
      if (result.status === 'accepted' && result.value.conversationId === group
        && result.value.blockId === draft.block && result.value.published) {
        draft.awaitingConfirmation = false;
        return finish();
      }
      if (result.status === 'unknown' || result.status === 'accepted') {
        saveConfirmed(draft);
        draft.notice = VERIFY;
      } else {
        draft.notice = '小结已发到群里，未能发布到动态。再次确认只会发布原小结。';
      }
    } catch {
      if (draft.block) draft.awaitingConfirmation = true;
      draft.notice = VERIFY;
    } finally {
      draft.busy = false;
      if (live.current.choice?.draft === draft) update();
    }
  }

  const draft = current?.draft;
  const publication = current && draft ? {
    title: input.title, author: input.name, source: current.source,
    allowed: input.allowed, text: draft.text, tags: draft.tags, notice: draft.notice,
    busy: !!draft.busy, locked: !!(draft.busy || ((draft.block || draft.retryKey) && !draft.awaitingConfirmation)),
    change: (text: string, tags: string) => {
      if (draft.busy || live.current.choice !== current || !valid(current, input)) return;
      if ((draft.block || draft.retryKey) && !draft.awaitingConfirmation) return;
      if (sameContent(text, tags, draft.confirmed)) {
        restoreConfirmed(draft);
      } else if (draft.block || draft.retryKey || draft.awaitingConfirmation) {
        draft.block = undefined;
        draft.retryKey = undefined;
        draft.expectedEditedAtMs = undefined;
        draft.expectedPublishedVersionMs = undefined;
        draft.awaitingConfirmation = false;
      }
      draft.text = text;
      draft.tags = tags;
      draft.revision = (draft.revision ?? 0) + 1;
      draft.notice = undefined;
      store?.save(draft.address, text, { enabled: true, tags });
      update();
    },
    cancel: () => {
      if (draft.busy || live.current.choice !== current) return;
      if (!draft.block && !draft.retryKey && !draft.confirmed
        && (store?.read(draft.address) || (!draft.text && !draft.tags))) {
        current.book.delete(current.id);
      }
      setSelected(undefined);
    },
    confirm: () => submit(current),
  } : undefined;
  return { onOpenPublication: enabled ? open : undefined, publication };
}

export type PublicationModel = NonNullable<ReturnType<typeof usePublication>['publication']>;
