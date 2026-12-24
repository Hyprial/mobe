/**
 * Decision record (#2429, 2026-12-24): the account of a phone paired with this computer.
 *
 * - A paired phone is its user, so it uses the computer's own account actions. Only signing the computer out is left
 *   out: the phone ends its own use by disconnecting.
 * - The handshake names the account before the first status read. That name is shown until the read answers, and the
 *   read decides from then on. The opening account carries no owner: the handshake has the opaque account id, while the
 *   status of an older home may carry a user name, and the shell would take the difference for another account.
 * - An account id is never a name. A user name that is missing or is an id gives way to the handshake name, then to 「我」.
 * - A computer that does not serve the status keeps the fixed account of the handshake and offers no account action.
 */
import { isCanonicalUserUri } from '../../../lib/user-address';
import type { AccountActions, AccountSnapshot } from './account-types';

export interface PairedAccount {
  /** The opaque account id of the handshake. */
  readonly owner: string;
  readonly name?: string;
}

function shownName(value: string | undefined, owner: string): string | undefined {
  const name = value?.trim().replace(/^user:/, '').trim();
  if (!name || name === owner || `u.${name}` === owner) return undefined;
  return isCanonicalUserUri(`user:${name}`) || isCanonicalUserUri(`user:u.${name}`) ? undefined : name;
}

export function createPairedAccountActions(actions: AccountActions, paired: PairedAccount, statusServed: boolean): AccountActions {
  const { logoutAccount: _logout, getAccountState, ...offered } = actions;
  const username = shownName(paired.name, paired.owner) ?? '我';
  if (!statusServed || !getAccountState) {
    const fixed: AccountSnapshot = Object.freeze({
      account: Object.freeze({ status: 'authenticated', owner: paired.owner, username }),
      device: Object.freeze({ status: 'ready' }),
    });
    return Object.freeze({ getAccountState: async () => fixed });
  }
  return Object.freeze({
    ...offered,
    openingAccount: Object.freeze({ status: 'authenticated', username }),
    async getAccountState(): Promise<AccountSnapshot> {
      const snapshot = await getAccountState();
      const { account } = snapshot;
      return account.status === 'authenticated'
        ? { ...snapshot, account: { ...account, username: shownName(account.username, paired.owner) ?? username } }
        : snapshot;
    },
  });
}
