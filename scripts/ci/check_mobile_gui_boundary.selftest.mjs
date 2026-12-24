/**
 * Self-test and negative controls for scripts/ci/check_mobile_gui_boundary.mjs.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Named *.selftest.mjs (not *.test.mjs) and run by mobile-guard.yml after
 *   `npm --prefix gui ci`, matching check_gui_mock_source.selftest.mjs because
 *   TypeScript AST checks require gui/node_modules/typescript which the main
 *   Python pytest shards in gate.yml do not install.
 * - Verifies the real repository passes Layer 3 and reads MOBILE_WHITELIST and
 *   VERIFIED_WRITES directly from admission.py as single source of truth.
 * - Copies the minimal real files into an isolated temporary workspace for each
 *   negative control and proves every intentional Layer 3 regression turns the
 *   gate red with the exact expected violation kind.
 */
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { parseAdmissionWhitelist } from './check_mobile_gui_boundary.mjs';

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCRIPT = join(REPO_ROOT, 'scripts', 'ci', 'check_mobile_gui_boundary.mjs');
const ADMISSION_REL = 'src/mobe/core/edge/api/request_catalog/mobile/admission.py';

const FIXTURE_FILES = [
  ADMISSION_REL,
  'scripts/ci/mobile-gui-boundary-baseline.json',
  'clients/native/src-tauri/tauri.android.conf.json',
  'clients/native/src-tauri/tauri.ios.conf.json',
  'gui/src/main.tsx',
  'gui/src/app/backend/mobile-shell.tsx',
  'gui/src/app/backend/connection.ts',
  'gui/src/app/capabilities.tsx',
  'gui/src/app/AppShell.tsx',
  'gui/src/App.tsx',
  'gui/src/state/routes.ts',
  'gui/src/app/routes/conversations.tsx',
  'gui/src/app/routes/device.tsx',
  'gui/src/app/routes/org.tsx',
  'gui/src/app/routes/agents.tsx',
  'gui/src/app/routes/feed.tsx',
  'gui/src/features/avatar/impl/data/ports.ts',
  'gui/src/features/model/impl/provider-accounts-api.ts',
  'gui/src/features/chat/impl/controller/use-chat-controller.ts',
  'gui/src/features/settings/impl/device-page/DevicePageView.tsx',
  'gui/src/features/account/impl/settings/LogoutConfirmView.tsx',
  'gui/src/app/shell/Shell.tsx',
  'gui/src/app/shell/Sidebar.tsx',
  'gui/src/features/account/impl/contacts/contact-users.ts',
  'gui/src/features/account/impl/settings/use-user-settings-controller.ts',
  'gui/src/features/account/impl/settings/UserSettingsView.tsx',
  'gui/src/features/chat/impl/controller/shared-connected-chat.ts',
  'gui/src/features/settings/impl/api/device-apis.ts',
  'gui/src/features/settings/impl/device-page/use-device-page-controller.ts',
];

function runGuard(root, extraArgs = []) {
  const proc = spawnSync(
    process.execPath,
    [SCRIPT, '--root', root, '--json', ...extraArgs],
    { cwd: REPO_ROOT, encoding: 'utf8' },
  );
  assert.ok(proc.stdout && proc.stdout.trim(), proc.stderr || 'empty guard output');
  return { code: proc.status, payload: JSON.parse(proc.stdout) };
}

