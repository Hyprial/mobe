export interface RecapDraft {
  readonly enabled: boolean;
  readonly tags: string;
}

export interface ComposerDrafts {
  readonly drafts: Readonly<Record<string, string>>;
  readonly recapDrafts: Readonly<Record<string, RecapDraft | undefined>>;
}

export function clearAcceptedDraft(current: ComposerDrafts, submitted: ComposerDrafts, id: string): Partial<ComposerDrafts> {
  if (current.drafts[id] !== submitted.drafts[id] || current.recapDrafts[id] !== submitted.recapDrafts[id]) return {};
  return {
    drafts: { ...current.drafts, [id]: '' },
    recapDrafts: { ...current.recapDrafts, [id]: undefined },
  };
}
