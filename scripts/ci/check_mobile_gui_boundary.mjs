#!/usr/bin/env node
/**
 * Layer 3 mobile regression guard: GUI mobile boundary & daemon whitelist check.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Single source of truth: reads MOBILE_WHITELIST and VERIFIED_WRITES directly
 *   from src/mobe/core/edge/api/request_catalog/mobile/admission.py instead of
 *   duplicating the daemon mobile allowlist in CI code.
 * - Verifies MOBILE_WHITELIST excludes desktop-only method families (agent.*,
 *   auth.*, onboarding.*, adapter.*, org.*, orgfs.*, autoupdate.*, upgrade.*,
 *   log.*, top.*, management.*, harness.*) and stays within the design
 *   section 2 #5 mobile boundary (status, conversation list/get/history/post,
 *   message send/key_lookup, authorized attachment read) plus the read-only
 *   agent directory `targets` (#1487, 2026-12-20, coordinator ruling recorded
 *   in docs/reference/decisions.md#d-mobile-targets).
 * - Verifies Tauri mobile configs (tauri.android.conf.json, tauri.ios.conf.json)
 *   enforce withGlobalTauri=false, CSP connect-src 'none', and empty permission
 *   grants.
 * - Uses the TypeScript Compiler API (shared helpers in
 *   scripts/ci/mobile_gui_ast_checks.mjs) to verify mobile-shell entry,
 *   fail-closed connection gating, capability gating with a shrink-only ledger
 *   (scripts/ci/mobile-gui-boundary-baseline.json) for pre-existing GAP-03
 *   unconditional capabilities, mobile-reachable component boundaries, and
 *   absence of agent.tui.attach in shared gui/src.
 *
 * Decision record (#569 mobile guard, 2026-12-09; gate rule change ruled A by
 * the coordinator, conditions recorded in the PR):
 * - capabilities.client is the generated daemon client every route module
 *   builds its ports from; on mobile it is required for chat. It is a bounded
 *   handle, not a PC capability: connection.ts refuses any method outside
 *   descriptor.methods before dispatch, and mobile-shell.tsx builds that
 *   connection from the MOBILE_WHITELIST catalog. So `client` alone (by name)
 *   is accepted unconditionally, and only when both of those checks pass in
 *   the same run; if either fails or connection.ts is missing, `client` is
 *   reported as unconditional-capability-on-mobile again. No baseline row is
 *   added and ALLOWED_MOBILE_GATED_CAPABILITIES is unchanged.
 *
 * Decision update (#1487, 2026-12-20; d-mobile-targets):
 * - `targets` is admitted read-only for agents, so `chatTargets` is an allowed
 *   mobile-gated capability and chat-new (the agent picker) is reachable on the
 *   phone; it is no longer a hidden-page guard. Contacts and group-new stay hidden.
 * - The mobile projection may carry one more key, `hostLink`, bound to the
 *   shell's host-link store (switch, add, disconnect a paired computer). It is
 *   not a daemon capability and reaches no method.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import {
  ALLOWED_MOBILE_GATED_CAPABILITIES,
  SAFE_UNCONDITIONAL_CAPABILITIES,
  addViolation,
  checkMobileAdapters,
  checkConnectionTs,
  checkForbiddenTuiAttach,
  checkMainTsx,
  checkMobileReachableComponents,
  checkMobileShellTsx,
  parseTsFile,
  propertyNameText,
  stringLiteralText,
  unwrapParensAndFreeze,
  visitAst,
} from './mobile_gui_ast_checks.mjs';
import { checkHiddenPages } from './mobile_gui_hidden_pages.mjs';
import { constInitializer, matchesExpression, ownReturns } from './mobile_gui_structure.mjs';

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(SCRIPT_DIR, '..', '..');

const ADMISSION_REL = 'src/mobe/core/edge/api/request_catalog/mobile/admission.py';
const BASELINE_REL = 'scripts/ci/mobile-gui-boundary-baseline.json';
const TAURI_MOBILE_CONFIGS = [
  'clients/native/src-tauri/tauri.android.conf.json',
  'clients/native/src-tauri/tauri.ios.conf.json',
];

const FORBIDDEN_WHITELIST_PREFIXES = [
  'agent.',
  'auth.',
  'onboarding.',
  'adapter.',
  'org.',
  'orgfs.',
  'autoupdate.',
  'upgrade.',
  'log.',
  'top.',
  'management.',
  'harness.',
  'terminal.',
  'pty.',
  'shell.',
];
const FORBIDDEN_WHITELIST_EXACT = new Set([]);
const ALLOWED_MOBILE_METHOD_PATTERNS = [
  /^daemon\.status$/,
  /^conversations\.(?:list|get|history|post)$/,
  /^message\.send(?:\.key_lookup)?$/,
  /^targets$/,
  /^attachments?\.[a-z0-9_.-]+$/,
];
const CATALOG_BOUNDED_CAPABILITY = 'client';
const REQUIRED_BASELINE_KEYS =['capability', 'file', 'gapId', 'group', 'pcMethodsOrPaths', 'reason'];

function loadTypeScript(root) {
  for (const pkgPath of [join(root, 'gui', 'package.json'), join(REPO_ROOT, 'gui', 'package.json')]) {
    if (existsSync(pkgPath)) {
      return createRequire(pkgPath)('typescript');
    }
  }
  throw new Error('unable to locate typescript under gui/node_modules');
}

export function parseAdmissionWhitelist(sourceText) {
  const whitelistMatch = sourceText.match(
    /MOBILE_WHITELIST\s*(?::[^=]+)?=\s*(?:frozenset\s*\(\s*\{([\s\S]*?)\}\s*\)|\(([\s\S]*?)\)|\[([\s\S]*?)\])/,
  );
  if (!whitelistMatch) throw new Error('MOBILE_WHITELIST definition not found in admission.py');
  const verifiedMatch = sourceText.match(
    /VERIFIED_WRITES\s*(?::[^=]+)?=\s*(?:frozenset\s*\(\s*\{([\s\S]*?)\}\s*\)|\(([\s\S]*?)\)|\[([\s\S]*?)\])/,
  );
  if (!verifiedMatch) throw new Error('VERIFIED_WRITES definition not found in admission.py');
  const extractStrings = body => {
    const cleaned = body.replace(/#[^\n]*/g, '');
    const values = [];
    for (const match of cleaned.matchAll(/["']([^"']+)["']/g)) values.push(match[1]);
    return values;
  };
  const methods = extractStrings(whitelistMatch[1] ?? whitelistMatch[2] ?? whitelistMatch[3] ?? '');
  const verifiedWrites = extractStrings(verifiedMatch[1] ?? verifiedMatch[2] ?? verifiedMatch[3] ?? '');
  if (methods.length === 0) throw new Error('MOBILE_WHITELIST parsed empty');
  return { methods: new Set(methods), verifiedWrites: new Set(verifiedWrites) };
}

