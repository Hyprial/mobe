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
  'gui/src/pages/StartPage.tsx',
  'gui/src/pages/DevicePage.tsx',
  'gui/src/pages/SettingsPage.tsx',
  'gui/src/components/Rail.tsx',
  'gui/src/features/settings/impl/LocalManagementSection.tsx',
  'gui/src/features/settings/impl/read-adapters/index.ts',
  'gui/src/features/chat-channels/impl/MessageSessionsSection.tsx',
  'gui/src/features/account/impl/AccountLoginSection.tsx',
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
    target: 'firstRunWizardEnabled: false as const,',
    replacement: 'firstRunWizardEnabled: true as const,',
    expectedKind: 'mobile-wizard-not-disabled',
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
    target: '    firstRun,',
    replacement: '    firstRun,\n    harnessInstaller: Object.freeze({}),',
    expectedKind: 'unconditional-capability-on-mobile',
  },
  {
    id: 'stale-baseline-when-fixed',
    relPath: 'gui/src/app/capabilities.tsx',
    target: '    agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess),',
    replacement: "    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),",
    expectedKind: 'stale-baseline-entry',
  },
  {
    id: 'mobile-page-reads-gap03-account',
    relPath: 'gui/src/pages/StartPage.tsx',
    target: 'export function StartPage(',
    replacement: 'function _leak(capabilities: { account?: unknown }) { return capabilities.account; }\nexport function StartPage(',
    expectedKind: 'mobile-component-reads-pc-capability',
  },
  {
    id: 'mobile-page-direct-client-call',
    relPath: 'gui/src/pages/DevicePage.tsx',
    target: 'export function DevicePage(',
    replacement: 'function _leak(client: { agent: { start: () => void } }) { client.agent.start(); }\nexport function DevicePage(',
    expectedKind: 'mobile-component-direct-client-call',
  },
  {
    id: 'mobile-chat-disallowed-query',
    relPath: 'gui/src/features/chat-channels/impl/MessageSessionsSection.tsx',
    target: 'void api.conversations()',
    replacement: "void api.query('inbox');\n    void api.conversations()",
    expectedKind: 'mobile-chat-disallowed-method',
  },
  {
    id: 'gui-tui-attach-introduced',
    relPath: 'gui/src/pages/StartPage.tsx',
    target: 'export function StartPage(',
    replacement: "const _PC_ONLY = 'agent.tui.attach';\nexport function StartPage(",
    expectedKind: 'forbidden-tui-attach-in-gui',
  },
];

for (const item of NEGATIVE_CASES) {
  test(`negative control: ${item.id} turns Layer 3 red`, () => {
    withFixture(workspace => {
      const clean = runGuard(workspace);
      assert.equal(clean.code, 0, JSON.stringify(clean.payload));

      const targetPath = join(workspace, item.relPath);
      const original = readFileSync(targetPath, 'utf8');
      assert.ok(original.includes(item.target), `target snippet missing in ${item.relPath}`);
      writeFileSync(targetPath, original.replace(item.target, item.replacement), 'utf8');

      const mutated = runGuard(workspace);
      assert.equal(mutated.code, 1, JSON.stringify(mutated.payload));
      assert.ok(
        mutated.payload.violations.some(v => v.kind === item.expectedKind),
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
      capsText.replace('    firstRun,', '    firstRun,\n    harnessInstaller: Object.freeze({}),'),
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
