/**
 * The browser mock replaces the same-origin host as well as its upstream.
 * Keep the private reply on the view, consume its receipt before relaying,
 * and only expose results verified against this call. All business replies
 * still come from the projected contract. See contract/gui-session/README.md.
 */

import type { MockResponse } from './respond.ts';

type Params = Record<string, unknown>;
type Turn = {
  recipient: unknown;
  org: unknown;
  document: string;
  replyId: string;
  conversationId: string;
  expiresAt: number;
  receipt?: string;
};

const TARGET = ['action', 'org', 'recipient'];
const TURN = ['document', 'replyId'];
const SEND = [...TARGET, 'operation', 'text'];
const STATUS = ['none', 'unknown', 'pending', 'approved', 'revoked', 'expired'];
const REPLY = ['ok', 'phase', 'document', 'replyId', 'conversationId', 'messageId'];

function exactly(body: Params, keys: string[]): boolean {
  return Object.keys(body).length === keys.length && keys.every((key) => Object.hasOwn(body, key));
}

function hex(id: unknown): id is string {
  return typeof id === 'string' && /^[0-9a-f]{32}$/.test(id);
}

export class PrivateReplyRefusal extends Error {
  readonly relayed: boolean;

  constructor(relayed: boolean) {
    super(relayed ? 'Cannot verify the private reply.' : 'Check the current private reply again.');
    this.relayed = relayed;
  }
}

function requireLocal(condition: unknown): asserts condition {
  if (!condition) throw new PrivateReplyRefusal(false);
}

function verify(condition: unknown): asserts condition {
  if (!condition) throw new PrivateReplyRefusal(true);
}

function validStatus(value: Params): boolean {
  if (value.phase === 'consumed') {
    return exactly(value, ['ok', 'phase', 'groupId']) && typeof value.groupId === 'string' && /^g\.[a-z2-7]{26}$/.test(value.groupId);
  }
  return exactly(value, ['ok', 'phase']) && typeof value.phase === 'string' && STATUS.includes(value.phase);
}

export class PrivateReplyView {
  private current?: Turn;

  request(params: Params, now: () => number, relay: (body: Params) => MockResponse): MockResponse {
    const { action } = params;
    const turn = this.current;
    const matches = turn && turn.recipient === params.recipient && turn.org === params.org
      && turn.document === params.document && turn.replyId === params.replyId;
    let previous: Turn | undefined;
    if (action === 'send') {
      requireLocal(hex(params.operation) && typeof params.text === 'string');
      if (!exactly(params, SEND)) {
        requireLocal(exactly(params, [...SEND, ...TURN]) && matches && turn.receipt && now() < turn.expiresAt);
        previous = turn;
      }
    } else if (action === 'result') {
      requireLocal(exactly(params, TARGET) || exactly(params, [...TARGET, ...TURN]));
    } else {
      requireLocal(exactly(params, [...TARGET, ...TURN]) && matches);
      requireLocal(action === 'forget' || (action === 'displayed' && !turn.receipt && now() < turn.expiresAt));
    }

    if (action !== 'result') this.current = undefined;
    const response = relay(previous ? { ...params, receipt: previous.receipt } : params);
    const { payload } = response;
    verify(!Object.hasOwn(payload, 'receipt'));
    if (response.status !== 200 || payload.ok !== true) {
      verify(payload.ok === false && !Object.hasOwn(payload, 'result'));
      return response;
    }
    const value = payload.result;
    verify(value !== null && typeof value === 'object' && !Array.isArray(value));
    const result = value as Params;
    verify(result.ok === true);
    if (result.phase === 'invalid') {
      verify(exactly(result, ['ok', 'phase']));
    } else if (action === 'result') {
      verify(validStatus(result));
    } else if (action === 'forget') {
      verify(exactly(result, ['ok', 'phase']) && result.phase === 'forgotten');
    } else if (action === 'displayed') {
      verify(turn && now() < turn.expiresAt && result.phase === 'displayed'
        && exactly(result, ['ok', 'phase', 'receipt']) && hex(result.receipt));
      const { receipt, ...visible } = result;
      this.current = { ...turn, receipt };
      return { ...response, payload: { ...payload, result: visible } };
    } else {
      this.sent(params, previous, result, now());
    }
    return response;
  }

  private sent(params: Params, previous: Turn | undefined, result: Params, now: number) {
    const { phase, replyId, messageId, document, conversationId, expiresAt } = result;
    if (phase === 'ordinary') {
      verify(!previous && exactly(result, ['ok', 'phase']));
      return;
    }
    verify(messageId === params.operation && hex(replyId) && replyId !== messageId
      && typeof document === 'string' && /^c\.[a-z2-7]{26}$/.test(document)
      && typeof conversationId === 'string' && /^dc\.[a-z2-7]{26}$/.test(conversationId));
    if (previous) {
      verify(previous.document === document && previous.conversationId === conversationId);
      if (params.text === '确认' || params.text === '确认加入') {
        verify(exactly(result, REPLY) && (phase === 'pending' || phase === 'unknown') && replyId === previous.replyId);
        return;
      }
    }
    verify(exactly(result, [...REPLY, 'expiresAt']) && typeof expiresAt === 'number'
      && Number.isInteger(expiresAt) && expiresAt > now && replyId !== previous?.replyId);
    if (phase === 'prompt' || phase === 'offered') {
      this.current = { org: params.org, recipient: params.recipient, document, conversationId, replyId, expiresAt };
    } else {
      verify(phase === 'canceled' || phase === 'unavailable');
    }
  }
}
