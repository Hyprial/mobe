/**
 * Verify the single signed-in member against onboarding.status.userCell.
 * The wire identity is subject_cell_id("user", uid) in contract/identity/user-cell.md.
 * Keep this projection in sync with kernel/impl/primitives/uri.py.
 */
import { isCanonicalUserUri } from '../../../../lib/user-address';
import type { ConnectedChatPort } from '../connected-chat-types';

export function sessionUser(actor?: string): string | undefined {
  const address = actor?.startsWith('u.') ? 'user:' + actor : actor;
  return isCanonicalUserUri(address) ? address : undefined;
}

async function userCellId(uid: string) {
  const utf8 = new TextEncoder();
  const prefix = utf8.encode('mobe-cell-id-v1\0subject\0');
  const kind = utf8.encode('user');
  const subject = utf8.encode(uid);
  const frame = new Uint8Array(prefix.length + kind.length + subject.length + 8);
  frame.set(prefix);
  const lengths = new DataView(frame.buffer);
  lengths.setUint32(prefix.length, kind.length);
  frame.set(kind, prefix.length + 4);
  lengths.setUint32(prefix.length + 4 + kind.length, subject.length);
  frame.set(subject, frame.length - subject.length);
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', frame), 0, 16);
  const alphabet = 'abcdefghijklmnopqrstuvwxyz234567';
  let value = 'c.';
  let buffer = 0;
  let bits = 0;
  for (const byte of digest) {
    buffer = (buffer << 8) | byte;
    bits += 8;
    while (bits >= 5) {
      bits -= 5;
      value += alphabet[(buffer >>> bits) & 31];
    }
  }
  return value + alphabet[(buffer << (5 - bits)) & 31];
}

export async function matchesLocalInbox(port: ConnectedChatPort, address: string | undefined) {
  if (!isCanonicalUserUri(address) || !port.identity || !port.loginGeneration || port.isCurrentSession?.() === false) return false;
  const direct = sessionUser(port.identity);
  if (direct) return direct === address;
  if (!port.login || !port.identity.startsWith('user:') || port.identity.startsWith('user:u.')) return false;
  const login = await port.login();
  return login.ok === true && login.phase === 'serving' && login.authenticated === true && Boolean(login.owner)
    && 'user:' + login.owner === port.identity && Boolean(login.userCell?.cellId)
    && login.userCell?.cellId === await userCellId(address.slice(5));
}
