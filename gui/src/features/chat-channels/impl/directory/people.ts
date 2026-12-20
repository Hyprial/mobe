import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ConnectedChatPort, ConnectedChatSnapshot } from '../connected-chat-types';
import { matchesLocalInbox, sessionUser } from './user-cell';

export interface VerifiedOrgContact {
  readonly orgId: string;
  readonly uri: string;
  readonly account: string;
  readonly displayName: string;
  readonly loginGeneration: string;
}

export class TemporaryHumanTargets {
  private current?: {
    rows: ReadonlyMap<string, VerifiedOrgContact>;
    localUser: string;
    verify?: (target: VerifiedOrgContact) => Promise<boolean>;
    checking?: boolean;
  };

  private epoch = 0;
  private verifiedInbox?: string;
  private drafting?: TemporaryHumanTargets;

  constructor(private readonly session: () => ConnectedChatPort) {}

  get localUser() {
    const port = this.session();
    return port.isCurrentSession?.() === false ? undefined : sessionUser(port.identity) ?? this.verifiedInbox;
  }

  confirm = async (address?: string) => {
    const port = this.session();
    const epoch = ++this.epoch;
    if (port.targets) return false;
    const valid = await matchesLocalInbox(port, address).catch(() => false);
    if (this.epoch !== epoch || port.isCurrentSession?.() === false) return false;
    this.verifiedInbox = valid ? address : undefined;
    if (!valid || this.current?.localUser !== address) this.current = undefined;
    return valid;
  };

  clear = () => {
    this.epoch += 1;
    this.current = undefined;
    this.verifiedInbox = undefined;
  };

  set = (
    rows: readonly VerifiedOrgContact[], localUser: string, loginGeneration: string,
    verify?: (target: VerifiedOrgContact) => Promise<boolean>,
  ): boolean => {
    this.current = undefined;
    const port = this.session();
    if (port.targets || port.isCurrentSession?.() === false || !port.send || !port.identity
      || !loginGeneration?.trim() || loginGeneration !== port.loginGeneration
      || !isCanonicalUserUri(localUser) || this.localUser !== localUser || !rows.length) return false;
    const contacts = new Map<string, VerifiedOrgContact>();
    const accounts = new Set<string>();
    for (const row of rows) {
      if (row.loginGeneration !== loginGeneration || !isCanonicalUserUri(row.uri)
        || row.uri === localUser || !row.account?.trim() || !row.orgId?.trim() || !row.displayName?.trim()
        || contacts.has(row.uri) || accounts.has(row.account)) return false;
      contacts.set(row.uri, { ...row });
      accounts.add(row.account);
    }
    this.current = { rows: contacts, localUser, verify };
    return true;
  };

  createDraftSelection = () => {
    const picker = new TemporaryHumanTargets(this.session);
    return {
      confirm: picker.confirm,
      clear: picker.clear,
      get localUser() { return picker.localUser; },
      apply: (row: VerifiedOrgContact, generation: string, select: () => void) => {
        const local = picker.localUser;
        if (!local || this.drafting || !picker.set([row], local, generation)) return false;
        this.drafting = picker;
        try {
          select();
          return true;
        } finally {
          this.drafting = undefined;
          picker.clear();
        }
      },
    };
  };

  get(uri: string): VerifiedOrgContact | undefined {
    if (this.drafting) return this.drafting.get(uri);
    const port = this.session();
    const row = this.current?.rows.get(uri);
    return row && row.loginGeneration === port.loginGeneration && this.current?.localUser === this.localUser
      && !port.targets && port.isCurrentSession?.() !== false ? row : undefined;
  }

  async verify(uri: string, read: () => ConnectedChatSnapshot): Promise<boolean> {
    if (this.drafting) return false;
    const before = read();
    const view = this.current;
    const row = this.get(uri);
    if (!row || !view?.verify || view.checking || before.recoveryPending) return false;
    view.checking = true;
    try {
      if (!await view.verify(row) || this.get(uri) !== row) return false;
      const next = read();
      const entry = next.entries[uri];
      return next.activeTargetId === uri && !next.recoveryPending && !entry?.historyRevoked
        && next.drafts[uri] === before.drafts[uri] && next.recapDrafts[uri] === before.recapDrafts[uri]
        && entry?.conversationId === before.entries[uri]?.conversationId && entry?.operation === before.entries[uri]?.operation;
    } catch {
      if (this.current === view) this.clear();
      return false;
    } finally {
      view.checking = false;
    }
  }
}
