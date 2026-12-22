import type { ChatSendOutcome, ConnectedChatSnapshot, GroupAdminApi } from '../../../chat-channels';
import type { OrgDomainSnapshot } from '../../../org';
import type { ComposerSendOptions } from '../chat-view-model';

export type Request = NonNullable<GroupAdminApi['reception']>;
type Response = Awaited<ReturnType<Request>>;
type Scope = { org: string; recipient: string };
type Entry = ConnectedChatSnapshot['entries'][string];
type Reference = { document: string; replyId: string };
type Turn = Reference & {
  conversationId: string;
  operation: string;
  question: string;
  expires: number;
  phase: 'prompt' | 'offered';
  shown?: Promise<boolean>;
};
export type Progress = { phase: Response['phase']; groupId?: string; checking?: boolean; ref?: Reference; initialFailure?: boolean };

const changed = '本次核对已失效，请重新说明要加入的群。';
const unknown = '提交结果待核对。请先让创建者核对本次申请。';
const checkFirst = '请先核对申请进度，本次未发送。';
const cancel = new Set(['取消', '不加入', '不想加入', '不用了', '不', '否', '算了', '先不加入']);
const confirm = new Set(['确认', '确认加入']);

export function selectedOrg(
  state: ConnectedChatSnapshot, directory: OrgDomainSnapshot, actor: string, peer: string, selected?: string,
) {
  const targets = state.targets.filter(row => row.kind === 'agent' && row.id === peer);
  if (state.status !== 'ready' || state.targetRefresh?.status === 'error' || targets.length !== 1
    || directory.status !== 'ready' || directory.readError || !actor) return;
  const target = targets[0];
  const orgs = target.orgs ?? [];
  const org = selected ?? (orgs.length === 1 ? orgs[0] : undefined);
  if (!org) return;
  const status = directory.orgAgentDirectoryStatus?.[org];
  if (!orgs.includes(org) || (status !== 'ok' && status !== 'partial')
    || !directory.orgs?.some(row => row.id === org && row.lifecycle === 'active')) return;
  const rows = directory.orgAgentDirectory?.[org]?.filter(row => row.chatTargetId === peer);
  const [, owner, device, id] = peer.split(':');
  if (rows?.length !== 1 || !target.agentId || target.agentId !== id || rows[0].id !== id
    || rows[0].machineLabel !== device || rows[0].ownerLabel !== 'user:' + owner
    || rows[0].mine || actor === 'user:' + owner || actor === owner
    || directory.details[org]?.agents?.some(row => row.chatTargetId === peer && row.mine)) return;
  return org;
}

export function progressText(progress: Progress, state: ConnectedChatSnapshot) {
  switch (progress.phase) {
    case 'pending': return '申请已提交，等待创建者审批。尚未加入群聊。';
    case 'approved': return '创建者已批准，正在等待执行。尚未加入群聊。';
    case 'consumed': return state.groups.some(group => group.conversationId === progress.groupId)
      ? '已核实入群记录，群聊已出现在会话列表中。' : '入群已执行，尚未在本机列表中看到群聊。';
    case 'expired': return '预批已过期。如需入群，请重新核对。';
    case 'revoked': return '本次申请未获准或已撤销。';
    case 'unknown': return unknown;
    case 'invalid': return changed;
  }
}

function visiblePage() {
  return document.visibilityState !== 'hidden';
}

function original(turn: Turn, entry: Entry | undefined, recipient: string) {
  if (entry?.historyStatus !== 'ready' || entry.historyError || entry.historyRevoked || !entry.recordAvailable
    || entry.documentId !== turn.document || entry.conversationId !== turn.conversationId) return false;
  const question = entry.messages.at(-2);
  const last = entry.messages.at(-1);
  return question?.id === turn.operation && question.author === 'user' && question.text === turn.question
    && last?.id === turn.replyId && last.author === 'assistant' && last.authorId === recipient && !!last.text
    && [question, last].every(row => row.targetId === recipient && !row.delivery && !row.bodyNotRecorded
      && !row.membershipEvent && row.blockKind !== 'recap' && row.editedAtMs === undefined);
}

function reference(turn: Turn): Reference {
  return { document: turn.document, replyId: turn.replyId };
}

function refusal(notice = changed): ChatSendOutcome {
  return { status: 'not-started', reason: 'invalid-intent', notice };
}

export class PrivateExchange {
  private active = false;
  private turn?: Turn;
  private expiry?: ReturnType<typeof setTimeout>;
  private typed?: { text: string; turn?: Turn };
  private version = 0;
  private progress?: Progress;

  constructor(
    private readonly scope: Scope, private readonly call: Request,
    private readonly read: () => Entry | undefined, private readonly notify: (value?: Progress) => void,
    private readonly refresh: () => void,
  ) {}

  start() {
    this.active = true;
    void this.check();
    return () => {
      this.active = false;
      ++this.version;
      this.progress = undefined;
      this.drop();
    };
  }

  private show(progress?: Progress) {
    this.progress = progress;
    if (this.active) this.notify(progress);
  }

  async check() {
    const previous = this.progress;
    if (!this.active || this.turn || previous?.checking) return;
    const mine = ++this.version;
    const ref = previous?.ref;
    const initial = !previous || previous.initialFailure === true;
    this.show({ phase: 'none', ...previous, checking: true });
    try {
      const answer = await this.call({ ...this.scope, action: 'result', ...ref });
      if (!this.active || mine !== this.version) return;
      if (answer.ok && answer.phase === 'none' && initial) {
        this.show();
        return;
      }
      const phase = answer.ok && ['pending', 'approved', 'consumed', 'expired', 'revoked'].includes(answer.phase)
        ? answer.phase : 'unknown';
      this.show({ phase, groupId: answer.groupId, ref });
      if (phase === 'consumed') this.refresh();
    } catch {
      if (this.active && mine === this.version) this.show({ phase: 'unknown', ref, initialFailure: initial });
    }
  }

