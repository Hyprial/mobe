/**
 * Self-test and negative controls for scripts/ci/check_mobile_gui_boundary.mjs.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Named *.selftest.mjs (not *.test.mjs) and run by mobile-guard.yml after
 *   `npm --prefix gui ci`, matching check_gui_mock_source.selftest.mjs because
 *   TypeScript AST checks require gui/node_modules/typescript which the main
 *   Python pytest shards in gate.yml do not install.
 * - Verifies the real repository passes Layer 3.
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

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
const SCRIPT = join(REPO_ROOT, 'scripts', 'ci', 'check_mobile_gui_boundary.mjs');

const FIXTURE_FILES = [
  'gui/src/features/account/impl/paired-account.ts',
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

test('real repository passes Layer 3', () => {
  const { code, payload } = runGuard(REPO_ROOT);
  assert.equal(code, 0, JSON.stringify(payload));
  assert.equal(payload.status, 'PASS');
  assert.deepEqual(payload.violations, []);
  assert.equal(payload.catalogBoundedClient, true);
});

const NEGATIVE_CASES = [
  {
    id: 'host-link-not-the-shell-store',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '    hostLink,\n  });',
    replacement: '    hostLink: hostLink ?? (globalThis as never),\n  });',
    expectedKind: 'mobile-projection-expanded',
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
    target: '    hostLink,\n  });',
    replacement: '    hostLink,\n    firstRunWizardEnabled: true as const,\n  });',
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
    id: 'mobile-projection-replaces-the-account',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '    hostLink,\n  });',
    replacement: '    hostLink,\n    account: Object.freeze({}),\n  });',
    expectedKind: 'mobile-projection-expanded',
  },
  {
    id: 'mobile-account-override-order',
    relPath: 'gui/src/App.tsx',
    target: '{ ...connectedCapabilities, ...(capabilities ?? {}) }',
    replacement: '{ ...(capabilities ?? {}), ...connectedCapabilities }',
    expectedKind: 'mobile-override-not-applied',
  },
  {
    id: 'mobile-account-named-by-its-id',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: 'name: descriptor.ownerName }',
    replacement: 'name: descriptor.ownerScope }',
    expectedKind: 'mobile-paired-account-invalid',
  },
  {
    id: 'mobile-direct-fetch',
    relPath: 'gui/src/app/backend/mobile-shell.tsx',
    target: '  return Object.freeze({\n    pairedAccount:',
    replacement: "  void fetch('/daemon/status');\n  return Object.freeze({\n    pairedAccount:",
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
    id: 'restart-transition-without-method-guard',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "connection.beginTransition && served('daemon.restart')",
    replacement: 'connection.beginTransition',
    expectedKind: 'capability-without-method-guard',
    capability: 'beginTransition',
  },
  {
    id: 'adapter-bindings-without-method-guard',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: '    agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess),',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'negated-phone-condition',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(!pairedAccount ? {} : { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) }),",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'constant-false-condition',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(false ? {} : { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) }),",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'negated-method-guard',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(!served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'list-with-an-idle-callback',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(['adapter.list'].some(() => true) ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'every-with-an-idle-callback',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(['adapter.list'].every(method => method !== '') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'branch-is-a-call',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(pairedAccount ? makePorts(client) : {}),",
    expectedKind: 'opaque-capability-spread',
  },
  {
    id: 'branch-is-a-variable',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(pairedAccount ? extraPorts : {}),",
    expectedKind: 'opaque-capability-spread',
  },
  {
    id: 'branch-is-another-condition',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(pairedAccount ? (client ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}) : {}),",
    expectedKind: 'opaque-capability-spread',
  },
  {
    id: 'spread-inside-a-branch',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(pairedAccount ? { ...(client ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}) } : {}),",
    expectedKind: 'opaque-capability-spread',
  },
  {
    id: 'computed-name-inside-a-branch',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    ...(served('adapter.list') ? { [String(client)]: client } : {}),",
    expectedKind: 'opaque-capability-spread',
  },
  {
    id: 'capability-as-a-method',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    replacement: "    agentAdapterBindings() { return client; },",
    expectedKind: 'opaque-capability-spread',
  },
  {
    id: 'guard-that-can-change',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n",
    replacement: "  let ready = served('adapter.list');\n  if (pairedAccount) ready = true;\n  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n    ...(ready ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),\n",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'undefined-compared-with-null',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n",
    replacement: "  const port = served('adapter.list') ? client : undefined;\n  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n    ...(port !== null ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),\n",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'boolean-compared-with-undefined',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n",
    replacement: "  const ready = served('adapter.list');\n  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n    ...(ready !== undefined ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),\n",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'empty-value-negated',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n",
    replacement: "  const port = served('adapter.list') ? undefined : pairedAccount?.name;\n  return Object.freeze({\n    account,\n    client,\n    methodAccess,\n    ...(!port ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),\n",
    expectedKind: 'capability-without-method-guard',
    capability: 'agentAdapterBindings',
  },
  {
    id: 'phone-account-not-passed-on',
    relPath: 'gui/src/App.tsx',
    target: 'createConnectedGuiCapabilities(connection, pairedAccount)',
    replacement: 'createConnectedGuiCapabilities(connection)',
    expectedKind: 'mobile-override-not-applied',
  },
  {
    id: 'phone-account-keeps-the-logout',
    relPath: 'gui/src/features/account/impl/paired-account.ts',
    target: 'const { logoutAccount: _logout, getAccountState, ...offered } = actions;',
    replacement: 'const { getAccountState, ...offered } = actions;',
    expectedKind: 'mobile-account-logout-offered',
  },
  {
    id: 'phone-account-puts-the-logout-back',
    relPath: 'gui/src/features/account/impl/paired-account.ts',
    target: '    ...offered,',
    replacement: '    ...offered, ...actions,',
    expectedKind: 'mobile-account-logout-offered',
  },
  {
    id: 'phone-account-ignores-the-catalog',
    relPath: 'gui/src/app/capabilities.tsx',
    target: "pairedAccount, served('onboarding.status'))",
    replacement: 'pairedAccount, true)',
    expectedKind: 'unconditional-capability-on-mobile',
    capability: 'account',
  },
  {
    id: 'stale-baseline-when-fixed',
    relPath: 'scripts/ci/mobile-gui-boundary-baseline.json',
    target: '"unconditionalPcCapabilities": []',
    replacement: `"unconditionalPcCapabilities": [${JSON.stringify({
      capability: 'agentAdapterBindings', file: 'gui/src/app/capabilities.tsx', gapId: 'GAP-03',
      group: 'agent-adapter-bindings', pcMethodsOrPaths: ['adapter.list'], reason: 'already gated',
    })}]`,
    expectedKind: 'stale-baseline-entry',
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
  mutation('review-M2-opaque-projection-return', MOBILE, '  return Object.freeze({\n    pairedAccount:',
    '  if (descriptor.ownerScope) return someProjection;\n  return Object.freeze({\n    pairedAccount:', 'mobile-paired-account-invalid'),
  ...[
    ['forged', 'createMobileCapabilities({ ...descriptor, ownerName: descriptor.ownerScope }, hostLink)'],
    ['retired', 'createMobileCapabilities(descriptor.ownerScope, hostLink)'],
  ].map(([id, call]) => mutation(`mobile-account-call-${id}`, MOBILE, 'createMobileCapabilities(descriptor, hostLink)', call, 'mobile-override-not-applied')),
  ...[
    ['assignment', "  (globalThis as { account?: unknown }).account = descriptor.ownerScope;\n"],
    ['method-call', '  descriptor.ownerScope.trim();\n'],
    ['early-return', '  if (!hostLink) return Object.freeze({ pairedAccount: Object.freeze({ owner: descriptor.ownerScope, name: descriptor.ownerName }) });\n'],
  ].map(([name, statement]) => mutation(`projection-body-${name}`, MOBILE, '  return Object.freeze({\n    pairedAccount:',
    `${statement}  return Object.freeze({\n    pairedAccount:`, 'mobile-projection-body-not-exact')),
  mutation('projection-parameter-default', MOBILE, '  hostLink?: HostLinkPort): MobileCapabilitiesProjection {',
    '  hostLink: HostLinkPort | undefined = someHostLink()): MobileCapabilitiesProjection {', 'mobile-projection-body-not-exact'),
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
    "bridge.invoke<TResult>(\n          targetHost,\n          descriptor.generation,\n          'message.query',", 'mobile-shell-literal-method'),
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
