import type { TabDrafts } from './tab-drafts';

export interface RecapDraft {
  readonly enabled: boolean;
  readonly tags: string;
}

export interface ComposerDrafts {
  readonly drafts: Readonly<Record<string, string>>;
  readonly recapDrafts: Readonly<Record<string, RecapDraft | undefined>>;
}

export class DirectDrafts {
  private pending = new Map<string, Set<string>>();
  private saved = new Map<string, { text: string; recap?: RecapDraft }>();

  create(peer: string, draft?: { text: string; recap: RecapDraft }): string {
    const id = crypto.randomUUID();
    const ids = this.pending.get(peer) ?? new Set<string>();
    ids.add(id);
    this.pending.set(peer, ids);
    if (draft) this.saved.set(JSON.stringify([peer, id]), draft);
    return id;
  }

  ids(peer: string) {
    return [...(this.pending.get(peer) ?? [])];
  }

  savedIds(peer: string) {
    const prefix = JSON.stringify([peer]).replace(/]$/, ',');
    const ids: string[] = [];
    for (const key of this.saved.keys()) {
      if (!key.startsWith(prefix)) continue;
      const parsed = JSON.parse(key) as [string, unknown];
      if (typeof parsed[1] === 'string') ids.push(parsed[1]);
    }
    return ids;
  }

  read(peer: string, id: string) {
    return this.saved.get(JSON.stringify([peer, id]));
  }

  storedFor(
    peer: string, defaultId: string | undefined, currentId: string | null | undefined,
    listed: (id: string) => boolean, store?: TabDrafts,
  ): ComposerDrafts & { conversationId?: string; ambiguous?: boolean } {
    const ids = new Set([defaultId, currentId, ...this.savedIds(peer), ...this.ids(peer)]);
    let found: (ComposerDrafts & { conversationId: string }) | undefined;
    for (const id of ids) {
      if (!id || (id !== defaultId && !listed(id))) continue;
      const draft = this.read(peer, id) ?? store?.read(['direct', peer, id]);
      if (!draft) continue;
      if (found) return { drafts: {}, recapDrafts: {}, ambiguous: true };
      found = { conversationId: id, drafts: { [peer]: draft.text }, recapDrafts: { [peer]: draft.recap } };
    }
    return found ?? { conversationId: defaultId, drafts: {}, recapDrafts: {} };
  }

  clearSubmitted(peer: string, id: string, submitted: ComposerDrafts) {
    const key = JSON.stringify([peer, id]);
    const saved = this.saved.get(key);
    if (saved && saved.text === submitted.drafts[peer] && saved.recap === submitted.recapDrafts[peer]) {
      this.saved.delete(key);
    }
  }

  forget(peer?: string, id?: string) {
    if (peer && id) this.saved.delete(JSON.stringify([peer, id]));
    else {
      this.pending.clear();
      this.saved.clear();
    }
  }

  listed(peer: string, id: string) {
    this.pending.get(peer)?.delete(id);
  }

  switchTo(state: ComposerDrafts, peer: string, from: string | null, to: string | null): Partial<ComposerDrafts> {
    if (from === to) return {};
    const key = (id: string | null) => JSON.stringify([peer, id]);
    const text = state.drafts[peer] ?? '';
    const recap = state.recapDrafts[peer];
    if (text || recap) this.saved.set(key(from), { text, recap });
    else this.saved.delete(key(from));
    const restore = this.saved.get(key(to));
    this.saved.delete(key(to));
    return {
      drafts: { ...state.drafts, [peer]: restore?.text ?? '' },
      recapDrafts: { ...state.recapDrafts, [peer]: restore?.recap },
    };
  }
}

export function clearAcceptedDraft(current: ComposerDrafts, submitted: ComposerDrafts, id: string): Partial<ComposerDrafts> {
  if (current.drafts[id] !== submitted.drafts[id] || current.recapDrafts[id] !== submitted.recapDrafts[id]) return {};
  return {
    drafts: { ...current.drafts, [id]: '' },
    recapDrafts: { ...current.recapDrafts, [id]: undefined },
  };
}
