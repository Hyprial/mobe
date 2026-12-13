/*
 * Decision record (PR 1f/F6): an account action set has no fallback factory;
 * a port the composition lacks is simply absent. Tests build exactly the ports
 * they exercise through this helper, so a missing port is visible in the test.
- GUI rework F-d1 (2026-12-08): the helper typed the first-run wizard's action
  set. The wizard is deleted; the account actions that remain are the ones the
  settings page uses, and the helper was renamed with them.
 */
import type { AccountActions } from '../../src/features/account';

export function stubAccountActions(overrides: AccountActions = {}): AccountActions {
  return { ...overrides };
}