function checkWhitelistIntegrity(whitelist, verifiedWrites, violations) {
  for (const method of verifiedWrites) {
    if (!whitelist.has(method)) {
      addViolation(
        violations,
        ADMISSION_REL,
        'verified-write-outside-whitelist',
        `VERIFIED_WRITES contains ${method} which is absent from MOBILE_WHITELIST`,
        { method },
      );
    }
  }
  for (const method of [...whitelist].sort()) {
    if (
      FORBIDDEN_WHITELIST_EXACT.has(method)
      || FORBIDDEN_WHITELIST_PREFIXES.some(prefix => method.startsWith(prefix))
    ) {
      addViolation(
        violations,
        ADMISSION_REL,
        'forbidden-pc-method-in-mobile-whitelist',
        `MOBILE_WHITELIST includes PC-only method ${method}`,
        { method },
      );
      continue;
    }
    if (!ALLOWED_MOBILE_METHOD_PATTERNS.some(pattern => pattern.test(method))) {
      addViolation(
        violations,
        ADMISSION_REL,
        'unaudited-method-in-mobile-whitelist',
        `MOBILE_WHITELIST includes method ${method} outside the design section 2 #5 mobile boundary`,
        { method },
      );
    }
  }
}

function checkTauriMobileConfigs(root, violations) {
  for (const rel of TAURI_MOBILE_CONFIGS) {
    const full = join(root, rel);
    if (!existsSync(full)) {
      addViolation(violations, rel, 'missing-tauri-mobile-config', `missing mobile config ${rel}`);
      continue;
    }
    let config;
    try {
      config = JSON.parse(readFileSync(full, 'utf8'));
    } catch (error) {
      addViolation(violations, rel, 'invalid-json', `failed to parse ${rel}: ${error.message}`);
      continue;
    }
    const app = config?.app;
    if (app?.withGlobalTauri !== false) {
      addViolation(violations, rel, 'global-tauri-enabled', 'app.withGlobalTauri must be false on mobile');
    }
    const csp = String(app?.security?.csp ?? '');
    if (!csp.includes("connect-src 'none'")) {
      addViolation(violations, rel, 'missing-csp-connect-none', "app.security.csp must enforce connect-src 'none'");
    }
    const caps = Array.isArray(app?.security?.capabilities) ? app.security.capabilities : [];
    for (const cap of caps) {
      const perms = Array.isArray(cap?.permissions) ? cap.permissions : [];
      if (perms.length > 0) {
        addViolation(
          violations,
          rel,
          'unexpected-tauri-mobile-permissions',
          `mobile Tauri capability ${cap?.identifier ?? '<unnamed>'} grants permissions: ${perms.join(', ')}`,
          { permissions: perms },
        );
      }
    }
  }
}

