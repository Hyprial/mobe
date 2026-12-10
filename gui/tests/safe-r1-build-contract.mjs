/*
 * Decision record (GUI rework F, 2026-12-09; the line coordinator's ruling on the gates that are red on the base
 * branch):
 * - The property is unchanged: a production build carries no development marker even when the development
 *   switches are set.
 * - It is judged on the product closure only: every text file of the output outside `dev-tools/`. That directory
 *   is the development tool layer, which ships with the wheel on purpose (`mobe gui --with-dev-tools`) and is
 *   made of the very names this file lists. Reading it made this gate red on the base branch while the product
 *   closure was clean.
 * - The control for that narrowing is tests/safe-r1-build-contract.test.mjs: the same marker passes inside
 *   `dev-tools/` and fails in `assets/`, in `index.html` and in a file at the top level.
 * - Importing this file runs nothing; the two builds run only when it is executed directly.
 */
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, relative, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const TOOL_LAYER_DIRECTORY = 'dev-tools';
const moduleIds = Array.from({ length: 6 }, (_, index) => `dev-0${index + 1}`);
const developmentClassNames = [
  'dev-data-source',
  'dev-module-index',
  'dev-module-entry',
  'dev-tools-layer',
  'dev-tools-fab',
  'dev-tools-panel',
  'dev-scenario-control',
];
const forbiddenProductionCopy = /dev-0[1-6]|fixture|演示|样例|占位服务|开发预览|本地测试数据|场景|进行中任务|待你决定|当前看板|还没有安排|暂无进行中的事项/i;
const syntheticSeeds = [
  'studio-mac',
  'travel-mac',
  '合成系统',
  '本地静态演示',
  '不是实时数据',
  'edge-demo-1',
  '2026-10-22 10:15',
  'GUI-LINK-001',
  'GUI-ORG-001',
  'dev-local',
  '切换为受邀成员',
  '切换为创建者',
  '邀请码演示',
];

function filesUnder(directory, skip) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    if (skip?.(path, entry)) return [];
    return entry.isDirectory() ? filesUnder(path, skip) : [path];
  });
}

function readableBundle(directory, skip) {
  return filesUnder(directory, skip)
    .filter((path) => statSync(path).isFile())
    .filter((path) => /\.(?:html|css|js|json|map)$/i.test(path))
    .map((path) => `\n/* ${relative(directory, path)} */\n${readFileSync(path, 'utf8')}`)
    .join('');
}

function productClosureSkip(directory, path, entry) {
  return entry.isDirectory() && path === join(directory, TOOL_LAYER_DIRECTORY);
}

export function productionClosureProblems(directory) {
  const production = readableBundle(directory, (path, entry) => productClosureSkip(directory, path, entry));
  const problems = [];
  for (const className of developmentClassNames) {
    if (production.includes(className)) {
      problems.push(`production build contains development class name: ${className}`);
    }
  }
  const forbidden = production.match(forbiddenProductionCopy)?.[0];
  if (forbidden) {
    problems.push(`production build contains forbidden preview copy: ${forbidden}`);
  }
  // J6 development seeds must not reach the production bundle.
  for (const synthetic of syntheticSeeds) {
    if (production.includes(synthetic)) {
      problems.push(`production build contains synthetic data: ${synthetic}`);
    }
  }
  return problems;
}

function build(mode, output, root) {
  execFileSync(
    process.execPath,
    [
      resolve(root, 'node_modules/vite/bin/vite.js'),
      'build',
      '--mode',
      mode,
      '--outDir',
      output,
      '--emptyOutDir',
    ],
    {
      cwd: root,
      env: {
        ...process.env,
        MOBE_DEV_MODULE_LABELS: '1',
        MOBE_GUI_DEV_PREVIEW: '1',
      },
      stdio: 'inherit',
    },
  );
}

function main() {
  const root = resolve(import.meta.dirname, '..');
  const outputRoot = mkdtempSync(join(tmpdir(), 'mobe-safe-r1-build-'));
  const developmentOutput = join(outputRoot, 'development');
  const productionOutput = join(outputRoot, 'production');
  try {
  build('development', developmentOutput, root);
  build('production', productionOutput, root);
  const failures = [];
  const development = readableBundle(developmentOutput);
  if (!development.includes('开发工具')) {
    failures.push('development build is missing the floating tools toggle');
  }
  if (!development.includes('开发模块索引')) {
    failures.push('development build is missing the 开发模块索引 panel');
  }
  for (const moduleId of moduleIds) {
    if (!development.includes(moduleId)) {
      failures.push(`development build is missing ${moduleId}`);
    }
  }
  if (!development.includes('开发预览')) {
    failures.push('development build is missing the preview label');
  }
  if (!development.includes('本地测试数据')) {
    failures.push('development build is missing the data-source notice');
  }

  failures.push(...productionClosureProblems(productionOutput));
  if (failures.length > 0) {
    throw new Error(failures.join('\n'));
  }

  console.log(`safe R1 build contract passed (product closure: text files outside ${TOOL_LAYER_DIRECTORY}/)`);
  } finally {
    rmSync(outputRoot, { recursive: true, force: true });
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  main();
}
