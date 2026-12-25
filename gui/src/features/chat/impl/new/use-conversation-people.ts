import { useEffect, useMemo, useState } from 'react';
import { readableName } from '../../../../lib/user-address';
import { directNames, type ConnectedChatSnapshot } from '../../../chat-channels';
import type { ConversationPerson, ConversationPorts } from '../ports';

type ReadPeople = NonNullable<ConversationPorts['people']>;
type PeopleState = { readonly status: 'unwired' | 'loading' | 'ready' | 'error'; readonly rows: readonly ConversationPerson[] };
const EMPTY: readonly ConversationPerson[] = [];

export function personName(person: ConversationPerson): string | null {
  return readableName(person.displayName) ?? readableName(person.nickname) ?? readableName(person.owner) ?? null;
}

export function useConversationPeople(read: ReadPeople | undefined): PeopleState & { readonly retry: () => void } {
  const [attempt, setAttempt] = useState(0);
  const [settled, setSettled] = useState<(PeopleState & { read: ReadPeople; attempt: number }) | null>(null);
  useEffect(() => {
    if (!read) return;
    let active = true;
    void read().then(rows => {
      if (active) setSettled({ read, attempt, rows, status: 'ready' });
    }, () => {
      if (active) setSettled({ read, attempt, rows: EMPTY, status: 'error' });
    });
    return () => { active = false; };
  }, [read, attempt]);
  const state: PeopleState = !read ? { status: 'unwired', rows: EMPTY }
    : settled?.read === read && settled.attempt === attempt ? settled : { status: 'loading', rows: EMPTY };
  return { ...state, retry: () => setAttempt(key => key + 1) };
}

/** Names from the member list, by address; read only while a listed person conversation has no name. */
export function usePeopleNames(
  read: ReadPeople | undefined,
  snapshot: Pick<ConnectedChatSnapshot, 'sessions' | 'targets' | 'listing'> | null,
): ReadonlyMap<string, string> {
  const needed = useMemo(() => {
    const people = snapshot?.sessions.map(head => head.peer).filter(peer => peer.startsWith('user:')) ?? [];
    return [...directNames(people, snapshot?.targets ?? [], snapshot?.listing).values()].some(row => !row.named);
  }, [snapshot?.sessions, snapshot?.targets, snapshot?.listing]);
  const { rows } = useConversationPeople(needed ? read : undefined);
  return useMemo(() => new Map(rows.flatMap(row => {
    const name = readableName(row.displayName) ?? readableName(row.nickname);
    return name ? [[`user:${row.owner}`, name] as const] : [];
  })), [rows]);
}
