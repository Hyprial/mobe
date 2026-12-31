import type { RecapDraft } from './composer-draft';

type Address = readonly ['group', string] | readonly ['direct', string, string]
  | readonly ['publication', string, string?];
type Vault = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
type Draft = { text: string; recap?: RecapDraft; proof?: string; root?: string };

const KEY = 'mobe.chat.drafts.v1';
const LIMIT = 256 * 1024;
const WARNING = '当前输入仍可发送，但刷新后可能无法恢复草稿。';

function validAddress(value: unknown): value is Address {
  return Array.isArray(value) && value.every(item => typeof item === 'string' && item.length > 0 && item.length <= 2048)
    && ((value[0] === 'group' && value.length === 2) || (value[0] === 'direct' && value.length === 3)
      || (value[0] === 'publication' && (value.length === 2 || value.length === 3)));
}

function accessId(id: string): string {
  const address: Address = JSON.parse(id);
  return address[0] === 'publication' ? JSON.stringify(['group', address[1]]) : id;
}

function draft(text: unknown, recap?: RecapDraft): Draft | undefined {
  if (typeof text !== 'string' || text.length > 64 * 1024) return undefined;
  if (recap !== undefined && (!recap || typeof recap.enabled !== 'boolean'
    || typeof recap.tags !== 'string' || recap.tags.length > 4096)) return undefined;
  if (recap && (recap.enabled || recap.tags)) return { text, recap: { enabled: recap.enabled, tags: recap.tags } };
  return text ? { text } : undefined;
}

export class TabDrafts {
  private records = new Map<string, Draft>();
  private allowed = new Set<string>();
  private pending = new Map<string, symbol>();
  private admissions = new Map<string, { key: string; readable: boolean; account?: string }>();
  private account?: string;
  private roots = new Map<string, string>();
  private resumed = new Set<(group: string) => void>();
  private active = true;
  private suspended = false;
  private contexts = new Map<string, string>();
  private editing = new Map<string, string | undefined>();
  private checks = new Set<() => void>();
  private removals = new Set<(address?: Address) => void>();
  notice?: string;

  constructor(private storage: Vault, private scope: string, resume: boolean, readonly verifyOnResume = false,
    private authorizeOwner?: (owner: string) => boolean) {
    try {
      const raw = storage.getItem(KEY);
      if (raw === null) return;
      const parsed = resume && scope && raw.length <= LIMIT ? JSON.parse(raw) : null;
      if (parsed?.scope !== scope || !Array.isArray(parsed.items)) {
        this.erase();
        return;
      }
      for (const item of parsed.items) {
        if (!Array.isArray(item) || !validAddress(item[0])) continue;
        const record = draft(item[1]?.text, item[1]?.recap);
        if (!record) continue;
        if (verifyOnResume) {
          if (typeof item[1].proof !== 'string' || !item[1].proof) continue;
          record.proof = item[1].proof;
          const root = item[1].root;
          if (item[0][0] === 'group' && validAddress(['group', root]) && root !== item[0][1]) {
            record.root = root;
          }
        }
        this.records.set(JSON.stringify(item[0]), record);
      }
      this.flush();
    } catch {
      this.notice = WARNING;
      this.records.clear();
      this.erase();
    }
  }

  get localOwner() {
    return this.account;
  }

  get identified() {
    return this.active && (!this.authorizeOwner || !!this.account);
  }

  confirmOwner(owner: string | undefined): void {
    if (!this.active || !this.verifyOnResume || owner === this.account) return;
    if (!owner || (this.authorizeOwner && !this.authorizeOwner(owner))) {
      this.retire(true);
      return;
    }
    this.account = owner;
    this.checks.forEach(notify => notify());
  }

  onDiscard(listener: (address?: Address) => void): void {
    if (this.active) this.removals.add(listener);
  }

  onGroupResume(listener: (group: string) => void): void {
    if (this.active) this.resumed.add(listener);
  }

  linkGroup(conversation: string, root: string, local?: string): void {
    if (!this.active || !this.verifyOnResume || !root || !conversation) return;
    if (conversation !== root) {
      const previous = this.roots.get(conversation);
      this.roots.set(conversation, root);
      if ((previous && previous !== root) || !this.allowed.has(JSON.stringify(['group', root]))) {
        this.setGroupAccess(conversation, undefined, false);
        return;
      }
    }
    if (local) this.setGroupAccess(conversation, local, true);
    else if (conversation !== root) {
      const grant = this.admissions.get(JSON.stringify(['group', root]));
      if (grant) this.setGroupAccess(conversation, grant.key, grant.readable, grant.account);
    }
  }