  private forget(ref: Reference) {
    void this.call({ ...this.scope, action: 'forget', document: ref.document, replyId: ref.replyId }).catch(() => {});
  }

  private drop(consume = false) {
    clearTimeout(this.expiry);
    if (this.turn && !consume) this.forget(this.turn);
    this.turn = undefined;
    this.typed = undefined;
  }

  interrupt() {
    const turn = this.turn;
    const entry = this.read();
    if (!turn || !entry) return;
    if ((entry.conversationId && entry.conversationId !== turn.conversationId)
      || (entry.documentId && entry.documentId !== turn.document)
      || (turn.shown && entry.historyStatus === 'ready' && !original(turn, entry, this.scope.recipient))) {
      this.drop();
      this.show({ phase: 'invalid' });
    }
  }

  visible(rendered: Entry | undefined) {
    const turn = this.turn;
    if (!this.active || !turn || turn.shown || !visiblePage()
      || Date.now() >= turn.expires || !original(turn, rendered, this.scope.recipient)
      || !original(turn, this.read(), this.scope.recipient)) return;
    turn.shown = this.call({ ...this.scope, action: 'displayed', ...reference(turn) })
      .then(answer => answer.ok && answer.phase === 'displayed' && !('receipt' in answer))
      .catch(() => false);
    void turn.shown.then(ok => {
      if (!ok && this.turn === turn) {
        this.drop();
        this.show({ phase: 'invalid' });
      }
    });
  }

  compose(text: string) {
    this.typed = this.active && (!this.turn || this.turn.shown) ? { text, turn: this.turn } : undefined;
  }

  private awaitingResult() {
    return this.progress?.checking || this.progress?.phase === 'unknown';
  }

  classify(text: string, options?: ComposerSendOptions) {
    const prior = this.turn;
    const fresh = this.typed?.text === text && this.typed.turn === prior;
    const explicit = /^(我想进群$|请拉我进|我想加入|请让我加入)/u.test(text);
    const plain = options?.kind !== 'recap' && !options?.tags?.length && text.length <= 220 && !/[\r\n]/.test(text);
    const confirmation = confirm.has(text);
    const possible = explicit || (prior && (cancel.has(text)
      || (prior.phase === 'offered' ? confirmation : !confirmation && !/^(>|转发|引用)/.test(text))));
    if (plain && possible && this.awaitingResult()) return async () => refusal(checkFirst);
    if (!plain || !possible || !fresh) {
      this.drop();
      if (plain && prior && confirmation) return async () => refusal();
      return;
    }
    return () => this.dispatch(text, prior, confirmation);
  }

  private async dispatch(text: string, prior: Turn | undefined, confirmation: boolean): Promise<ChatSendOutcome | null> {
    if (!this.active || this.turn !== prior || !visiblePage()) return refusal();
    if (this.awaitingResult()) return refusal(checkFirst);
    const mine = ++this.version;
    const ref = prior && reference(prior);
    if (prior && (!await prior.shown || !this.active || mine !== this.version || this.turn !== prior
      || !visiblePage() || Date.now() >= prior.expires
      || !original(prior, this.read(), this.scope.recipient))) {
      if (this.turn === prior) this.drop();
      return refusal();
    }
    this.drop(true);
    this.show();
    const operation = crypto.randomUUID().replaceAll('-', '');
    const uncertain = (): ChatSendOutcome => {
      if (this.active && mine === this.version) {
        this.show(confirmation ? { phase: 'unknown', ref } : { phase: 'unknown', initialFailure: true });
      }
      return { status: 'unknown', operationKey: operation, reason: 'dispatch-unknown',
        notice: confirmation ? '' : '未能核实消息是否送达，请先核对原私聊。' };
    };
    try {
      const result = await this.call({ ...this.scope, action: 'send', operation, text, ...ref });
      if (!this.active || mine !== this.version) {
        if (result.document && result.replyId && result.expiresAt) this.forget({ document: result.document, replyId: result.replyId });
        return uncertain();
      }
      if (!result.ok || 'receipt' in result) return uncertain();
      if (result.phase === 'ordinary' && !prior) return null;
      if (result.phase === 'invalid') return refusal();
      const { phase, messageId, document, replyId, conversationId, expiresAt } = result;
      const entry = this.read();
      if (!document || !replyId || !conversationId || messageId !== operation
        || (entry?.documentId && entry.documentId !== document)
        || (entry?.conversationId && entry.conversationId !== conversationId)) return uncertain();
      if (confirmation) {
        if (phase !== 'pending' || !prior || replyId !== prior.replyId) return uncertain();
        this.show({ phase, ref });
      } else if (phase === 'prompt' || phase === 'offered') {
        if (!expiresAt || expiresAt <= Date.now()) return uncertain();
        this.turn = { conversationId, document, operation, replyId, expires: expiresAt, phase, question: text };
        this.expiry = setTimeout(() => {
          this.drop();
          this.show({ phase: 'invalid' });
        }, expiresAt - Date.now());
      } else if (phase !== 'unavailable' && phase !== 'canceled') return uncertain();
      return { status: 'accepted', messageId, conversationId, operationKey: operation, notice: '' };
    } catch {
      return uncertain();
    }
  }
}
