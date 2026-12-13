import { useEffect, useState } from 'react';
import type { ConversationPerson, ConversationPorts } from '../ports';

type ReadPeople = NonNullable<ConversationPorts['people']>;
type PeopleState = { readonly status: 'unwired' | 'loading' | 'ready' | 'error'; readonly rows: readonly ConversationPerson[] };
const EMPTY: readonly ConversationPerson[] = [];

export function personName(person: ConversationPerson): string | null {
  return person.displayName || person.nickname || person.owner;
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