  discardGroup(group: string, related?: ReadonlySet<string>): void {
    if (!this.active) return;
    const ids = new Set(related);
    ids.add(group);
    const root = this.roots.get(group) ?? this.records.get(JSON.stringify(['group', group]))?.root;
    if (root) ids.add(root);
    for (const [topic, parent] of this.roots) if (ids.has(parent)) ids.add(topic);
    for (const [key, record] of this.records) {
      if (record.root && ids.has(record.root)) ids.add(JSON.parse(key)[1]);
    }
    for (const conversation of ids) {
      const id = JSON.stringify(['group', conversation]);
      this.roots.delete(conversation);
      this.admissions.delete(id);
      this.records.delete(id);
      this.editing.delete(id);
      this.contexts.delete(id);
      this.pending.delete(id);
    }
    this.flush();
    for (const id of ids) this.removals.forEach(notify => notify(['group', id]));
    this.checks.forEach(notify => notify());
  }

  groupAccess(group: string, key: string | undefined, readable: boolean, account?: string): void {
    this.setGroupAccess(group, key, readable, account);
    for (const [conversation, root] of this.roots) {
      if (root === group) this.setGroupAccess(conversation, key, readable, account);
    }
  }

  private setGroupAccess(group: string, key: string | undefined, readable: boolean, account?: string): void {
    if (!this.active) return;
    const address = ['group', group] as const;
    const id = JSON.stringify(address);
    const old = this.admissions.get(id);
    if (old && old.key === key && old.readable === readable && old.account === account) return;
    if (!key && !old && !this.allowed.has(id)
      && ![...this.records.keys()].some(target => accessId(target) === id)) return;
    if (key) this.admissions.set(id, { key, readable, account });
    else this.admissions.delete(id);
    const revoked = !key || (old ? old.key !== key || old.account !== account : !readable);
    const targets = [...this.records.keys()].filter(target => accessId(target) === id);
    const cached = targets.length > 0;
    if (revoked) {
      targets.forEach(target => this.records.delete(target));
      this.editing.delete(id);
      this.contexts.delete(id);
    }
    if (!key) this.allowed.delete(id);
    if (revoked || (!readable && old?.readable)) {
      for (const target of this.pending.keys()) if (accessId(target) === id) this.pending.delete(target);
      this.removals.forEach(notify => notify(address));
    }
    if (cached && (revoked || old)) this.flush();
    if (this.verifyOnResume && readable) this.checkProof(address);
    this.checks.forEach(notify => notify());
    if (!revoked && readable && (old?.readable === false || this.verifyOnResume) && cached && this.allowed.has(id)) {
      this.resumed.forEach(notify => notify(group));
    }
  }

  confirmConversation(address: Address, organization: string, documentId: string): void {
    if (!this.identified || !this.verifyOnResume || !validAddress(address)) return;
    const id = JSON.stringify(address);
    if (!this.allowed.has(id) || !organization || !documentId) return;
    const context = JSON.stringify([this.account, organization, documentId]);
    if (this.contexts.get(id) === context) return;
    this.contexts.set(id, context);
    this.checkProof(address);
    this.checks.forEach(notify => notify());
  }

  watchVerification = (notify: () => void) => {
    this.checks.add(notify);
    return () => { this.checks.delete(notify); };
  };

  verified(address: Address, organization: string, documentId: string): boolean {
    const id = JSON.stringify(address);
    return this.active && !this.suspended && this.allowed.has(id)
      && this.contexts.get(id) === JSON.stringify([this.account, organization, documentId])
      && !!this.proof(address);
  }

  keepEdit(address: Address, text?: string, recap?: RecapDraft): void {
    if (this.editing.has(JSON.stringify(address)) && this.proof(address)) this.save(address, text ?? '', recap);
  }

  private proof(address: Address): string | undefined {
    const id = JSON.stringify(address);
    const context = this.contexts.get(id);
    if (!context || !this.identified) return;
    if (address[0] === 'direct') return context;
    const membership = this.admissions.get(id);
    if (membership?.readable && (!this.verifyOnResume || !membership.account || membership.account === this.account)) {
      return JSON.stringify([context, membership.key]);
    }
  }

  private checkProof(address: Address) {
    const id = JSON.stringify(address);
    const prior = this.records.get(id)?.proof ?? this.editing.get(id);
    const proof = this.proof(address);
    if (!prior || !proof || prior === proof) return;
    this.editing.delete(id);
    this.records.delete(id);
    this.pending.delete(id);
    this.flush();
    this.removals.forEach(notify => notify(address));
  }

  private hidden(id: string): boolean {
    const key = accessId(id);
    const grant = this.admissions.get(key);
    return !!grant && (!grant.readable || !this.allowed.has(key));
  }

