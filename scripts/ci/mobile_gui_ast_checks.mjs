/**
 * TypeScript AST helpers for Layer 3 mobile GUI boundary checks.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Separated from check_mobile_gui_boundary.mjs to keep every CI script well
 *   within the 1000-line structural limit while sharing TypeScript Compiler API
 *   helpers across mobile shell, connection, capability, and page checks.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';

export const SAFE_UNCONDITIONAL_CAPABILITIES = new Set([
  'firstRun',
  'firstRunWizardEnabled',
  'methodAccess',
  'groupPost',
  'chatSend',
  'chatSession',
]);
export const ALLOWED_MOBILE_GATED_CAPABILITIES = new Map([
  ['localManagement', new Set(['daemon.status'])],
  ['messageRead', new Set(['conversations.list'])],
]);
const FORBIDDEN_NETWORK_IDENTS = new Set([
  'fetch',
  'XMLHttpRequest',
  'WebSocket',
  'EventSource',
  'HttpTransport',
]);
const MOBILE_REACHABLE_COMPONENT_FILES = [
  'gui/src/app/AppShell.tsx',
  'gui/src/pages/StartPage.tsx',
  'gui/src/pages/DevicePage.tsx',
  'gui/src/pages/SettingsPage.tsx',
  'gui/src/components/Rail.tsx',
  'gui/src/features/settings/impl/LocalManagementSection.tsx',
  'gui/src/features/chat-channels/impl/MessageSessionsSection.tsx',
  'gui/src/features/account/impl/AccountLoginSection.tsx',
];
const FORBIDDEN_MOBILE_COMPONENT_CAPS = new Set([
  'account',
  'agentAdapterBindings',
  'agentProviderLoginFiles',
  'agentProviderLoginFilePicker',
]);
const FORBIDDEN_MOBILE_COMPONENT_RPC_LITERALS = new Set([
  'agent.start',
  'agent.tui.attach',
  'onboarding.initialize',
  'auth.login.begin',
  'auth.relogin',
  'auth.logout',
  'HARNESS_BINARY_MISSING',
]);

export function addViolation(violations, file, kind, detail, extra = {}) {
  violations.push({ layer: 'gui', file, kind, detail, ...extra });
}

export function parseTsFile(ts, root, rel) {
  const full = join(root, rel);
  if (!existsSync(full)) return null;
  return ts.createSourceFile(full, readFileSync(full, 'utf8'), ts.ScriptTarget.Latest, true);
}

export function visitAst(ts, node, fn) {
  fn(node);
  ts.forEachChild(node, child => visitAst(ts, child, fn));
}

export function propertyNameText(ts, nameNode) {
  if (!nameNode) return null;
  if (ts.isIdentifier(nameNode) || ts.isStringLiteral(nameNode) || ts.isNoSubstitutionTemplateLiteral(nameNode)) {
    return nameNode.text;
  }
  return null;
}

export function stringLiteralText(ts, node) {
  if (!node) return null;
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  return null;
}

export function unwrapParensAndFreeze(ts, expr) {
  let current = expr;
  while (current) {
    if (ts.isParenthesizedExpression(current) || ts.isAsExpression(current) || ts.isSatisfiesExpression(current)) {
      current = current.expression;
      continue;
    }
    if (
      ts.isCallExpression(current)
      && ts.isPropertyAccessExpression(current.expression)
      && ts.isIdentifier(current.expression.expression)
      && current.expression.expression.text === 'Object'
      && current.expression.name.text === 'freeze'
      && current.arguments.length >= 1
    ) {
      current = current.arguments[0];
      continue;
    }
    break;
  }
  return current;
}

export function checkMainTsx(ts, root, violations) {
  const rel = 'gui/src/main.tsx';
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  let callsBridge = false;
  let rendersMobileRoot = false;
  visitAst(ts, sf, node => {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 'getMobileShellBridge') {
      callsBridge = true;
    }
    if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node))
      && ts.isIdentifier(node.tagName) && node.tagName.text === 'MobileShellRoot') {
      rendersMobileRoot = true;
    }
  });
  if (!callsBridge || !rendersMobileRoot) {
    addViolation(
      violations,
      rel,
      'missing-mobile-shell-entry',
      'gui/src/main.tsx must detect getMobileShellBridge() and mount MobileShellRoot before desktop bootstrap',
    );
  }
}

export function checkMobileShellTsx(ts, root, whitelist, violations) {
  const rel = 'gui/src/app/backend/mobile-shell.tsx';
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  let foundCreateMobileCapabilities = false;
  let wizardForcedFalse = false;
  let firstRunKeysValid = false;
  let foundCreateBackendConnection = false;
  let forwardsDescriptorMethods = false;
  let forwardsVerifiedWrites = false;

  visitAst(ts, sf, node => {
    if (ts.isIdentifier(node) && FORBIDDEN_NETWORK_IDENTS.has(node.text)) {
      const parent = node.parent;
      if (!(ts.isPropertyAssignment(parent) && parent.name === node)) {
        addViolation(
          violations,
          rel,
          'mobile-shell-network-primitive',
          `mobile-shell.tsx must not reference network primitive ${node.text}`,
          { symbol: node.text },
        );
      }
    }
    const lit = stringLiteralText(ts, node);
    if (lit !== null && lit.includes('/daemon/')) {
      addViolation(
        violations,
        rel,
        'mobile-shell-daemon-http-path',
        `mobile-shell.tsx must not reference HTTP path ${lit}`,
        { literal: lit },
      );
    }
    if (ts.isCallExpression(node)) {
      if (ts.isIdentifier(node.expression) && node.expression.text === 'createBackendConnection') {
        foundCreateBackendConnection = true;
        const descriptorArg = node.arguments[1] ? unwrapParensAndFreeze(ts, node.arguments[1]) : null;
        if (descriptorArg && ts.isObjectLiteralExpression(descriptorArg)) {
          for (const prop of descriptorArg.properties) {
            if (!ts.isPropertyAssignment(prop)) continue;
            const key = propertyNameText(ts, prop.name);
            const initText = prop.initializer.getText(sf);
            if (key === 'methods' && initText === 'descriptor.methods') forwardsDescriptorMethods = true;
            if (key === 'verifiedWrites' && initText === 'descriptor.verifiedWrites') forwardsVerifiedWrites = true;
          }
        }
      }
      if (
        ts.isPropertyAccessExpression(node.expression)
        && node.expression.name.text === 'invoke'
        && node.arguments.length >= 1
      ) {
        const methodLit = stringLiteralText(ts, node.arguments[0]);
        if (methodLit !== null && !whitelist.has(methodLit)) {
          addViolation(
            violations,
            rel,
            'mobile-shell-non-whitelisted-invoke',
            `mobile-shell.tsx invokes method ${methodLit} outside MOBILE_WHITELIST`,
            { method: methodLit },
          );
        }
      }
    }
    if (ts.isFunctionDeclaration(node) && node.name?.text === 'createMobileCapabilities' && node.body) {
      foundCreateMobileCapabilities = true;
      visitAst(ts, node.body, inner => {
        if (!ts.isReturnStatement(inner) || !inner.expression) return;
        const obj = unwrapParensAndFreeze(ts, inner.expression);
        if (!obj || !ts.isObjectLiteralExpression(obj)) return;
        for (const prop of obj.properties) {
          if (!ts.isPropertyAssignment(prop)) continue;
          const key = propertyNameText(ts, prop.name);
          const init = unwrapParensAndFreeze(ts, prop.initializer);
          if (key === 'firstRunWizardEnabled' && init?.kind === ts.SyntaxKind.FalseKeyword) {
            wizardForcedFalse = true;
          }
          if (key === 'firstRun') {
            const frObj = unwrapParensAndFreeze(ts, prop.initializer);
            if (frObj && ts.isObjectLiteralExpression(frObj)) {
              const keys = frObj.properties.map(p =>
                (ts.isPropertyAssignment(p) || ts.isMethodDeclaration(p) || ts.isShorthandPropertyAssignment(p))
                  ? propertyNameText(ts, p.name)
                  : '<spread>',
              );
              if (keys.length === 1 && keys[0] === 'getAccountState') {
                firstRunKeysValid = true;
              } else {
                addViolation(
                  violations,
                  rel,
                  'mobile-first-run-expanded',
                  `createMobileCapabilities.firstRun must only expose getAccountState, found [${keys.join(', ')}]`,
                  { keys },
                );
              }
            }
          }
        }
      });
    }
  });

  if (!foundCreateMobileCapabilities) {
    addViolation(violations, rel, 'missing-create-mobile-capabilities', 'createMobileCapabilities not found');
  } else {
    if (!wizardForcedFalse) {
      addViolation(violations, rel, 'mobile-wizard-not-disabled', 'createMobileCapabilities must set firstRunWizardEnabled: false');
    }
    if (!firstRunKeysValid) {
      addViolation(violations, rel, 'mobile-first-run-invalid', 'createMobileCapabilities must override firstRun with getAccountState only');
    }
  }
  if (!foundCreateBackendConnection || !forwardsDescriptorMethods || !forwardsVerifiedWrites) {
    addViolation(
      violations,
      rel,
      'mobile-backend-connection-missing',
      'mobile-shell.tsx must construct createBackendConnection forwarding descriptor.methods and descriptor.verifiedWrites',
    );
  }
}

export function checkConnectionTs(ts, root, violations) {
  const rel = 'gui/src/app/backend/connection.ts';
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  let readsDescriptorMethods = false;
  let checksMethodAccessBeforeInvoke = false;
  let throwsNotDispatchedRefusal = false;
  visitAst(ts, sf, node => {
    if (
      ts.isPropertyAccessExpression(node)
      && node.name.text === 'methods'
      && ts.isIdentifier(node.expression)
      && node.expression.text === 'descriptor'
    ) {
      readsDescriptorMethods = true;
    }
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 'methodAccess') {
      checksMethodAccessBeforeInvoke = true;
    }
    if (
      ts.isNewExpression(node)
      && ts.isIdentifier(node.expression)
      && (node.expression.text === 'TransportError' || node.expression.text === 'MethodRefusedError')
    ) {
      const text = node.getText(sf);
      if (text.includes('not-dispatched') || node.expression.text === 'MethodRefusedError') {
        throwsNotDispatchedRefusal = true;
      }
    }
  });
  if (!readsDescriptorMethods || !checksMethodAccessBeforeInvoke || !throwsNotDispatchedRefusal) {
    addViolation(
      violations,
      rel,
      'connection-not-fail-closed',
      'gui/src/app/backend/connection.ts must gate invoke against descriptor.methods with fail-closed not-dispatched refusal',
    );
  }
}

export function checkAppShellAndMobilePages(ts, root, whitelist, violations) {
  const appShellRel = 'gui/src/app/AppShell.tsx';
  const appShellSf = parseTsFile(ts, root, appShellRel);
  if (!appShellSf) {
    addViolation(violations, appShellRel, 'missing-file', `missing ${appShellRel}`);
  } else {
    const text = appShellSf.getFullText();
    const requiredGuards = [
      { id: 'contacts', check: /agentsAvailable\s*\?\s*\[\]\s*:\s*\['contacts'/ },
      { id: 'connections', check: /capabilities\.sharedCredentials\s*\|\|\s*capabilities\.platformIntegrations\s*\?\s*\[\]\s*:\s*\['connections'/ },
      { id: 'org', check: /orgAvailable\s*\?\s*\[\]\s*:\s*\['org'/ },
      { id: 'first-run', check: /wizardEnabled\s*\?\s*<FirstRunPage\b/ },
    ];
    for (const rule of requiredGuards) {
      if (!rule.check.test(text)) {
        addViolation(
          violations,
          appShellRel,
          'missing-hidden-page-guard',
          `AppShell.tsx must keep PC-only page ${rule.id} hidden when its capability is absent`,
          { page: rule.id },
        );
      }
    }
  }

  const msgSessionsRel = 'gui/src/features/chat-channels/impl/MessageSessionsSection.tsx';
  const msgSessionsSf = parseTsFile(ts, root, msgSessionsRel);
  if (!msgSessionsSf) {
    addViolation(violations, msgSessionsRel, 'missing-file', `missing ${msgSessionsRel}`);
  } else {
    const allowedApiCalls = new Map([
      ['conversations', 'conversations.list'],
      ['history', 'conversations.history'],
    ]);
    visitAst(ts, msgSessionsSf, node => {
      if (
        ts.isCallExpression(node)
        && ts.isPropertyAccessExpression(node.expression)
        && ts.isIdentifier(node.expression.expression)
        && node.expression.expression.text === 'api'
      ) {
        const methodName = node.expression.name.text;
        const daemonMethod = allowedApiCalls.get(methodName);
        if (!daemonMethod || !whitelist.has(daemonMethod)) {
          addViolation(
            violations,
            msgSessionsRel,
            'mobile-chat-disallowed-method',
            `MessageSessionsSection.tsx calls api.${methodName}(), which is not allowed in mobile mode`,
            { method: methodName },
          );
        }
      }
    });
  }

  const readAdaptersRel = 'gui/src/features/settings/impl/read-adapters/index.ts';
  const readAdaptersSf = parseTsFile(ts, root, readAdaptersRel);
  if (!readAdaptersSf) {
    addViolation(violations, readAdaptersRel, 'missing-file', `missing ${readAdaptersRel}`);
  } else {
    let localMgmtChecked = false;
    visitAst(ts, readAdaptersSf, node => {
      if (ts.isPropertyAssignment(node) && propertyNameText(ts, node.name) === 'localManagement') {
        localMgmtChecked = true;
        visitAst(ts, node.initializer, inner => {
          if (ts.isCallExpression(inner) && ts.isPropertyAccessExpression(inner.expression)) {
            const chain = inner.expression.getText(readAdaptersSf);
            if (chain.startsWith('client.') && chain !== 'client.daemon.status') {
              addViolation(
                violations,
                readAdaptersRel,
                'local-management-disallowed-rpc',
                `localManagement adapter calls ${chain}, outside MOBILE_WHITELIST`,
                { call: chain },
              );
            }
          }
        });
      }
    });
    if (!localMgmtChecked || !whitelist.has('daemon.status')) {
      addViolation(
        violations,
        readAdaptersRel,
        'local-management-adapter-missing',
        'localManagement read adapter could not be verified against daemon.status',
      );
    }
  }
}

export function checkMobileReachableComponents(ts, root, violations) {
  for (const rel of MOBILE_REACHABLE_COMPONENT_FILES) {
    const sf = parseTsFile(ts, root, rel);
    if (!sf) {
      addViolation(violations, rel, 'missing-file', `missing mobile-reachable GUI file ${rel}`);
      continue;
    }
    visitAst(ts, sf, node => {
      if (
        ts.isPropertyAccessExpression(node)
        && ts.isIdentifier(node.expression)
        && node.expression.text === 'capabilities'
        && FORBIDDEN_MOBILE_COMPONENT_CAPS.has(node.name.text)
      ) {
        addViolation(
          violations,
          rel,
          'mobile-component-reads-pc-capability',
          `${rel} reads desktop-only capability capabilities.${node.name.text}`,
          { capability: node.name.text },
        );
      }
      if (
        ts.isVariableDeclaration(node)
        && ts.isObjectBindingPattern(node.name)
        && node.initializer
        && ts.isCallExpression(node.initializer)
        && ts.isIdentifier(node.initializer.expression)
        && node.initializer.expression.text === 'useGuiCapabilities'
      ) {
        for (const el of node.name.elements) {
          const prop = el.propertyName
            ? propertyNameText(ts, el.propertyName)
            : (ts.isIdentifier(el.name) ? el.name.text : null);
          if (prop && FORBIDDEN_MOBILE_COMPONENT_CAPS.has(prop)) {
            addViolation(
              violations,
              rel,
              'mobile-component-destructures-pc-capability',
              `${rel} destructures desktop-only capability ${prop} from useGuiCapabilities()`,
              { capability: prop },
            );
          }
        }
      }
      if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)) {
        const chain = node.expression.getText(sf);
        if (chain.startsWith('client.')) {
          addViolation(
            violations,
            rel,
            'mobile-component-direct-client-call',
            `${rel} calls ${chain}() directly instead of going through a gated mobile capability`,
            { call: chain },
          );
        }
      }
      const lit = stringLiteralText(ts, node);
      if (lit !== null && FORBIDDEN_MOBILE_COMPONENT_RPC_LITERALS.has(lit)) {
        addViolation(
          violations,
          rel,
          'mobile-component-pc-rpc-literal',
          `${rel} references desktop-only method/token ${lit}`,
          { literal: lit },
        );
      }
    });
  }
}

function walkSourceFiles(dir, out = []) {
  if (!existsSync(dir)) return out;
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === 'node_modules' || entry.name === 'dist') continue;
    const full = join(dir, entry.name);
    if (entry.isDirectory()) {
      walkSourceFiles(full, out);
    } else if (/\.(?:ts|tsx|js|mjs)$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

export function checkForbiddenTuiAttach(ts, root, violations) {
  const guiSrc = join(root, 'gui', 'src');
  for (const full of walkSourceFiles(guiSrc)) {
    const text = readFileSync(full, 'utf8');
    if (!text.includes('agent.tui.attach')) continue;
    const sf = ts.createSourceFile(full, text, ts.ScriptTarget.Latest, true);
    const rel = relative(root, full).replaceAll('\\', '/');
    visitAst(ts, sf, node => {
      if (stringLiteralText(ts, node) === 'agent.tui.attach') {
        addViolation(
          violations,
          rel,
          'forbidden-tui-attach-in-gui',
          'agent.tui.attach is a PC-only terminal attach flow and must not be introduced into shared gui/src',
        );
      }
    });
  }
}
