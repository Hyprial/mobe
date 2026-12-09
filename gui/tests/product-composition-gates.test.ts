/*
 * Decision record (GUI rework F, 2026-12-08): the rail (`components/Rail*.tsx`) is replaced by the shell in
 * `app/shell`, `components/shell` and `components/avatar` and by the route modules in `app/routes`. The gates
 * enumerate those directories, so a file added to the shell is covered without editing this test.
 * 2026-12-09 (critic-486 m5): the message list helpers moved from `state/messages.ts` into
 * `state/gui-view-model.ts`, which this list already read. `state/routes.ts` is added to both lists: F created
 * it and had left it out, so its sources were checked by neither gate.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

function directoryFiles(directory: string): string[] {
  return readdirSync(resolve(process.cwd(), 'src', directory))
    .filter((name) => /\.tsx?$/.test(name))
    .sort()
    .map((name) => `${directory}/${name}`);
}

const SHELL_DIRECTORIES = ['app/shell', 'app/routes', 'components/shell', 'components/avatar'] as const;
const SHELL_FILES = SHELL_DIRECTORIES.flatMap(directoryFiles);
const NEW_PRIMITIVES = ['components/primitives/Controls.tsx', 'components/primitives/Menu.tsx'] as const;

function source(relativePath: string): string {
  return readFileSync(
    resolve(process.cwd(), 'src', relativePath),
    'utf8',
  );
}

const PRODUCT_FILES = [
  'App.tsx',
  'app/AppShell.tsx',
  'app/capabilities.tsx',
  ...SHELL_FILES,
  ...NEW_PRIMITIVES,
  'state/appReducer.ts',
  'state/types.ts',
  'state/selectors.ts',
  'state/agent-selectors.ts',
  'state/gui-view-model.ts',
  'state/operation-lifecycle.ts',
  'state/routes.ts',
] as const;

const STATE_FILES = [
  'state/appReducer.ts',
  'state/types.ts',
  'state/selectors.ts',
  'state/agent-selectors.ts',
  'state/routes.ts',
] as const;

describe('product composition source gates', () => {
  it('keeps product components and state free of build-mode and dev-only branches', () => {
    for (const file of PRODUCT_FILES) {
      const text = source(file);
      expect(text, `${file} must not read import.meta.env.DEV`).not.toMatch(
        /import\.meta\.env\.DEV/,
      );
      expect(text, `${file} must not read __MOBE_DEV_*`).not.toMatch(
        /__MOBE_DEV/,
      );
      expect(text, `${file} must not carry dev module labels`).not.toMatch(
        /devLabels|DevModuleId/,
      );
    }
  });

  it('keeps the state graph free of fixture-data imports', () => {
    for (const file of STATE_FILES) {
      expect(source(file), `${file} must not import fixtures`).not.toMatch(
        /from '\.\.\/fixtures\//,
      );
    }
  });

  it('keeps the fixture URL out of the product sources', () => {
    for (const file of [...PRODUCT_FILES, 'main.tsx', 'dev/parity-composition.tsx'] as readonly string[]) {
      expect(source(file), `${file} must not carry the retired fixture URL`).not.toMatch(
        /mobeFixture/,
      );
    }
    for (const file of ['App.tsx', 'app/AppShell.tsx'] as readonly string[]) {
      expect(source(file), `${file} must carry the isolated first-run scenario, not the retired demo value`).not.toMatch(
        /'demo'/,
      );
    }
  });

  it('keeps the scenario URL contract out of the formal entry', () => {
    const entry = source('main.tsx');
    expect(entry, 'the formal entry must not carry mock URL strings').not.toMatch(
      /mobeScenario|mobeFirstRun/,
    );
    expect(source('dev/parity-composition.tsx'), 'the parity composition owns the scenario URL contract').toMatch(
      /mobeScenario/,
    );
  });

  it('mounts one App at the entry and keeps the preview tool out of #root', () => {
    const entry = source('main.tsx');
    expect(entry).toMatch(/from '\.\/App'/);
    const composition = source('dev/parity-composition.tsx');
    expect(
      composition,
      'the dev preview must not be rendered into #root',
    ).not.toMatch(/createRoot\(root\)\.render\(\s*<StrictMode>\s*<DevPreviewApp/);
    expect(source('main.tsx'), 'fixture data must not be imported statically').not.toMatch(
      /from '\.\/fixtures\//,
    );
    expect(
      entry,
      'the formal entry must not import dev modules statically',
    ).not.toMatch(/import(?! type\b)[^;]*from '\.\/(dev-mode|fixtures)\//);
    expect(entry).toMatch(/await import\('\.\/dev\/parity-composition'\)/);
    expect(
      source('App.tsx'),
      'the product App must not import dev or fixture implementations',
    ).not.toMatch(/import(?! type\b)[^;]*from ['"](?:\.\.?\/)*(?:dev|dev-mode|fixtures)\//);
  });

  it('keeps the shell free of dev label markup', () => {
    expect(SHELL_FILES.length).toBeGreaterThan(0);
    for (const file of SHELL_FILES) {
      expect(source(file), `${file} must not render dev labels`).not.toMatch(
        /dev-nav-label|data-dev-label/,
      );
    }
  });
});