  allow(
    sessions: readonly { peer: string; conversationId: string }[],
    groups: readonly { conversationId: string }[],
  ): void {
    if (!this.active) return;
    const previous = this.allowed;
    this.allowed = new Set([
      ...sessions.map(s => JSON.stringify(['direct', s.peer, s.conversationId])),
      ...groups.map(g => JSON.stringify(['group', g.conversationId])),
    ]);
    for (const [topic, root] of this.roots) {
      if (!this.allowed.has(JSON.stringify(['group', root]))) this.setGroupAccess(topic, undefined, false);
      if (!this.allowed.has(JSON.stringify(['group', topic]))) this.roots.delete(topic);
    }
    let changed = false;
    for (const id of previous) {
      if (this.allowed.has(id)) continue;
      this.contexts.delete(id);
      this.editing.delete(id);
      const grant = this.admissions.get(id);
      if (grant) grant.readable = false;
      this.removals.forEach(notify => notify(JSON.parse(id)));
    }
    for (const id of this.pending.keys()) if (!this.allowed.has(accessId(id))) this.pending.delete(id);
    for (const id of this.records.keys()) {
      const key = accessId(id);
      if (!this.allowed.has(key) && !this.admissions.has(key)) this.records.delete(id);
      else if (previous.has(key) === this.allowed.has(key)) continue;
      changed = true;
    }
    if (changed) this.flush();
    this.checks.forEach(notify => notify());
  }

  read(address: Address): Draft | undefined {
    if (this.suspended) return;
    const id = JSON.stringify(address);
    const record = this.records.get(id);
    if (this.verifyOnResume && (!record?.proof || record.proof !== this.proof(address))) return;
    return this.allowed.has(accessId(id)) && !this.hidden(id) ? record : undefined;
  }

  save(address: Address, text: string, recap?: RecapDraft): void {
    const id = JSON.stringify(address);
    if (!this.active || this.suspended || !this.allowed.has(accessId(id)) || this.hidden(id) || !validAddress(address)) return;
    this.pending.delete(id);
    const previous = this.records.get(id)?.proof;
    this.records.delete(id);
    const record = draft(text, recap);
    if (this.verifyOnResume && record) {
      if (address[0] === 'group') record.root = this.roots.get(address[1]);
      record.proof = this.proof(address);
      if (!record.proof) {
        if (!this.editing.has(id)) this.editing.set(id, previous);
        return this.flush();
      }
    }
    this.editing.delete(id);
    if (record) this.records.set(id, record);
    else if (text || recap?.tags) this.notice = WARNING;
    this.flush();
  }

  sending(address: Address) {
    const id = JSON.stringify(address);
    const record = this.read(address);
    const token = Symbol();
    if (record) {
      this.pending.set(id, token);
      this.records.delete(id);
      this.flush();
    }
    return (status: string) => {
      if (!record || this.pending.get(id) !== token) return;
      this.pending.delete(id);
      if (this.verifyOnResume && record.proof !== this.proof(address)) return;
      if (this.suspended) {
        if (status === 'not-started' && this.allowed.has(id) && !this.hidden(id)) {
          this.records.set(id, record);
          this.flush();
        }
        return;
      }
      if (status === 'refused' || status === 'not-started') this.save(address, record.text, record.recap);
    };
  }

  suspend(): void {
    this.suspended = true;
    this.checks.clear();
    this.removals.clear();
    this.resumed.clear();
  }

  retire(clear: boolean): void {
    if (!this.active) return;
    this.active = false;
    this.records.clear();
    this.pending.clear();
    this.allowed.clear();
    this.admissions.clear();
    this.account = undefined;
    this.roots.clear();
    this.contexts.clear();
    this.editing.clear();
    this.checks.forEach(notify => notify());
    this.checks.clear();
    this.resumed.clear();
    if (clear) {
      this.erase();
      this.removals.forEach(notify => notify());
    }
    this.removals.clear();
  }

  static clear(storage: Vault): boolean {
    try {
      storage.removeItem(KEY);
      return true;
    } catch {
      return false;
    }
  }

  private erase(): void {
    if (!TabDrafts.clear(this.storage)) {
      this.notice = WARNING;
      this.retire(false);
    }
  }

  private flush(): void {
    if (!this.records.size) return this.erase();
    const rows: string[] = [];
    let budget = LIMIT - JSON.stringify(this.scope).length - 48;
    for (const [id, record] of [...this.records].reverse()) {
      const row = JSON.stringify([JSON.parse(id), record]);
      if (row.length + 1 > budget) {
        this.records.delete(id);
        this.notice = WARNING;
      } else {
        budget -= row.length + 1;
        if (!this.hidden(id)) rows.push(row);
      }
    }
    if (!rows.length) return this.erase();
    try {
      this.storage.setItem(KEY, `{"scope":${JSON.stringify(this.scope)},"items":[${rows.reverse().join(',')}]}`);
    } catch {
      this.notice = WARNING;
      this.erase();
    }
  }
}