function extractGatedMethods(ts, expr, localGuards) {
  const methods = new Set();
  let usesGuard = false;
  let unguarded = false;
  const walk = node => {
    if (!node) return;
    if (ts.isParenthesizedExpression(node)) {
      walk(node.expression);
      return;
    }
    if (ts.isBinaryExpression(node)) {
      const op = node.operatorToken.kind;
      if (op === ts.SyntaxKind.AmpersandAmpersandToken) {
        const left = extractGatedMethods(ts, node.left, localGuards);
        const right = extractGatedMethods(ts, node.right, localGuards);
        if (left.usesGuard || right.usesGuard) {
          usesGuard = true;
          if (left.usesGuard) for (const m of left.methods) methods.add(m);
          if (right.usesGuard) for (const m of right.methods) methods.add(m);
          return;
        }
      }
      if (op === ts.SyntaxKind.BarBarToken) {
        const left = extractGatedMethods(ts, node.left, localGuards);
        const right = extractGatedMethods(ts, node.right, localGuards);
        if (left.usesGuard && right.usesGuard) {
          usesGuard = true;
          for (const m of left.methods) methods.add(m);
          for (const m of right.methods) methods.add(m);
          return;
        }
        unguarded = true;
        return;
      }
      if (op === ts.SyntaxKind.EqualsEqualsEqualsToken || op === ts.SyntaxKind.ExclamationEqualsEqualsToken) {
        if (node.right.kind === ts.SyntaxKind.NullKeyword || (ts.isIdentifier(node.right) && node.right.text === 'undefined')) {
          walk(node.left);
          return;
        }
        if (node.left.kind === ts.SyntaxKind.NullKeyword || (ts.isIdentifier(node.left) && node.left.text === 'undefined')) {
          walk(node.right);
          return;
        }
      }
    }
    if (ts.isCallExpression(node)) {
      if (ts.isIdentifier(node.expression)) {
        const fn = node.expression.text;
        if ((fn === 'served' || fn === 'declared') && node.arguments.length >= 1) {
          const method = stringLiteralText(ts, node.arguments[0]);
          if (method) {
            usesGuard = true;
            methods.add(method);
            return;
          }
        }
        if (fn === 'accessRefusal' && node.arguments.length >= 2) {
          const method = stringLiteralText(ts, node.arguments[1]);
          if (method) {
            usesGuard = true;
            methods.add(method);
            return;
          }
        }
      }
      if (
        ts.isPropertyAccessExpression(node.expression)
        && (node.expression.name.text === 'some' || node.expression.name.text === 'every')
        && ts.isArrayLiteralExpression(node.expression.expression)
      ) {
        const arrMethods = node.expression.expression.elements.map(el => stringLiteralText(ts, el)).filter(Boolean);
        if (arrMethods.length === node.expression.expression.elements.length && arrMethods.length > 0) {
          usesGuard = true;
          for (const m of arrMethods) methods.add(m);
          return;
        }
      }
    }
    if (ts.isIdentifier(node) && localGuards.has(node.text)) {
      const ref = localGuards.get(node.text);
      if (ref.usesGuard) {
        usesGuard = true;
        for (const m of ref.methods) methods.add(m);
        return;
      }
    }
    unguarded = true;
  };
  walk(expr);
  return { usesGuard: usesGuard && !unguarded, methods };
}

