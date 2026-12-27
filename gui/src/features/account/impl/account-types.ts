/**
 * Decision record (GUI rework F-d1, 2026-12-08): account, device and login
 * result types moved here from the retired onboarding feature. They describe
 * the sign-in, device-initialisation and logout operations the settings and
 * device pages perform; they carry no first-run wizard state. A refusal known
 * before dispatch (`refusal`) is reported by the consumer, never as a result.
 *
 * Decision update (#2671, 2026-12-24): `authenticated` carries optional
 * `loginExpired` when `onboarding.status` reports that the sign-in has expired
 * while the home remains authenticated.
 */
import type { MethodRefusal } from '../../../client';
import type { AccountCredentialValues } from '../../../components/forms';
import type { AuthCancelResult, AuthOpenResult } from '../../../platform/auth';

export type LoginEnding = 'failed' | 'denied' | 'expired' | 'cancelled' | 'stopped' | 'start-failed';

export type AccountActionResult =
  | { readonly status: 'unauthenticated'; readonly message?: string }
  | {
      readonly status: 'authenticated';
      readonly owner?: string;
      readonly username?: string;
      readonly loginExpired?: boolean;
      readonly message?: string;
    }
  | {
      readonly status: 'failed';
      readonly message: string;
      readonly retryable?: boolean;
      readonly loginEnding?: LoginEnding;
    }
  | { readonly status: 'unknown'; readonly message: string; readonly pendingAuthorization?: AccountProgress | null }
  | { readonly status: 'unavailable'; readonly message?: string; readonly refusal?: MethodRefusal };

export type DeviceActionResult =
  | { readonly status: 'not-ready'; readonly message?: string }
  | {
      readonly status: 'ready';
      readonly message?: string;
    }
  | {
      readonly status: 'failed';
      readonly message: string;
      readonly retryable?: boolean;
    }
  | { readonly status: 'unknown'; readonly message: string }
  | { readonly status: 'unavailable'; readonly message?: string; readonly refusal?: MethodRefusal };

export interface AccountProgress {
  readonly event:
    | 'device'
    | 'authenticated'
    | 'committed'
    | 'unknown';
  readonly verificationUri?: string;
  readonly userCode?: string;
  readonly expiresIn?: number;
  readonly expiresAt?: number;
  readonly interval?: number;
  readonly restarted?: boolean;
  readonly code?: string;
  readonly owner?: string;
  readonly openAvailable?: boolean;
  readonly openOpened?: boolean;
  readonly openError?: string;
  readonly openRetryable?: boolean;
}

export interface AccountSnapshot {
  readonly account: AccountActionResult;
  readonly device: DeviceActionResult;
  readonly pendingLogin?: { readonly operationId: string };
  readonly endedLogins?: readonly { readonly operationId: string; readonly ending: LoginEnding }[];
}

export interface AccountLogoutResult {
  readonly status: 'logged-out' | 'failed' | 'unknown';
  readonly message?: string;
  readonly refusal?: MethodRefusal;
  readonly snapshot?: AccountSnapshot;
  /** The server's typed failure code, kept verbatim (never remapped locally). */
  readonly code?: string;
  /** Login-owned artifacts the server really removed, when it reported them. */
  readonly removed?: readonly string[];
  readonly nextAction?: 'inspect' | 'login' | 'poll';
}

export type AccountEntryMode = 'login' | 'register';

export interface LoginAttemptOptions {
  readonly signal?: AbortSignal;
  /** The accepted operation ID, or null when no new login was started. */
  readonly onOperation?: (id: string | null) => void;
}

export interface AccountActions {
  /** The account shown until the first `getAccountState` answers; absent where nothing is known before it. */
  readonly openingAccount?: AccountActionResult;
  /** Public state only; never returns access/refresh tokens. */
  readonly getAccountState?: () => Promise<AccountSnapshot>;
  readonly readLoginOperation?: (operationId: string) => Promise<AccountActionResult>;
  readonly subscribeAccountProgress?: (listener: (progress: AccountProgress) => void) => () => void;
  readonly cancelAccount?: (operationId?: string) => Promise<AuthCancelResult>;
  /** Synchronous: the refusal a login or cancellation would meet, known before any side effect starts. */
  readonly loginRefusal?: () => MethodRefusal | null;
  readonly cancelRefusal?: () => MethodRefusal | null;
  /** Present only when the native host owns a controlled system-browser opener. */
  readonly openAuthorization?: () => Promise<AuthOpenResult>;
  readonly authenticateAccount?: (
    values: AccountCredentialValues,
    mode: AccountEntryMode,
    options?: LoginAttemptOptions,
  ) => Promise<AccountActionResult>;
  readonly initializeDevice?: () => Promise<DeviceActionResult>;
  readonly logoutAccount?: () => Promise<AccountLogoutResult>;
}
