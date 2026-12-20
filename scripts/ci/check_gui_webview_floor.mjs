#!/usr/bin/env node
/**
 * GUI WebView floor gate (#1373 follow-up, ruling 2026-12-20).
 *
 * Decisions:
 * - The shared GUI ships in WebViews we do not update: Android System WebView,
 *   iOS WKWebView and macOS WKWebView. A web API newer than the oldest of them
 *   throws there, as AbortSignal.any (Chrome 116, Safari 17.4) did on the API 34
 *   emulator's WebView 113 and silently ended every mobile chat subscription.
 * - The floor lives in scripts/ci/gui-webview-floor.json: one version per
 *   @mdn/browser-compat-data browser key (chrome, webview_android, safari,
 *   safari_ios) with the basis for each value.
 * - Every TypeScript file under gui/src is type-checked with gui/tsconfig.json.
 *   A use is checked only when the TypeScript checker resolves it to a
 *   declaration in a TypeScript default lib file (other declarations, such as
 *   @types/node globals, may merge with it), so local names that shadow a
 *   global are not flagged. Covered: global identifiers (structuredClone,
 *   new AbortController), static members (AbortSignal.any, Object.hasOwn) and
 *   instance members whose declaring lib interface has a compat entry
 *   (Array.prototype.at, Crypto.randomUUID). Lib members without a
 *   compat entry are not checked. JavaScript syntax is out of scope: Vite's
 *   build target lowers it.
 * - A support entry counts when it is not behind a flag, prefix or alternative
 *   name, was added at or below the floor, and was not removed at or below it.
 *   Partial implementations count as supported:
 *   the gate guards against members that do not exist, not behaviour notes.
 *   version_added true counts; false, null and preview do not.
 * - The fix for a violation is a local equivalent that always runs the same
 *   code, not a feature-detected polyfill. There is no allowlist.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');
export const BROWSERS = ['chrome', 'webview_android', 'safari', 'safari_ios'];

export function loadFloor(path) {
  const floor = JSON.parse(readFileSync(path, 'utf8'));
  for (const browser of BROWSERS) {
    const value = floor?.browsers?.[browser];
    if (typeof value !== 'string' || !/^\d+(\.\d+)*$/.test(value)) {
      throw new Error(`${path}: browsers.${browser} must be a dotted version string`);
    }
    if (typeof floor?.basis?.[browser] !== 'string' || !floor.basis[browser].trim()) {
      throw new Error(`${path}: basis.${browser} must say where the floor comes from`);
    }
  }
  return floor.browsers;
}

export function compareVersions(left, right) {
  const a = left.split('.').map(Number);
  const b = right.split('.').map(Number);
  for (let i = 0; i < Math.max(a.length, b.length); i += 1) {
    const diff = (a[i] ?? 0) - (b[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return 0;
}

function plainVersion(value) {
  if (typeof value !== 'string') return null;
  const version = value.replace(/^≤/, '');
  return /^\d+(\.\d+)*$/.test(version) ? version : null;
}

export function supportedAt(entries, floorVersion) {
  for (const entry of [].concat(entries ?? [])) {
    if (entry.flags || entry.prefix || entry.alternative_name) continue;
    const removed = plainVersion(entry.version_removed);
    if (entry.version_removed && (removed === null || compareVersions(floorVersion, removed) >= 0)) continue;
    if (entry.version_added === true) return true;
    const added = plainVersion(entry.version_added);
    if (added !== null && compareVersions(added, floorVersion) <= 0) return true;
  }
  return false;
}

function firstAdded(entries) {
  for (const entry of [].concat(entries ?? [])) {
    if (entry.flags || entry.prefix || entry.alternative_name) continue;
    if (entry.version_added !== undefined) return String(entry.version_added);
  }
  return 'no data';
}

function compatOf(bcd, owner, member, isStatic) {
  const api = bcd.api?.[owner];
  const builtin = bcd.javascript?.builtins?.[owner];
  if (member === null) return (api ?? builtin)?.__compat ?? null;
  const candidates = isStatic
    ? [api?.[`${member}_static`], api?.[member], builtin?.[member]]
    : [api?.[member], builtin?.[member]];
  return candidates.find(entry => entry?.__compat)?.__compat ?? null;
}

function libOwner(ts, declaration) {
  const parent = declaration.parent;
  if (ts.isInterfaceDeclaration(parent) || ts.isClassDeclaration(parent)) {
    const name = parent.name?.text;
    if (!name) return null;
    if (name.endsWith('Constructor')) return { owner: name.slice(0, -'Constructor'.length), isStatic: true };
    if (name.startsWith('Readonly')) return { owner: name.slice('Readonly'.length), isStatic: false };
    return { owner: name, isStatic: false };
  }
  if (ts.isTypeLiteralNode(parent) && ts.isVariableDeclaration(parent.parent) && ts.isIdentifier(parent.parent.name)) {
    return { owner: parent.parent.name.text, isStatic: true };
  }
  return null;
}

function libDeclarations(program, symbol) {
  const declarations = (symbol?.declarations ?? []).filter(d => program.isSourceFileDefaultLibrary(d.getSourceFile()));
  return declarations.length > 0 ? declarations : null;
}

function isExpressionIdentifier(ts, node) {
  const parent = node.parent;
  if (!parent) return false;
  if (ts.isPropertyAccessExpression(parent) && parent.name === node) return false;
  if (ts.isQualifiedName(parent) || ts.isTypeReferenceNode(parent) || ts.isImportSpecifier(parent)
    || ts.isExportSpecifier(parent) || ts.isPropertyAssignment(parent) && parent.name === node
    || ts.isShorthandPropertyAssignment(parent) || ts.isBindingElement(parent)
    || ts.isTypeQueryNode(parent) || ts.isExpressionWithTypeArguments(parent)) return false;
  if ((ts.isVariableDeclaration(parent) || ts.isFunctionDeclaration(parent) || ts.isParameter(parent)
    || ts.isClassDeclaration(parent) || ts.isInterfaceDeclaration(parent) || ts.isTypeAliasDeclaration(parent)
    || ts.isMethodDeclaration(parent) || ts.isPropertyDeclaration(parent) || ts.isPropertySignature(parent)
    || ts.isMethodSignature(parent) || ts.isEnumDeclaration(parent)) && parent.name === node) return false;
  return true;
}

export function scanProgram({ ts, bcd, floor, program, files, root }) {
  const checker = program.getTypeChecker();
  const violations = [];
  const report = (node, label, compat) => {
    const missing = BROWSERS.filter(browser => !supportedAt(compat.support?.[browser], floor[browser]));
    if (missing.length === 0) return;
    const sourceFile = node.getSourceFile();
    const { line, character } = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile));
    violations.push({
      file: relative(root, sourceFile.fileName).split('\\').join('/'),
      line: line + 1,
      column: character + 1,
      api: label,
      needs: Object.fromEntries(missing.map(browser => [browser, firstAdded(compat.support?.[browser])])),
    });
  };
  const visit = node => {
    if (ts.isPropertyAccessExpression(node)) {
      const declarations = libDeclarations(program, checker.getSymbolAtLocation(node.name));
      const owner = declarations && declarations.map(d => libOwner(ts, d)).find(Boolean);
      if (owner) {
        const compat = compatOf(bcd, owner.owner, node.name.text, owner.isStatic);
        if (compat) report(node.name, `${owner.owner}${owner.isStatic ? '.' : '.prototype.'}${node.name.text}`, compat);
      }
    } else if (ts.isIdentifier(node) && isExpressionIdentifier(ts, node)) {
      const declarations = libDeclarations(program, checker.getSymbolAtLocation(node));
      if (declarations) {
        const compat = compatOf(bcd, node.text, null, true);
        if (compat) report(node, node.text, compat);
      }
    }
    ts.forEachChild(node, visit);
  };
  for (const fileName of files) {
    const sourceFile = program.getSourceFile(fileName);
    if (sourceFile) visit(sourceFile);
  }
  return violations;
}

function listSources(dir) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) out.push(...listSources(path));
    else if (/\.(ts|tsx)$/.test(name) && !name.endsWith('.d.ts')) out.push(path);
  }
  return out.sort();
}

export function loadToolchain(guiDir) {
  const require = createRequire(join(guiDir, 'package.json'));
  return { ts: require('typescript'), bcd: require('@mdn/browser-compat-data') };
}

export function scanGui({ guiDir, floorPath, toolchainDir = guiDir }) {
  const { ts, bcd } = loadToolchain(toolchainDir);
  const floor = loadFloor(floorPath);
  const configPath = join(guiDir, 'tsconfig.json');
  const config = ts.readConfigFile(configPath, ts.sys.readFile);
  if (config.error) throw new Error(ts.flattenDiagnosticMessageText(config.error.messageText, '\n'));
  const parsed = ts.parseJsonConfigFileContent(config.config, ts.sys, guiDir);
  const files = listSources(join(guiDir, 'src'));
  const program = ts.createProgram(files, { ...parsed.options, noEmit: true });
  return { floor, files, violations: scanProgram({ ts, bcd, floor, program, files, root: dirname(guiDir) }) };
}

function main() {
  const guiDir = join(REPO_ROOT, 'gui');
  const floorPath = join(REPO_ROOT, 'scripts', 'ci', 'gui-webview-floor.json');
  const { floor, files, violations } = scanGui({ guiDir, floorPath });
  const floorText = BROWSERS.map(browser => `${browser} ${floor[browser]}`).join(', ');
  if (violations.length === 0) {
    console.log(`gui-webview-floor: PASS (${files.length} files, floor ${floorText})`);
    return 0;
  }
  console.log(`gui-webview-floor: FAIL (${violations.length} use(s) above floor ${floorText})`);
  for (const v of violations) {
    const needs = Object.entries(v.needs).map(([browser, version]) => `${browser} ${version}`).join(', ');
    console.log(`  - ${v.file}:${v.line}:${v.column} ${v.api} needs ${needs}`);
  }
  console.log('Replace each use with a local equivalent that always runs the same code; see docs/guides/frontend-components.md.');
  return 1;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exitCode = main();
}
