/**
 * Decision record (ppx-v1, 2026-12-12; docs/design/provider-proxy-magpie-2026-12-12.md §4):
 * - Masks identifying account labels, raw key/token prefixes, phone-like digits and management payloads
 *   while preserving short opaque daemon IDs (such as key-1, acct-1, sample-key-id).
 * - Filters only the daemon-projected provider rows by name substring and enabled state, separating active
 *   and disabled providers for the disabled fold.
 */
import type { ProviderRowModel } from '../../provider-keys-view-model';

export type ProviderFilter = 'all' | 'enabled' | 'disabled';

export interface MaskedLabel {
  readonly label: string;
  readonly masked: boolean;
}

export interface FilteredProviders {
  readonly active: readonly ProviderRowModel[];
  readonly disabled: readonly ProviderRowModel[];
  readonly totalMatches: number;
}

const PAYLOAD_PATTERN = /[\s{}[\]=]|https?:\/\/|bearer\s/i;
const EMAIL_PATTERN = /^([^@\s]+)@([^@\s]+)$/;
const PHONE_PATTERN = /^\+?\d[\d\s-]{6,}\d$/;
const SECRET_PREFIX_PATTERN = /^(?:sk-|pk-|rk-|ak-|ghp_|gho_|ghu_|ghs_|xox[a-z]-|aiza|eyj|key_|tok_|secret_|pat_)/i;
const LONG_TOKEN_LIMIT = 18;

function fallbackLabel(kind: 'account' | 'key', index: number): MaskedLabel {
  const prefix = kind === 'account' ? '账号登录' : 'Key';
  return { label: `${prefix} #${index + 1}`, masked: true };
}

function maskEmail(local: string, domain: string): string {
  const head = local.length >= 4 ? local.slice(0, 2) : local.slice(0, 1);
  return `${head}***@${domain}`;
}

function maskToken(value: string): string {
  if (value.length <= 8) return '••••';
  return `${value.slice(0, 3)}…${value.slice(-4)}`;
}

function maskPhone(value: string): string {
  const digits = value.replace(/\D/g, '');
  if (digits.length < 7) return '••••';
  return `${digits.slice(0, 3)}***${digits.slice(-2)}`;
}

/** Produce a display-safe credential label that hides PII, raw keys and structured payloads. */
export function maskCredentialLabel(id: string, kind: 'account' | 'key', index: number): MaskedLabel {
  const trimmed = id.trim();
  if (trimmed.length === 0 || PAYLOAD_PATTERN.test(trimmed)) {
    return fallbackLabel(kind, index);
  }
  const email = EMAIL_PATTERN.exec(trimmed);
  if (email) {
    return { label: maskEmail(email[1]!, email[2]!), masked: true };
  }
  if (PHONE_PATTERN.test(trimmed)) {
    return { label: maskPhone(trimmed), masked: true };
  }
  if (SECRET_PREFIX_PATTERN.test(trimmed) || trimmed.length > LONG_TOKEN_LIMIT) {
    return { label: maskToken(trimmed), masked: true };
  }
  return { label: trimmed, masked: false };
}

/** Filter daemon-projected providers by search text and state, splitting enabled and disabled rows. */
export function filterProviders(
  rows: readonly ProviderRowModel[],
  query: string,
  filter: ProviderFilter,
): FilteredProviders {
  const needle = query.trim().toLowerCase();
  const matched = rows.filter((row) => {
    if (needle && ![row.provider, row.detail?.name, row.detail?.host].some((text) => text?.toLowerCase().includes(needle))) return false;
    if (filter === 'enabled' && !row.enabled) return false;
    if (filter === 'disabled' && row.enabled) return false;
    return true;
  });
  const active = matched.filter((row) => row.enabled);
  const disabled = matched.filter((row) => !row.enabled);
  return { active, disabled, totalMatches: matched.length };
}
