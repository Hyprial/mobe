#!/usr/bin/env node
/**
 * Layer 3 mobile regression guard: the phone reaches its computer only through the shared GUI path.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Verifies Tauri mobile configs (tauri.android.conf.json, tauri.ios.conf.json)
 *   enforce withGlobalTauri=false, CSP connect-src 'none', and empty permission
 *   grants.
 * - Uses the TypeScript Compiler API (shared helpers in
 *   scripts/ci/mobile_gui_ast_checks.mjs) to verify the mobile-shell entry,
 *   fail-closed connection gating, method gating of every capability with a
 *   shrink-only ledger (scripts/ci/mobile-gui-boundary-baseline.json), and the
 *   absence of agent.tui.attach in shared gui/src.
 *
 * Decision record (#569 mobile guard, 2026-12-09; gate rule change ruled A by
 * the coordinator, conditions recorded in the PR):
 * - capabilities.client is the generated daemon client every route module
 *   builds its ports from. It is a bounded handle: connection.ts refuses any
 *   method outside descriptor.methods before dispatch, and mobile-shell.tsx
 *   builds that connection from the catalog the computer sent. So `client`
 *   alone (by name) is accepted unconditionally, and only when both of those
 *   checks pass in the same run; otherwise it is reported as
 *   unconditional-capability-on-mobile.
 *
 * Decision update (#2429, 2026-12-24; owner: a paired phone is its user):
 * - The daemon decides per connection what a phone may call and sends that
 *   catalog, so this check no longer reads the old fixed method list of
 *   admission.py and no longer decides which method families a phone may have.
 *   admission.py and its own tests own that.
 * - What stays here is that the page follows the catalog: a capability must not
 *   exist when no method is served (`possibleWithoutMethods`), and the account is
 *   accepted only in its reviewed assembly (ACCOUNT_ASSEMBLY).
 * - What the check does not know, it reports. A spread has one condition and two
 *   object literals of plainly named capabilities; a guard variable is a const.
 * - The ledger is empty: account has that check and agentAdapterBindings is
 *   gated on adapter.list.
 */
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import {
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

const BASELINE_REL = 'scripts/ci/mobile-gui-boundary-baseline.json';
const TAURI_MOBILE_CONFIGS = [
  'clients/native/src-tauri/tauri.android.conf.json',
  'clients/native/src-tauri/tauri.ios.conf.json',
];

const CATALOG_BOUNDED_CAPABILITY = 'client';
const ACCOUNT_CAPABILITY = 'account';
const ACCOUNT_ASSEMBLY = `pairedAccount
  ? createPairedAccountActions(connectedAccount, pairedAccount, served('onboarding.status')) : connectedAccount`;
const REQUIRED_BASELINE_KEYS =['capability', 'file', 'gapId', 'group', 'pcMethodsOrPaths', 'reason'];

function loadTypeScript(root) {
  for (const pkgPath of [join(root, 'gui', 'package.json'), join(REPO_ROOT, 'gui', 'package.json')]) {
    if (existsSync(pkgPath)) {
      return createRequire(pkgPath)('typescript');
    }
  }
  throw new Error('unable to locate typescript under gui/node_modules');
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

function isUndefinedOrNull(ts, node) {
  return node.kind === ts.SyntaxKind.NullKeyword || (ts.isIdentifier(node) && node.text === 'undefined');
}

function refusesEveryListedMethod(ts, call) {
  const [callback] = call.arguments;
  const parameter = callback && ts.isArrowFunction(callback) && callback.parameters.length === 1 ? callback.parameters[0].name : null;
  if (!parameter || !ts.isIdentifier(parameter) || call.arguments.length !== 1) return false;
  return matchesExpression(ts, callback.body, `accessRefusal(methodAccess, ${parameter.text}) === null`)
    || matchesExpression(ts, callback.body, `served(${parameter.text})`);
}

/** Whether `expr` can come out as `wanted` when the computer serves no method. What is not understood can be either. */
function possibleWithoutMethods(ts, expr, wanted, localGuards) {
  const possible = (node, value) => possibleWithoutMethods(ts, node, value, localGuards);
  if (ts.isParenthesizedExpression(expr)) return possible(expr.expression, wanted);
  if (expr.kind === ts.SyntaxKind.TrueKeyword) return wanted;
  if (expr.kind === ts.SyntaxKind.FalseKeyword || isUndefinedOrNull(ts, expr)) return !wanted;
  if (ts.isPrefixUnaryExpression(expr) && expr.operator === ts.SyntaxKind.ExclamationToken) return possible(expr.operand, !wanted);
  if (ts.isBinaryExpression(expr)) {
    const { left, right } = expr;
    const op = expr.operatorToken.kind;
    if (op === ts.SyntaxKind.AmpersandAmpersandToken || op === ts.SyntaxKind.BarBarToken) {
      const needsBoth = (op === ts.SyntaxKind.AmpersandAmpersandToken) === wanted;
      return needsBoth ? possible(left, wanted) && possible(right, wanted) : possible(left, wanted) || possible(right, wanted);
    }
    const same = op === ts.SyntaxKind.EqualsEqualsEqualsToken;
    if ((same || op === ts.SyntaxKind.ExclamationEqualsEqualsToken) && isUndefinedOrNull(ts, right)) {
      if (ts.isCallExpression(left) && ts.isIdentifier(left.expression) && left.expression.text === 'accessRefusal') {
        const refused = right.kind === ts.SyntaxKind.NullKeyword && Boolean(stringLiteralText(ts, left.arguments[1]));
        return !refused || wanted !== same;
      }
      const guard = ts.isIdentifier(left) && right.kind !== ts.SyntaxKind.NullKeyword ? localGuards.get(left.text) : undefined;
      if (guard?.defined) return guard.defined(same ? !wanted : wanted);
    }
    return true;
  }
  if (ts.isCallExpression(expr)) {
    const callee = expr.expression;
    if (ts.isIdentifier(callee) && (callee.text === 'served' || callee.text === 'declared')) {
      return !stringLiteralText(ts, expr.arguments[0]) || !wanted;
    }
    if (ts.isPropertyAccessExpression(callee) && ts.isArrayLiteralExpression(callee.expression)
      && (callee.name.text === 'some' || callee.name.text === 'every')) {
      const { elements } = callee.expression;
      const listed = elements.length > 0 && elements.every(element => stringLiteralText(ts, element));
      return !(listed && refusesEveryListedMethod(ts, expr)) || !wanted;
    }
  }
  if (ts.isIdentifier(expr) && localGuards.has(expr.text)) return localGuards.get(expr.text).possible(wanted);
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

function checkCapabilitiesTsx(ts, root, baseRef, catalogBounded, violations) {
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
  const accountAssembled = matchesExpression(ts, constInitializer(ts, fnDecl.body.statements, ACCOUNT_CAPABILITY), ACCOUNT_ASSEMBLY);
  for (const stmt of fnDecl.body.statements) {
    if (!ts.isVariableStatement(stmt) || !(stmt.declarationList.flags & ts.NodeFlags.Const)) continue;
    for (const decl of stmt.declarationList.declarations) {
      if (!ts.isIdentifier(decl.name) || !decl.initializer) continue;
      const name = decl.name.text;
      if (ts.isConditionalExpression(decl.initializer)) {
        const cond = decl.initializer.condition;
        const whenTrueUndef = ts.isIdentifier(decl.initializer.whenTrue) && decl.initializer.whenTrue.text === 'undefined';
        const whenFalseUndef = ts.isIdentifier(decl.initializer.whenFalse) && decl.initializer.whenFalse.text === 'undefined';
        if (whenFalseUndef || whenTrueUndef) {
          const info = extractGatedMethods(ts, cond, localGuards);
          const defined = value => possibleWithoutMethods(ts, cond, whenFalseUndef ? value : !value, localGuards);
          localGuards.set(name, {
            usesGuard: info.usesGuard,
            methods: info.methods,
            defined,
            possible: value => !value || defined(true),
          });
          continue;
        }
      }
      const info = extractGatedMethods(ts, decl.initializer, localGuards);
      if (info.usesGuard) {
        localGuards.set(name, {
          usesGuard: true,
          methods: info.methods,
          possible: value => possibleWithoutMethods(ts, decl.initializer, value, localGuards),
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

  const reportOpaque = message => addViolation(violations, rel, 'opaque-capability-spread', `createConnectedGuiCapabilities: ${message}`);
  const matchedBaseline = new Set();
  for (const prop of returnedObj.properties) {
    if (ts.isPropertyAssignment(prop) || ts.isShorthandPropertyAssignment(prop)) {
      const key = propertyNameText(ts, prop.name);
      if (!key) {
        reportOpaque('a capability needs a fixed name');
        continue;
      }
      if (SAFE_UNCONDITIONAL_CAPABILITIES.has(key)) continue;
      if (key === ACCOUNT_CAPABILITY && accountAssembled && ts.isShorthandPropertyAssignment(prop)) continue;
      const isClient = key === CATALOG_BOUNDED_CAPABILITY;
      if (isClient) {
        if (catalogBounded && clientFromConnection && ts.isShorthandPropertyAssignment(prop)) continue;
      } else if (baseline?.has(key)) {
        matchedBaseline.add(key);
        continue;
      }
      const boundNote = isClient
        ? ' (client must come from a connection that fails closed on descriptor.methods and receives the catalog from mobile-shell.tsx)'
        : '';
      addViolation(
        violations,
        rel,
        'unconditional-capability-on-mobile',
        `createConnectedGuiCapabilities attaches ${key} unconditionally; gate it behind a daemon method check${boundNote}`,
        { capability: key },
      );
      continue;
    }
    if (ts.isSpreadAssignment(prop)) {
      const expr = unwrapParensAndFreeze(ts, prop.expression);
      if (!expr || !ts.isConditionalExpression(expr)) {
        reportOpaque('a spread must be a conditional expression gated by method availability');
        continue;
      }
      const branches = [
        { obj: unwrapParensAndFreeze(ts, expr.whenTrue), activeWhenCondTrue: true },
        { obj: unwrapParensAndFreeze(ts, expr.whenFalse), activeWhenCondTrue: false },
      ];
      if (branches.some(({ obj }) => !obj || !ts.isObjectLiteralExpression(obj))) {
        reportOpaque('each branch of a spread must be an object literal; write the capabilities there, not in a call, a variable or another condition');
        continue;
      }
      const guardInfo = extractGatedMethods(ts, expr.condition, localGuards);
      for (const branch of branches) {
        const unguarded = possibleWithoutMethods(ts, expr.condition, branch.activeWhenCondTrue, localGuards);
        for (const innerProp of branch.obj.properties) {
          const key = (ts.isPropertyAssignment(innerProp) || ts.isShorthandPropertyAssignment(innerProp))
            ? propertyNameText(ts, innerProp.name)
            : null;
          if (!key) {
            reportOpaque('a branch may hold only capabilities with a fixed name; give a nested spread its own condition at the top level');
            continue;
          }
          if (SAFE_UNCONDITIONAL_CAPABILITIES.has(key) || !unguarded) continue;
          addViolation(
            violations,
            rel,
            'capability-without-method-guard',
            `capability ${key} is attached even when the computer serves none of its methods`,
            { capability: key, gatingMethods: [...guardInfo.methods].sort() },
          );
        }
      }
      continue;
    }
    reportOpaque('write a capability as a property, not as a method or accessor');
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
  checkTauriMobileConfigs(resolvedRoot, violations);

  const ts = loadTypeScript(resolvedRoot);
  checkMainTsx(ts, resolvedRoot, violations);
  const mobileForwardsCatalog = checkMobileShellTsx(ts, resolvedRoot, violations) === true;
  const connectionFailClosed = checkConnectionTs(ts, resolvedRoot, violations) === true;
  const catalogBoundedClient = mobileForwardsCatalog && connectionFailClosed;
  checkCapabilitiesTsx(ts, resolvedRoot, baseRef, catalogBoundedClient, violations);
  checkHiddenPages(ts, resolvedRoot, violations);
  checkMobileAdapters(ts, resolvedRoot, violations);
  checkMobileReachableComponents(ts, resolvedRoot, violations);
  checkForbiddenTuiAttach(ts, resolvedRoot, violations);

  return {
    status: violations.length === 0 ? 'PASS' : 'FAIL',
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
    console.log('mobile-gui-boundary: PASS');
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
