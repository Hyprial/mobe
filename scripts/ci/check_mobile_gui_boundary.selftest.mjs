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
  for (const method of payload.mobileGuiMethods) {
    assert.ok(expected.methods.has(method), `mobile GUI method ${method} outside MOBILE_WHITELIST`);
  }
});

const NEGATIVE_CASES = [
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

for (const item of NEGATIVE_CASES) {
  test(`negative control: ${item.id} turns Layer 3 red`, () => {
    withFixture(workspace => {
      const clean = runGuard(workspace);
      assert.equal(clean.code, 0, JSON.stringify(clean.payload));

      const targetPath = join(workspace, item.relPath);
      if (item.target === undefined) {
        rmSync(targetPath);
      } else {
        const original = readFileSync(targetPath, 'utf8');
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