function conditionAllowsMobile(ts, expr, localGuards, whitelist) {
  if (ts.isParenthesizedExpression(expr)) return conditionAllowsMobile(ts, expr.expression, localGuards, whitelist);
  if (ts.isBinaryExpression(expr)) {
    const op = expr.operatorToken.kind;
    if (op === ts.SyntaxKind.AmpersandAmpersandToken) {
      return conditionAllowsMobile(ts, expr.left, localGuards, whitelist)
        && conditionAllowsMobile(ts, expr.right, localGuards, whitelist);
    }
    if (op === ts.SyntaxKind.BarBarToken) {
      return conditionAllowsMobile(ts, expr.left, localGuards, whitelist)
        || conditionAllowsMobile(ts, expr.right, localGuards, whitelist);
    }
    if (
      op === ts.SyntaxKind.EqualsEqualsEqualsToken
      && (expr.right.kind === ts.SyntaxKind.NullKeyword || (ts.isIdentifier(expr.right) && expr.right.text === 'undefined'))
      && ts.isCallExpression(expr.left)
      && ts.isIdentifier(expr.left.expression)
      && expr.left.expression.text === 'accessRefusal'
      && expr.left.arguments.length >= 2
    ) {
      const method = stringLiteralText(ts, expr.left.arguments[1]);
      return method ? whitelist.has(method) : true;
    }
    if (op === ts.SyntaxKind.ExclamationEqualsEqualsToken && ts.isIdentifier(expr.right) && expr.right.text === 'undefined') {
      return conditionAllowsMobile(ts, expr.left, localGuards, whitelist);
    }
    if (op === ts.SyntaxKind.EqualsEqualsEqualsToken && ts.isIdentifier(expr.right) && expr.right.text === 'undefined') {
      return !conditionAllowsMobile(ts, expr.left, localGuards, whitelist);
    }
  }
  if (ts.isCallExpression(expr)) {
    if (ts.isIdentifier(expr.expression)) {
      const fn = expr.expression.text;
      if ((fn === 'served' || fn === 'declared') && expr.arguments.length >= 1) {
        const method = stringLiteralText(ts, expr.arguments[0]);
        return method ? whitelist.has(method) : true;
      }
    }
    if (ts.isPropertyAccessExpression(expr.expression) && ts.isArrayLiteralExpression(expr.expression.expression)) {
      const items = expr.expression.expression.elements.map(el => stringLiteralText(ts, el)).filter(Boolean);
      if (items.length === expr.expression.expression.elements.length && items.length > 0) {
        if (expr.expression.name.text === 'some') return items.some(m => whitelist.has(m));
        if (expr.expression.name.text === 'every') return items.every(m => whitelist.has(m));
      }
    }
  }
  if (ts.isIdentifier(expr) && localGuards.has(expr.text)) return localGuards.get(expr.text).allowsMobile;
  return true;
}

function loadBaseline(root, violations) {
  const full = join(root, BASELINE_REL);
  if (!existsSync(full)) {
    addViolation(violations, BASELINE_REL, 'missing-baseline', `missing ${BASELINE_REL}`);
    return null;
  }
  let data;
  try {
    data = JSON.parse(readFileSync(full, 'utf8'));
  } catch (error) {
    addViolation(violations, BASELINE_REL, 'invalid-baseline-json', error.message);
    return null;
  }
  if (data?.version !== 1 || data?.policy !== 'shrink-only' || !Array.isArray(data?.unconditionalPcCapabilities)) {
    addViolation(violations, BASELINE_REL, 'invalid-baseline-schema', 'baseline must declare version 1, policy shrink-only, and unconditionalPcCapabilities array');
    return null;
  }
  const byCapability = new Map();
  for (const row of data.unconditionalPcCapabilities) {
    if (!row || typeof row !== 'object') {
      addViolation(violations, BASELINE_REL, 'invalid-baseline-row', 'baseline row must be an object');
      continue;
    }
    const keys = Object.keys(row).sort();
    if (JSON.stringify(keys) !== JSON.stringify(REQUIRED_BASELINE_KEYS)) {
      addViolation(
        violations,
        BASELINE_REL,
        'invalid-baseline-row-keys',
        `baseline row keys must be [${REQUIRED_BASELINE_KEYS.join(', ')}], got [${keys.join(', ')}]`,
      );
      continue;
    }
    if (
      typeof row.capability !== 'string' || !row.capability.trim()
      || typeof row.gapId !== 'string' || !/^GAP-\d+$/.test(row.gapId)
      || typeof row.reason !== 'string' || !row.reason.trim()
      || !Array.isArray(row.pcMethodsOrPaths) || row.pcMethodsOrPaths.length === 0
    ) {
      addViolation(
        violations,
        BASELINE_REL,
        'invalid-baseline-row-values',
        `baseline row for ${row.capability ?? '<unknown>'} has invalid gapId, reason, or pcMethodsOrPaths`,
      );
      continue;
    }
    if (byCapability.has(row.capability)) {
      addViolation(violations, BASELINE_REL, 'duplicate-baseline-row', `duplicate baseline entry for ${row.capability}`);
      continue;
    }
    byCapability.set(row.capability, row);
  }
  return byCapability;
}

