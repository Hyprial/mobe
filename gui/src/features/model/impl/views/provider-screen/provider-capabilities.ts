/**
 * Decision record (ppx-p4-view, 2026-12-12):
 * - Compact capability helpers directly over generated `UserProviderCatalogResult`.
 * - `catalog === undefined` is legacy no-catalog mode (port-gated manual actions allowed, switches disabled).
 * - `catalog === null` is a pending or failed read on a modern daemon (denies target mutations and credential
 *   collection until refresh; never downgrades missing authority into legacy).
 * - Loaded `catalog` enforces exact per-row and per-child capabilities and fails closed for unlisted rows.
 */
import type { UserProviderCatalogResult } from '../../../../../client/generated/types';
import type { AddMethod } from '../../provider-keys-view-model';

type Catalog = UserProviderCatalogResult | null | undefined;
type Choice = UserProviderCatalogResult['choices'][number];

/** True when port availability and catalog authority allow an action (denies on catalog:null, fails closed on loaded catalog). */
export function catalogAllows(
  catalog: Catalog,
  hasPort: boolean,
  check: (loaded: UserProviderCatalogResult) => boolean,
): boolean {
  if (!hasPort || catalog === null) return false;
  return catalog === undefined ? true : check(catalog);
}

/** True only when both method access and a loaded catalog advertise `canSetEnabled` for a provider or key. */
export function canSwitchTarget(
  catalog: Catalog,
  hasPort: boolean,
  provider: string,
  keyId?: string,
): boolean {
  if (!hasPort || !catalog) return false;
  const entry = catalog.capabilities.find((item) => item.provider === provider);
  if (!entry) return false;
  return keyId === undefined
    ? entry.canSetEnabled
    : entry.keys.some((item) => item.keyId === keyId && item.canSetEnabled);
}

/** True when selecting a catalog tile or manual target is permitted by both port and catalog authority. */
export function canChooseTarget(
  catalog: Catalog,
  method: AddMethod,
  provider: string,
  configured: ReadonlySet<string>,
  hasPort: boolean,
): boolean {
  return catalogAllows(catalog, hasPort, (loaded) => {
    if (provider.length === 0) return true;
    const entry = loaded.capabilities.find((item) => item.provider === provider);
    if (!entry && !configured.has(provider)) return true;
    return method === 'api-key' ? entry?.canImportKey === true : entry?.canAddAccount === true;
  });
}

/** Filter loaded catalog choices by label or provider ID into subscription and API-key groups. */
export function filterCatalogChoices(choices: readonly Choice[], query: string): {
  readonly subscription: readonly Choice[];
  readonly 'api-key': readonly Choice[];
  readonly totalMatches: number;
} {
  const needle = query.trim().toLowerCase();
  const matched = needle.length === 0
    ? choices
    : choices.filter((c) => c.label.toLowerCase().includes(needle) || c.provider.toLowerCase().includes(needle));
  return {
    subscription: matched.filter((c) => c.kind === 'subscription'),
    'api-key': matched.filter((c) => c.kind === 'api-key'),
    totalMatches: matched.length,
  };
}