function withFixture(fn) {
  const dir = mkdtempSync(join(tmpdir(), 'mobile-gui-guard-'));
  const workspace = join(dir, 'repo');
  try {
    for (const rel of FIXTURE_FILES) {
      const src = join(REPO_ROOT, rel);
      const dst = join(workspace, rel);
      mkdirSync(dirname(dst), { recursive: true });
      copyFileSync(src, dst);
    }
    fn(workspace);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test('real repository passes Layer 3 and reads MOBILE_WHITELIST from admission.py', () => {
  const admissionSource = readFileSync(join(REPO_ROOT, ADMISSION_REL), 'utf8');
  const expected = parseAdmissionWhitelist(admissionSource);
  const { code, payload } = runGuard(REPO_ROOT);
  assert.equal(code, 0, JSON.stringify(payload));
  assert.equal(payload.status, 'PASS');
  assert.deepEqual(payload.violations, []);
  assert.equal(payload.catalogBoundedClient, true);
  assert.deepEqual(payload.whitelist, [...expected.methods].sort());
  assert.deepEqual(payload.verifiedWrites, [...expected.verifiedWrites].sort());
  assert.ok(payload.mobileGuiMethods.includes('conversations.get'));
  assert.deepEqual(payload.verifiedWrites, ['conversations.post', 'message.send']);
  for (const method of payload.mobileGuiMethods) {
    assert.ok(expected.methods.has(method), `mobile GUI method ${method} outside MOBILE_WHITELIST`);
  }
});

const NEGATIVE_CASES = [
  {
    id: 'group-management-in-whitelist',
    relPath: ADMISSION_REL,
    target: '"daemon.status",',
    replacement: '"daemon.status",\n    "conversations.members.add",',
    expectedKind: 'unaudited-method-in-mobile-whitelist',
  },
  {
    id: 'host-link-not-the-shell-store',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '    hostLink,\n  });',
    replacement: '    hostLink: hostLink ?? (globalThis as never),\n  });',
    expectedKind: 'mobile-projection-expanded',
  },
  {
    id: 'pc-method-in-whitelist',
    relPath: ADMISSION_REL,
    target: '"daemon.status",',
    replacement: '"daemon.status",\n    "agent.start",',
    expectedKind: 'forbidden-pc-method-in-mobile-whitelist',
  },
  {
    id: 'tui-attach-in-whitelist',
    relPath: ADMISSION_REL,
    target: '"daemon.status",',
    replacement: '"daemon.status",\n    "agent.tui.attach",',
    expectedKind: 'forbidden-pc-method-in-mobile-whitelist',
  },
  {
    id: 'tauri-global-enabled',
    relPath: 'clients/native/src-tauri/tauri.android.conf.json',
    target: '"withGlobalTauri": false',
    replacement: '"withGlobalTauri": true',
    expectedKind: 'global-tauri-enabled',
  },
  {
    id: 'tauri-csp-relaxed',
    relPath: 'clients/native/src-tauri/tauri.ios.conf.json',
    target: "connect-src 'none'",
    replacement: 'connect-src *',
    expectedKind: 'missing-csp-connect-none',
  },
  {
    id: 'mobile-wizard-enabled',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '      getAccountState: async () => snapshot,\n    }),',
    replacement: '      getAccountState: async () => snapshot,\n    }),\n    firstRunWizardEnabled: true as const,',
    expectedKind: 'mobile-wizard-not-disabled',
  },
  {
    id: 'first-run-route-restored',
    relPath: 'gui/src/state/routes.ts',
    target: 'export type GuiRoute =',
    replacement: "export type GuiRoute =\n  | { readonly page: 'first-run' }",
    expectedKind: 'missing-hidden-page-guard',
  },
  {
    id: 'mobile-account-port-expanded',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '      getAccountState: async () => snapshot,',
    replacement: '      getAccountState: async () => snapshot,\n      logout: async () => undefined,',
    expectedKind: 'mobile-first-run-expanded',
  },
  {
    id: 'mobile-account-override-order',
    relPath: 'gui/src/App.tsx',
    target: '{ ...connectedCapabilities, ...(capabilities ?? {}) }',
    replacement: '{ ...(capabilities ?? {}), ...connectedCapabilities }',
    expectedKind: 'mobile-override-not-applied',
  },
  {
    id: 'mobile-account-override-key',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '    account: Object.freeze({\n      getAccountState:',
    replacement: '    firstRun: Object.freeze({\n      getAccountState:',
    expectedKind: 'mobile-first-run-invalid',
  },
  {
    id: 'mobile-direct-fetch',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: 'const snapshot = Object.freeze({',
    replacement: "void fetch('/daemon/status');\n  const snapshot = Object.freeze({",
    expectedKind: 'mobile-shell-network-primitive',
  },
  {
    id: 'new-unconditional-capability',
    relPath: 'gui/src/app/capabilities.tsx',
    target: '    client,\n    methodAccess,',
    replacement: '    client,\n    methodAccess,\n    harnessInstaller: Object.freeze({}),',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'harnessInstaller',
  },
  {
    id: 'mobile-client-not-from-connection',
    relPath: 'gui/src/app/capabilities.tsx',
    target: 'const client = connection.client;',
    replacement: 'const client = otherClient;',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'client',
  },
  {
    id: 'mobile-catalog-not-forwarded',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: 'methods: descriptor.methods,',
    replacement: 'methods: undefined,',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'client',
  },
  {
    id: 'mobile-connection-missing',
    relPath: 'gui/src/app/backend/connection.ts',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'client',
  },
  {
    id: 'connection-without-descriptor-methods',
    relPath: 'gui/src/app/backend/connection.ts',
    target: 'descriptor.methods',
    replacement: 'unrestrictedMethods',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'client',
  },
  {
    id: 'connection-refusal-not-enforced',
    relPath: 'gui/src/app/backend/connection.ts',
    target: 'if (!availability.available) {',
    replacement: 'if (!retired) {',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'client',
  },
  {
    id: 'mobile-restart-transition-reachable',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "connection.beginTransition && served('daemon.restart')",
    replacement: 'connection.beginTransition',
    expectedKind: 'mobile-reachable-pc-capability',
    capability: 'beginTransition',
  },
  {
    id: 'stale-baseline-when-fixed',
    relPath: 'gui/src/app/capabilities.tsx',
    target: '    agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess),',
    replacement: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    expectedKind: 'stale-baseline-entry',
  },
  {
    id: 'mobile-page-reads-gap03-binding',
    relPath: 'gui/src/app/routes/conversations.tsx',
    target: 'export const conversationsModule',
    replacement: 'function _leak(capabilities: GuiCapabilities) { return capabilities.agentAdapterBindings; }\nexport const conversationsModule',
    expectedKind: 'mobile-component-reads-pc-capability',
  },
  {
    id: 'mobile-page-direct-client-call',
    relPath: 'gui/src/app/routes/device.tsx',
    target: 'export const deviceModule',
    replacement: 'function _leak(client: GeneratedClient) { client.daemon.status({}); }\nexport const deviceModule',
    expectedKind: 'mobile-component-direct-client-call',
  },
  {
    id: 'mobile-chat-disallowed-query',
    relPath: 'gui/src/features/chat/impl/controller/shared-connected-chat.ts',
    target: "accessRefusal(capabilities.methodAccess, 'message.query') === null",
    replacement: 'true',
    expectedKind: 'mobile-chat-disallowed-method',
  },
  {
    id: 'mobile-device-operation-behind-wrong-method',
    relPath: 'gui/src/features/settings/impl/api/device-apis.ts',
    target: "admits('top.snapshot')",
    replacement: "admits('daemon.status')",
    expectedKind: 'local-management-disallowed-rpc',
  },
  {
    id: 'mobile-contacts-availability-ungated',
    relPath: 'gui/src/app/routes/org.tsx',
    target: 'contacts: ({ capabilities, ports }) => capabilities.agents?.list !== undefined || ports?.users !== undefined',
    replacement: 'contacts: () => true',
    expectedKind: 'missing-hidden-page-guard',
  },
  {
    id: 'gui-tui-attach-introduced',
    relPath: 'gui/src/app/routes/conversations.tsx',
    target: 'export const conversationsModule',
    replacement: "const _PC_ONLY = 'agent.tui.attach';\nexport const conversationsModule",
    expectedKind: 'forbidden-tui-attach-in-gui',
  },
];

const CONNECTION = 'gui/src/app/backend/connection.ts';
const CAPS = 'gui/src/app/capabilities.tsx';
const MOBILE = 'gui/src/app/backend/mobile-shell.tsx';
const DEVICE_APIS = 'gui/src/features/settings/impl/api/device-apis.ts';
const CHAT_READER = 'gui/src/features/chat/impl/controller/shared-connected-chat.ts';
const REJECT_CLIENT = 'unconditional-capability-on-mobile';
const HIDDEN_PAGE = 'missing-hidden-page-guard';
const CHAT_METHOD = 'mobile-chat-disallowed-method';
const DEVICE_METHOD = 'local-management-disallowed-rpc';

function mutation(id, relPath, target, replacement, expectedKind, capability) {
  return { id, relPath, target, replacement, expectedKind, capability };
}

const REVIEW_CASES = [
  mutation('feed-retired-list-method', 'gui/src/app/routes/feed.tsx',
    "ctx.canCall('feed.blocks.list')", "ctx.canCall('feed.list')", HIDDEN_PAGE),
  mutation('feed-unguarded-list', 'gui/src/app/routes/feed.tsx',
    'const feed = servedFeed(ctx);', 'const feed = ctx.ports?.feed;', HIDDEN_PAGE),
  mutation('notifications-unguarded-list', 'gui/src/app/routes/feed.tsx',
    'const port = servedNotifications(ctx);', 'const port = ctx.ports?.notifications;', HIDDEN_PAGE),
  mutation('feed-unguarded-badge', 'gui/src/app/routes/feed.tsx',
    'useFeedEntryBadge(servedFeed(ctx),', 'useFeedEntryBadge(ctx.ports?.feed,', HIDDEN_PAGE),
  mutation('notifications-unguarded-badge', 'gui/src/app/routes/feed.tsx',
    'useNotificationsBadge(servedNotifications(ctx))', 'useNotificationsBadge(ctx.ports?.notifications)', HIDDEN_PAGE),
  mutation('avatar-unchecked-set', 'gui/src/features/avatar/impl/data/ports.ts',
    "accessRefusal(access, 'avatar.set')", 'null', HIDDEN_PAGE),
  mutation('avatar-unchecked-image', 'gui/src/features/avatar/impl/data/ports.ts',
    "accessRefusal(access, 'avatar.image.upload.commit')", 'null', HIDDEN_PAGE),
  mutation('stream-missing-access', CONNECTION, ' || !methodAccess(method, params).available',
    '', REJECT_CLIENT, 'client'),
  mutation('stream-mutating-method', CONNECTION, 'entry.callable && !entry.mutates',
    'entry.callable', REJECT_CLIENT, 'client'),
  mutation('stream-bypasses-pin', CONNECTION, '}, snapshot.catalogDigest);',
    '});', REJECT_CLIENT, 'client'),
  mutation('review-M1-verified-writes', CONNECTION, 'if (mutates && !verifiedWrites.has(method)) {',
    'if (mutates && verifiedWrites.has(method)) {', REJECT_CLIENT, 'client'),
  mutation('review-M1-invoke-before-check', CONNECTION, '      const availability = methodAccess(method, params);',
    '      if (params) return transport.invoke<TResult>(method, params, options);\n      const availability = methodAccess(method, params);', REJECT_CLIENT, 'client'),
  mutation('review-M1-returned-client', CONNECTION, '    client,\n    methods,',
    '    client: createGeneratedClient(transport),\n    methods,', REJECT_CLIENT, 'client'),
  mutation('review-M1-status-early-return', CONNECTION, '    const declared = methods.find',
    '    if (method) return Object.freeze({ available: true });\n    const declared = methods.find', REJECT_CLIENT, 'client'),
  mutation('review-M1-mutable-client', CAPS, '  const client = connection.client;',
    '  let client = connection.client;\n  client = otherClient;', REJECT_CLIENT, 'client'),
  mutation('review-M1-early-capabilities-return', CAPS, '  return Object.freeze({\n    account,',
    '  if (connection) return Object.freeze({ client: otherClient });\n  return Object.freeze({\n    account,', REJECT_CLIENT, 'client'),
  mutation('review-M2-entry-projection', 'gui/src/main.tsx', 'capabilities={capabilities}',
    'capabilities={undefined}', 'mobile-override-not-applied'),
  mutation('review-M2-merge-comment-decoy', 'gui/src/App.tsx', '{ ...connectedCapabilities, ...(capabilities ?? {}) }',
    '{ ...(capabilities ?? {}), ...connectedCapabilities } /* { ...connectedCapabilities, ...(capabilities ?? {}) } */', 'mobile-override-not-applied'),
  mutation('review-M2-shell-projection', MOBILE, 'capabilities: connectedBinding.capabilities,',
    'capabilities: undefined,', 'mobile-override-not-applied'),
  mutation('review-M2-provider-value', 'gui/src/App.tsx', '<GuiCapabilitiesProvider value={effectiveCapabilities}',
    '<GuiCapabilitiesProvider value={connectedCapabilities}', 'mobile-override-not-applied'),
  mutation('review-M2-opaque-projection-return', MOBILE, '  const snapshot = Object.freeze({',
    '  if (ownerScope) return someProjection;\n  const snapshot = Object.freeze({', 'mobile-first-run-invalid'),
  mutation('mobile-account-write', MOBILE, '      getAccountState: async () => snapshot,',
    '      getAccountState: async () => snapshot,\n      login: async () => undefined,', 'mobile-first-run-expanded'),
  ...[
    ['id-fallback', "descriptor.ownerName?.trim() || '我'", 'descriptor.ownerName?.trim() || descriptor.ownerScope'],
    ['id-as-name', "descriptor.ownerName?.trim() || '我'", 'descriptor.ownerScope'],
    ['other-source', 'descriptor.ownerName?.trim()', 'descriptor.daemonVersion?.trim()'],
    ['retired-snapshot', ", username: descriptor.ownerName?.trim() || '我'", ''],
    ['with-email', "descriptor.ownerName?.trim() || '我'", "descriptor.ownerName?.trim() || '我', email: 'a@example.test'"],
  ].map(([id, target, replacement]) => mutation(`mobile-account-name-${id}`, MOBILE, target, replacement, 'mobile-first-run-invalid')),
  ...[
    ['forged', 'createMobileCapabilities({ ...descriptor, ownerName: descriptor.ownerScope }, hostLink)'],
    ['retired', 'createMobileCapabilities(descriptor.ownerScope, hostLink)'],
  ].map(([id, call]) => mutation(`mobile-account-call-${id}`, MOBILE, 'createMobileCapabilities(descriptor, hostLink)', call, 'mobile-override-not-applied')),
  mutation('review-M3-provider-keys', 'gui/src/app/routes/device.tsx', "'provider-keys': Boolean(ports.providers),",
    "'provider-keys': true,", HIDDEN_PAGE),
  mutation('review-M3-provider-keys-port', 'gui/src/features/model/impl/provider-accounts-api.ts', "!can('user.provider.list', provider.list)",
    'false', HIDDEN_PAGE),
  mutation('review-M3-contacts-comment-decoy', 'gui/src/app/routes/org.tsx',
    'contacts: ({ capabilities, ports }) => capabilities.agents?.list !== undefined || ports?.users !== undefined,',
    '// contacts: ({ capabilities, ports }) => capabilities.agents?.list !== undefined || ports?.users !== undefined,\n    contacts: () => true,', HIDDEN_PAGE),
  ...[
    ['agent-create', "'agent-create': (ctx) => ctx.ports !== undefined && ctx.canCall('agent.create'),"],
    ['agent-edit', "'agent-edit': (ctx) => ctx.ports !== undefined && ctx.canCall('agent.cell.get'),"],
    ['avatar', "avatar: (ctx) => ctx.authenticated && ctx.ports !== undefined,"],
    ['feed', 'feed: (ctx) => ctx.authenticated && !!ctx.ports?.feed,'],
    ['notifications', 'notifications: (ctx) => ctx.authenticated && !!ctx.ports?.notifications,'],
  ].map(([page, statement]) => mutation(`review-M3-${page}`, ['feed', 'notifications'].includes(page)
    ? 'gui/src/app/routes/feed.tsx' : 'gui/src/app/routes/agents.tsx', statement, `${JSON.stringify(page)}: () => true,`, HIDDEN_PAGE)),
  mutation('review-M4-chat-method-access', CHAT_READER, "accessRefusal(capabilities.methodAccess, 'message.query')",
    "accessRefusal(undefined, 'message.query')", CHAT_METHOD),
  mutation('review-M4-chat-member-alias', CHAT_READER,
    "    ...(accessRefusal(capabilities.methodAccess, 'message.query') === null\n      ? { query: (view: 'inbox' | 'outbox') => messageRead.query(view) } : {}),",
    "    query: (view: 'inbox' | 'outbox') => capabilities.messageRead!['query'](view),", CHAT_METHOD),
  mutation('review-M4-chat-destructured-method', CHAT_READER, '  if (!messageRead) return null;',
    '  if (!messageRead) return null;\n  const { query } = messageRead;', CHAT_METHOD),
  mutation('review-M4-device-early-return', DEVICE_APIS, "  return {\n    ...(admits('user.device.list')",
    "  if (client) return { status: unrelatedStatus };\n  return {\n    ...(admits('user.device.list')", 'local-management-adapter-missing'),
  mutation('review-M4-device-client-escape', DEVICE_APIS, 'checkDaemonStatus(await client.daemon.status({}, { signal }))',
    'checkDaemonStatus(await client.daemon.status({}, { signal })).map(() => unknownHelper(client))', DEVICE_METHOD),
  mutation('review-minor-bridge-method-argument', MOBILE,
    'bridge.invoke<TResult>(\n          targetHost,\n          descriptor.generation,\n          method,',
    "bridge.invoke<TResult>(\n          targetHost,\n          descriptor.generation,\n          'message.query',", 'mobile-shell-non-whitelisted-invoke'),
];

test('review-M5 wizard decision stays in the file header', () => {
  const ts = createRequire(join(REPO_ROOT, 'gui/package.json'))('typescript');
  const rel = 'scripts/ci/mobile_gui_ast_checks.mjs';
  const text = readFileSync(join(REPO_ROOT, rel), 'utf8');
  const sf = ts.createSourceFile(rel, text, ts.ScriptTarget.Latest, true);
  const wizard = sf.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'firstRunWizardRetired');
  assert.ok(wizard, 'first-run wizard checker missing');
  assert.deepEqual(ts.getLeadingCommentRanges(text, wizard.getFullStart()) ?? [], []);
});

for (const item of [...NEGATIVE_CASES, ...REVIEW_CASES]) {
  test(`negative control: ${item.id} turns Layer 3 red`, () => {
    withFixture(workspace => {
      const clean = runGuard(workspace);
      assert.equal(clean.code, 0, JSON.stringify(clean.payload));

      const targetPath = join(workspace, item.relPath);
      if (item.target === undefined) {
        rmSync(targetPath);
      } else {
        const original = readFileSync(targetPath, 'utf8').replaceAll('\r\n', '\n');
        assert.ok(original.includes(item.target), `target snippet missing in ${item.relPath}`);
        writeFileSync(targetPath, original.replaceAll(item.target, item.replacement), 'utf8');
      }

      const mutated = runGuard(workspace);
      assert.equal(mutated.code, 1, JSON.stringify(mutated.payload));
      assert.ok(
        mutated.payload.violations.some(v => v.kind === item.expectedKind && (!item.capability || v.capability === item.capability)),
        `expected violation ${item.expectedKind}, got ${JSON.stringify(mutated.payload.violations)}`,
      );
    });
  });
}

test('negative control: shrink-only baseline growth fails against --base-ref', () => {
  withFixture(workspace => {
    const gitEnv = {
      ...process.env,
      GIT_AUTHOR_NAME: 'Test',
      GIT_AUTHOR_EMAIL: 'test@example.invalid',
      GIT_COMMITTER_NAME: 'Test',
      GIT_COMMITTER_EMAIL: 'test@example.invalid',
    };
    execFileSync('git', ['init', '-q'], { cwd: workspace, env: gitEnv });
    execFileSync('git', ['add', '.'], { cwd: workspace, env: gitEnv });
    execFileSync('git', ['commit', '-q', '-m', 'base'], { cwd: workspace, env: gitEnv });
    const baseSha = execFileSync('git', ['rev-parse', 'HEAD'], { cwd: workspace, encoding: 'utf8' }).trim();

    const baselinePath = join(workspace, 'scripts/ci/mobile-gui-boundary-baseline.json');
    const baseline = JSON.parse(readFileSync(baselinePath, 'utf8'));
    baseline.unconditionalPcCapabilities.push({
      capability: 'harnessInstaller',
      file: 'gui/src/app/capabilities.tsx',
      gapId: 'GAP-99',
      group: 'harness-installer',
      pcMethodsOrPaths: ['agent.start'],
      reason: 'attempting to grow shrink-only baseline',
    });
    writeFileSync(baselinePath, `${JSON.stringify(baseline, null, 2)}\n`, 'utf8');

    const capsPath = join(workspace, 'gui/src/app/capabilities.tsx');
    const capsText = readFileSync(capsPath, 'utf8');
    writeFileSync(
      capsPath,
      capsText.replace('    client,\n    methodAccess,', '    client,\n    methodAccess,\n    harnessInstaller: Object.freeze({}),'),
      'utf8',
    );

    const { code, payload } = runGuard(workspace, ['--base-ref', baseSha]);
    assert.equal(code, 1, JSON.stringify(payload));
    assert.ok(
      payload.violations.some(v => v.kind === 'baseline-growth-forbidden'),
      JSON.stringify(payload.violations),
    );
  });
});