function checkBaselineShrinkOnly(root, baseRef, headMap, violations) {
  if (!baseRef) return;
  let baseText;
  try {
    baseText = execFileSync('git', ['-C', root, 'show', `${baseRef}:${BASELINE_REL}`], {
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
  } catch (error) {
    const stderr = String(error?.stderr ?? '');
    if (stderr.includes('exists on disk, but not in') || stderr.includes('does not exist in')) return;
    addViolation(
      violations,
      BASELINE_REL,
      'base-ref-unreadable',
      `failed to read ${BASELINE_REL} from --base-ref ${baseRef}: ${stderr.trim() || error.message}`,
    );
    return;
  }
  let baseData;
  try {
    baseData = JSON.parse(baseText);
  } catch (error) {
    addViolation(violations, BASELINE_REL, 'base-baseline-invalid', `base baseline is invalid JSON: ${error.message}`);
    return;
  }
  const baseCaps = new Set((baseData?.unconditionalPcCapabilities ?? []).map(row => row.capability));
  for (const cap of headMap.keys()) {
    if (!baseCaps.has(cap)) {
      addViolation(
        violations,
        BASELINE_REL,
        'baseline-growth-forbidden',
        `shrink-only baseline cannot add new unconditional PC capability ${cap} relative to ${baseRef}`,
        { capability: cap },
      );
    }
  }
}

function checkCapabilitiesTsx(ts, root, whitelist, baseRef, catalogBounded, violations) {
  const rel = 'gui/src/app/capabilities.tsx';
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  const baseline = loadBaseline(root, violations);
  if (baseline) checkBaselineShrinkOnly(root, baseRef, baseline, violations);

  let fnDecl = null;
  visitAst(ts, sf, node => {
    if (ts.isFunctionDeclaration(node) && node.name?.text === 'createConnectedGuiCapabilities') fnDecl = node;
  });
  if (!fnDecl || !fnDecl.body) {
    addViolation(violations, rel, 'missing-capabilities-factory', 'createConnectedGuiCapabilities not found');
    return;
  }

  const localGuards = new Map();
  const clientFromConnection = matchesExpression(ts, constInitializer(ts, fnDecl.body.statements, 'client'), 'connection.client');
  for (const stmt of fnDecl.body.statements) {
    if (!ts.isVariableStatement(stmt)) continue;
    for (const decl of stmt.declarationList.declarations) {
      if (!ts.isIdentifier(decl.name) || !decl.initializer) continue;
      const name = decl.name.text;
      if (ts.isConditionalExpression(decl.initializer)) {
        const cond = decl.initializer.condition;
        const whenTrueUndef = ts.isIdentifier(decl.initializer.whenTrue) && decl.initializer.whenTrue.text === 'undefined';
        const whenFalseUndef = ts.isIdentifier(decl.initializer.whenFalse) && decl.initializer.whenFalse.text === 'undefined';
        if (whenFalseUndef || whenTrueUndef) {
          const info = extractGatedMethods(ts, cond, localGuards);
          const allows = conditionAllowsMobile(ts, cond, localGuards, whitelist);
          localGuards.set(name, {
            usesGuard: info.usesGuard,
            methods: info.methods,
            allowsMobile: whenFalseUndef ? allows : !allows,
          });
          continue;
        }
      }
      const info = extractGatedMethods(ts, decl.initializer, localGuards);
      if (info.usesGuard) {
        localGuards.set(name, {
          usesGuard: true,
          methods: info.methods,
          allowsMobile: conditionAllowsMobile(ts, decl.initializer, localGuards, whitelist),
        });
      }
    }
  }

  const returns = ownReturns(ts, fnDecl.body);
  const returnStmt = fnDecl.body.statements.at(-1);
  if (returns.length !== 1 || returns[0] !== returnStmt) {
    addViolation(violations, rel, 'unconditional-capability-on-mobile',
      'createConnectedGuiCapabilities must expose client through one final capability object', { capability: 'client' });
    return;
  }
  const returnedObj = returnStmt?.expression ? unwrapParensAndFreeze(ts, returnStmt.expression) : null;
  if (!returnedObj || !ts.isObjectLiteralExpression(returnedObj)) {
    addViolation(violations, rel, 'missing-capabilities-return', 'createConnectedGuiCapabilities must return an object literal');
    return;
  }

  const matchedBaseline = new Set();
  for (const prop of returnedObj.properties) {
    if (ts.isPropertyAssignment(prop) || ts.isShorthandPropertyAssignment(prop)) {
      const key = propertyNameText(ts, prop.name);
      if (!key || SAFE_UNCONDITIONAL_CAPABILITIES.has(key)) continue;
      const isClient = key === CATALOG_BOUNDED_CAPABILITY;
      if (isClient) {
        if (catalogBounded && clientFromConnection && ts.isShorthandPropertyAssignment(prop)) continue;
      } else if (baseline?.has(key)) {
        matchedBaseline.add(key);
        continue;
      }
      const boundNote = isClient
        ? ' (client must come from a connection that fails closed on descriptor.methods and receives the mobile catalog from mobile-shell.tsx)'
        : '';
      addViolation(
        violations,
        rel,
        'unconditional-capability-on-mobile',
        `createConnectedGuiCapabilities attaches ${key} unconditionally; gate it behind a daemon method check or mobile exclusion${boundNote}`,
        { capability: key },
      );
      continue;
    }
    if (ts.isSpreadAssignment(prop)) {
      const expr = unwrapParensAndFreeze(ts, prop.expression);
      if (!expr || !ts.isConditionalExpression(expr)) {
        addViolation(
          violations,
          rel,
          'opaque-capability-spread',
          'spread inside createConnectedGuiCapabilities must be a conditional expression gated by method availability',
        );
        continue;
      }
      const trueObj = unwrapParensAndFreeze(ts, expr.whenTrue);
      const falseObj = unwrapParensAndFreeze(ts, expr.whenFalse);
      const branches = [];
      if (trueObj && ts.isObjectLiteralExpression(trueObj) && trueObj.properties.length > 0) {
        branches.push({ obj: trueObj, activeWhenCondTrue: true });
      }
      if (falseObj && ts.isObjectLiteralExpression(falseObj) && falseObj.properties.length > 0) {
        branches.push({ obj: falseObj, activeWhenCondTrue: false });
      }
      const condAllows = conditionAllowsMobile(ts, expr.condition, localGuards, whitelist);
      const guardInfo = extractGatedMethods(ts, expr.condition, localGuards);
      for (const branch of branches) {
        const mobileReachable = branch.activeWhenCondTrue ? condAllows : !condAllows;
        for (const innerProp of branch.obj.properties) {
          const key = (ts.isPropertyAssignment(innerProp) || ts.isShorthandPropertyAssignment(innerProp))
            ? propertyNameText(ts, innerProp.name)
            : null;
          if (!key || SAFE_UNCONDITIONAL_CAPABILITIES.has(key) || !mobileReachable) continue;
          const allowedMethods = ALLOWED_MOBILE_GATED_CAPABILITIES.get(key);
          if (allowedMethods) {
            const matchedMobileMethods = [...guardInfo.methods].filter(m => whitelist.has(m));
            if (matchedMobileMethods.length > 0 && matchedMobileMethods.every(m => allowedMethods.has(m))) continue;
          }
          addViolation(
            violations,
            rel,
            'mobile-reachable-pc-capability',
            `capability ${key} is reachable in mobile mode under MOBILE_WHITELIST`,
            { capability: key, gatingMethods: [...guardInfo.methods].sort() },
          );
        }
      }
    }
  }

  if (baseline) {
    for (const cap of baseline.keys()) {
      if (!matchedBaseline.has(cap)) {
        addViolation(
          violations,
          BASELINE_REL,
          'stale-baseline-entry',
          `baseline entry ${cap} is no longer unconditionally attached in capabilities.tsx; remove it to shrink the baseline`,
          { capability: cap },
        );
      }
    }
  }
}

export function runGuiBoundaryCheck({ root = REPO_ROOT, baseRef = null } = {}) {
  const resolvedRoot = resolve(root);
  const violations = [];
  const admissionPath = join(resolvedRoot, ADMISSION_REL);
  if (!existsSync(admissionPath)) {
    addViolation(violations, ADMISSION_REL, 'missing-admission-file', `missing ${ADMISSION_REL}`);
    return { status: 'FAIL', whitelist: [], verifiedWrites: [], mobileGuiMethods: [], violations };
  }
  let whitelist;
  let verifiedWrites;
  try {
    ({ methods: whitelist, verifiedWrites } = parseAdmissionWhitelist(readFileSync(admissionPath, 'utf8')));
  } catch (error) {
    addViolation(violations, ADMISSION_REL, 'admission-parse-error', error.message);
    return { status: 'FAIL', whitelist: [], verifiedWrites: [], mobileGuiMethods: [], violations };
  }

  checkWhitelistIntegrity(whitelist, verifiedWrites, violations);
  checkTauriMobileConfigs(resolvedRoot, violations);

  const ts = loadTypeScript(resolvedRoot);
  const mainPassesMobileProjection = checkMainTsx(ts, resolvedRoot, violations);
  const mobileShell = checkMobileShellTsx(ts, resolvedRoot, whitelist, violations);
  const mobileForwardsCatalog = mobileShell?.forwardsCatalog === true;
  const connectionFailClosed = checkConnectionTs(ts, resolvedRoot, violations) === true;
  const catalogBoundedClient = mobileForwardsCatalog && connectionFailClosed;
  checkCapabilitiesTsx(ts, resolvedRoot, whitelist, baseRef, catalogBoundedClient, violations);
  checkHiddenPages(ts, resolvedRoot, whitelist, violations);
  checkMobileAdapters(ts, resolvedRoot, whitelist, violations);
  checkMobileReachableComponents(ts, resolvedRoot, violations, {
    accountProjected: mainPassesMobileProjection && mobileShell?.accountProjected === true,
  });
  checkForbiddenTuiAttach(ts, resolvedRoot, violations);

  const mobileGuiMethods = [
    'daemon.status',
    'conversations.list',
    'conversations.get',
    'conversations.history',
    'conversations.post',
    'message.send',
    'message.send.key_lookup',
  ].filter(method => whitelist.has(method)).sort();

  return {
    status: violations.length === 0 ? 'PASS' : 'FAIL',
    whitelist: [...whitelist].sort(),
    verifiedWrites: [...verifiedWrites].sort(),
    mobileGuiMethods,
    catalogBoundedClient,
    violations,
  };
}

function main(argv) {
  let root = REPO_ROOT;
  let baseRef = null;
  let asJson = false;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--root') root = argv[++i];
    else if (arg === '--base-ref') baseRef = argv[++i];
    else if (arg === '--json') asJson = true;
    else {
      console.error(`unknown argument: ${arg}`);
      process.exit(2);
    }
  }
  const report = runGuiBoundaryCheck({ root, baseRef });
  if (asJson) {
    console.log(JSON.stringify(report, null, 2));
  } else if (report.status === 'PASS') {
    console.log(`mobile-gui-boundary: PASS (whitelist=${report.whitelist.length} methods)`);
  } else {
    console.error(`mobile-gui-boundary: FAIL (${report.violations.length} violation(s))`);
    for (const item of report.violations) {
      console.error(`  - ${item.file} [${item.kind}] ${item.detail}`);
    }
  }
  process.exit(report.status === 'PASS' ? 0 : 1);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main(process.argv.slice(2));
}
