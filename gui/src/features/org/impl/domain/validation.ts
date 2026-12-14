/**
 * 组织名就地校验（B1）：只用小写字母、数字和连字符，最长 57 个字符，
 * 不能以 `-acl` 结尾。新建与改名共用同一规则。
 *
 * 组织地址 v2（2026-12-14）：严格校验四个字段、规范 UUID4、带显式 `//` authority 的
 * HTTPS issuer、非零 authority key、规范 JSON 与 base64url。只有操作者输入边界接受首尾空白
 * 和成对引号，去掉装饰后仍须逐字节匹配规范地址。
 */
export const ORG_NAME_MAX = 57;

/** 组织 id 的固定前缀；用户输入的名称不需要带它。 */
export const ORG_ID_PREFIX = 'group-';

/**
 * 把用户输入的组织名转成 daemon 的组织 id：先剥一次 `group-` 再补回，
 * 与 CLI 的 `org create` 同一规则（`foo` 与 `group-foo` 是同一个组织）。
 * 只做这一件事；名称语法仍由 `validateOrgName` 与 daemon 校验。
 */
export function orgIdFromName(raw: string): string {
  const name = raw.trim();
  const remainder = name.startsWith(ORG_ID_PREFIX)
    ? name.slice(ORG_ID_PREFIX.length)
    : name;
  return `${ORG_ID_PREFIX}${remainder}`;
}

export function validateOrgName(raw: string): string | null {
  const name = raw.trim();
  if (!name) {
    return '请填写组织名称';
  }
  if (!/^[a-z0-9-]+$/.test(name)) {
    return '只能使用小写字母、数字和连字符';
  }
  if (name.length > ORG_NAME_MAX) {
    return `最长 ${ORG_NAME_MAX} 个字符`;
  }
  if (name.endsWith('-acl')) {
    return '不能以 -acl 结尾';
  }
  return null;
}

export function validateInviteLink(raw: string): string | null {
  return raw.trim() ? null : '请粘贴邀请链接';
}

export interface OrgAddressV2Fields {
  readonly authorityServerPublic: string;
  readonly issuer: string;
  readonly mailboxId: string;
  readonly orgId: string;
}

const ORG_ADDRESS_V2_PATTERN = /^mobe-org:v2:([A-Za-z0-9_-]+)$/;
const ORG_ID_V4_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const MAILBOX_ID_PATTERN = /^[A-Za-z0-9._:-]{1,128}$/;
const NODEKEY_PATTERN = /^nodekey:[0-9a-f]{64}$/;
const HTTPS_AUTHORITY_PATTERN = /^https:\/\//i;
const ZERO_NODEKEY = `nodekey:${'0'.repeat(64)}`;
const ADDRESS_FIELDS = ['authorityServerPublic', 'issuer', 'mailboxId', 'orgId'] as const;

function canonicalAddressJson(fields: OrgAddressV2Fields): string {
  return JSON.stringify(fields).replace(/[\u007f-\uffff]/g, (character) =>
    `\\u${character.charCodeAt(0).toString(16).padStart(4, '0')}`,
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function validIssuer(value: unknown): value is string {
  if (
    typeof value !== 'string' ||
    value.length === 0 ||
    value.trim() !== value ||
    !HTTPS_AUTHORITY_PATTERN.test(value) ||
    value.replace(/\/+$/, '') !== value
  ) {
    return false;
  }
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'https:' && parsed.host.length > 0 && !parsed.search && !parsed.hash;
  } catch {
    return false;
  }
}

/** Decode one strict canonical mobe-org:v2 address, or return null. */
export function decodeOrgAddressV2(raw: string): OrgAddressV2Fields | null {
  const match = ORG_ADDRESS_V2_PATTERN.exec(raw);
  if (!match) return null;
  const body = match[1];
  if (body.length % 4 === 1) return null;
  try {
    const binary = atob(`${body.replaceAll('-', '+').replaceAll('_', '/')}${'='.repeat((4 - (body.length % 4)) % 4)}`);
    const canonicalBody = btoa(binary).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
    if (canonicalBody !== body) return null;
    const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
    const payload = new TextDecoder('utf-8', { fatal: true }).decode(bytes);
    const decoded: unknown = JSON.parse(payload);
    if (!isRecord(decoded)) return null;
    const keys = Object.keys(decoded);
    if (keys.length !== ADDRESS_FIELDS.length || !ADDRESS_FIELDS.every((field) => keys.includes(field))) {
      return null;
    }
    const { authorityServerPublic, issuer, mailboxId, orgId } = decoded;
    if (
      typeof authorityServerPublic !== 'string' ||
      !NODEKEY_PATTERN.test(authorityServerPublic) ||
      authorityServerPublic === ZERO_NODEKEY ||
      !validIssuer(issuer) ||
      typeof mailboxId !== 'string' ||
      !MAILBOX_ID_PATTERN.test(mailboxId) ||
      typeof orgId !== 'string' ||
      !ORG_ID_V4_PATTERN.test(orgId)
    ) {
      return null;
    }
    const fields: OrgAddressV2Fields = { authorityServerPublic, issuer, mailboxId, orgId };
    return canonicalAddressJson(fields) === payload ? fields : null;
  } catch {
    return null;
  }
}

/** Remove only supported operator decoration and return the canonical input bytes. */
export function normalizeOrgAddressInput(raw: string): string | null {
  let candidate = raw.trim();
  if (candidate.length >= 2 && candidate[0] === candidate.at(-1) && (candidate[0] === '"' || candidate[0] === "'")) {
    candidate = candidate.slice(1, -1).trim();
  }
  return decodeOrgAddressV2(candidate) === null ? null : candidate;
}

export function validateOrgAddress(raw: string): string | null {
  if (!raw.trim()) return '请粘贴组织地址';
  return normalizeOrgAddressInput(raw) === null ? '请粘贴有效的 mobe-org:v2: 组织地址' : null;
}
