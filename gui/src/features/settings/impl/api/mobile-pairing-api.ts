/**
 * Decision record (#1478 phone pairing on the PC GUI, 2026-12-20):
 * - Single GUI adapter for mobile.pair.create/status/confirm/reject/revoke, built from the admitted connection outside
 *   views and guarded by methodAccess. Absent when status or create is refused; confirm and revoke are optional
 *   so a read-only catalog still lists phones.
 * - The daemon owns the pairing session and the QR payload (`pairingLink`); this adapter only forwards and
 *   narrows results. Errors keep the daemon code and dispatch so the view can say whether a write happened.
 */
import { ClientError, accessRefusal, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import { noticesFor } from '../mobile-pairing/pairing-notice';
import type {
  MobilePairConfirmResult,
  MobilePairCreateResult,
  MobilePairRejectResult,
  MobilePairRevokeResult,
  MobilePairStatusResult,
} from '../../../../client/generated/types';

export type MobilePairingSession = Readonly<MobilePairCreateResult>;
export type MobilePairingStatus = Readonly<MobilePairStatusResult>;
export type MobilePhone = MobilePairStatusResult['bindings'][number];
export type MobilePendingPhone = NonNullable<MobilePairStatusResult['pending']>;

export class MobilePairingError extends Error {
  constructor(
    readonly code: string,
    readonly dispatch: 'not-dispatched' | 'dispatched' | 'unknown',
    readonly method: string,
  ) {
    super(`${code}: ${method}`);
    this.name = 'MobilePairingError';
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

export interface MobilePairingApi {
  readonly notices?: ReturnType<typeof noticesFor>;
  readonly create: () => Promise<MobilePairingSession>;
  readonly status: (signal?: AbortSignal) => Promise<MobilePairingStatus>;
  readonly confirm?: (clientPublic: string, pairingId?: string) => Promise<Readonly<MobilePairConfirmResult>>;
  readonly reject?: (clientPublic: string, pairingId: string) => Promise<Readonly<MobilePairRejectResult>>;
  readonly revoke?: (bindingId: string) => Promise<Readonly<MobilePairRevokeResult>>;
}

export interface MobilePairingApiInput {
  readonly client: Pick<GeneratedClient, 'mobile'>;
  readonly methodAccess?: MethodAccess;
}

function normalize(error: unknown, method: string): MobilePairingError {
  if (error instanceof MobilePairingError) return error;
  if (error instanceof ClientError) return new MobilePairingError(error.code, error.dispatch, method);
  return new MobilePairingError('UNKNOWN', 'unknown', method);
}

async function call<T>(method: string, run: () => Promise<T>, check: (value: T) => boolean): Promise<T> {
  let value: T;
  try {
    value = await run();
  } catch (error) {
    throw normalize(error, method);
  }
  if (!check(value)) throw new MobilePairingError('MOBILE_PAIRING_RESULT_INVALID', 'dispatched', method);
  return value;
}

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null;

export function createMobilePairingApi(input: MobilePairingApiInput): MobilePairingApi | undefined {
  const pair = input.client.mobile?.pair;
  const open = (method: string, fn: unknown) => typeof fn === 'function' && accessRefusal(input.methodAccess, method) === null;
  if (!pair || !open('mobile.pair.status', pair.status) || !open('mobile.pair.create', pair.create)) return undefined;
  const notices = noticesFor(input.client);
  return {
    notices,
    create: () => notices.created(call('mobile.pair.create', () => pair.create({}),
      (r) => isObject(r) && typeof r.pairingLink === 'string' && typeof r.shortCode === 'string')),
    status: (signal) => notices.observe(call('mobile.pair.status', () => pair.status({}, signal ? { signal } : undefined),
      (r) => isObject(r) && Array.isArray(r.bindings))),
    ...(open('mobile.pair.confirm', pair.confirm) ? {
      confirm: (clientPublic: string, pairingId?: string) => notices.decided(pairingId, call('mobile.pair.confirm',
        () => pair.confirm(pairingId === undefined ? { clientPublic } : { clientPublic, pairingId }),
        (r) => isObject(r) && r.status === 'confirmed' && r.clientPublic === clientPublic)),
    } : {}),
    ...(open('mobile.pair.reject', pair.reject) ? {
      reject: (clientPublic: string, pairingId: string) => notices.decided(pairingId, call('mobile.pair.reject',
        () => pair.reject({ clientPublic, pairingId }),
        (r) => isObject(r) && r.rejected === true && r.pairingId === pairingId)),
    } : {}),
    ...(open('mobile.pair.revoke', pair.revoke) ? {
      revoke: (bindingId: string) => call('mobile.pair.revoke', () => pair.revoke({ bindingId }), (r) => isObject(r) && r.revoked === true),
    } : {}),
  };
}
