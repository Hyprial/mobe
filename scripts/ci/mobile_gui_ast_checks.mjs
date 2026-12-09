/**
 * TypeScript AST helpers for Layer 3 mobile GUI boundary checks.
 *
 * Decision record (2026-12-09, mobile regression guard CI):
 * - Separated from check_mobile_gui_boundary.mjs to keep every CI script well
 *   within the 1000-line structural limit while sharing TypeScript Compiler API
 *   helpers across mobile shell, connection, capability, and page checks.
 *
 * Decision record (#569 mobile guard, 2026-12-09; the gate first ran on the
 * reworked GUI in the intg/gui-rework → dev PR):
 * - Files the rework moved are checked where the same responsibility now lives,
 *   never dropped: StartPage → app/routes/conversations.tsx (the landing route),
 *   DevicePage → app/routes/device.tsx, SettingsPage →
 *   features/account/impl/settings/use-user-settings-controller.ts, Rail →
 *   app/shell/Sidebar.tsx, LocalManagementSection →
 *   features/settings/impl/device-page/use-device-page-controller.ts,
 *   AccountLoginSection → features/account/impl/settings/UserSettingsView.tsx,
 *   MessageSessionsSection → features/chat/impl/controller/shared-connected-chat.ts,
 *   settings read-adapters → features/settings/impl/api/device-apis.ts. AppShell.tsx
 *   is now a re-export, so the shell itself (app/shell/Shell.tsx) is added.
 * - Hidden PC-only pages: the shell hides any page whose route module reports it
 *   unavailable (Shell.tsx `if (!shown) hidden.add(page)` and the committed-route
 *   fallback); contacts (org.tsx `available.contacts` plus the users port gated on
 *   identity.users.list in contact-users.ts), connections (now the device page's
 *   platforms section, `ctx.canCall('adapter.list')` and the section guard in
 *   device.tsx) and org (`useOrgAvailable`, unwired unless capabilities.orgSource)
 *   are checked in the module that owns each rule. The first-run wizard
 *   was deleted in GUI rework F-d1, so its rule now requires it to stay absent
 *   (no GuiCapabilities.firstRun/firstRunWizardEnabled, no first-run route); if
 *   it returns, the mobile projection must force it off again.
 * - The chat reader may call messageRead.query (message.query, not on
 *   MOBILE_WHITELIST) only inside `accessRefusal(..., 'message.query') === null ?`;
 *   the device page's ports (successor of the localManagement read adapter) must
 *   each sit behind `admits('<m>') ? {...} : {}` with admits = accessRefusal(...)
 *   === null and call only client.<m>, so the mobile catalog draws daemon.status
 *   alone.
 * - The mobile projection's read-only account port is `account` (formerly
 *   `firstRun`): it must carry getAccountState only, the projection may carry
 *   nothing else, and App.tsx must apply it after the connected capabilities.
 *   Mobile-reachable files used to read the projection as capabilities.firstRun
 *   while capabilities.account (the PC port) was forbidden; the shell now reads
 *   the projection as capabilities.account. That read is accepted only when the
 *   projection check (account = getAccountState only) and the App.tsx merge-order
 *   check both pass in the same run; otherwise account stays forbidden.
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
const SHELL_REL = 'gui/src/app/shell/Shell.tsx';
const ORG_ROUTES_REL = 'gui/src/app/routes/org.tsx';
const DEVICE_ROUTES_REL = 'gui/src/app/routes/device.tsx';
const GUI_ROUTES_REL = 'gui/src/state/routes.ts';
const CAPABILITIES_REL = 'gui/src/app/capabilities.tsx';
const APP_REL = 'gui/src/App.tsx';
const ROUTE_MODULE_DIR_REL = 'gui/src/app/routes';
const CHAT_READER_REL = 'gui/src/features/chat/impl/controller/shared-connected-chat.ts';
const DEVICE_APIS_REL = 'gui/src/features/settings/impl/api/device-apis.ts';
const CONTACT_USERS_REL = 'gui/src/features/account/impl/contacts/contact-users.ts';
const MOBILE_PROJECTED_ACCOUNT_PORT = 'account';
const MOBILE_REACHABLE_COMPONENT_FILES = [
  'gui/src/app/AppShell.tsx',
  SHELL_REL,
  'gui/src/app/routes/conversations.tsx',
  DEVICE_ROUTES_REL,
  'gui/src/features/account/impl/settings/use-user-settings-controller.ts',
  'gui/src/app/shell/Sidebar.tsx',
  'gui/src/features/settings/impl/device-page/use-device-page-controller.ts',
  CHAT_READER_REL,
  'gui/src/features/account/impl/settings/UserSettingsView.tsx',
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
  let wizardSet = false;
  let wizardForcedFalse = false;
  let accountPortsValid = 0;
  let accountPortsInvalid = 0;
  const catalogForwarding = [];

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
        const descriptorArg = node.arguments[1] ? unwrapParensAndFreeze(ts, node.arguments[1]) : null;
        const properties = new Map();
        let explicit = descriptorArg !== null && ts.isObjectLiteralExpression(descriptorArg);
        for (const prop of explicit ? descriptorArg.properties : []) {
          const key = ts.isPropertyAssignment(prop) ? propertyNameText(ts, prop.name) : null;
          if (key === null || properties.has(key)) {
            explicit = false;
          } else {
            properties.set(key, prop.initializer.getText(sf));
          }
        }
        catalogForwarding.push(explicit && properties.get('methods') === 'descriptor.methods'
          && properties.get('verifiedWrites') === 'descriptor.verifiedWrites');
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
          const key = (ts.isPropertyAssignment(prop) || ts.isShorthandPropertyAssignment(prop) || ts.isMethodDeclaration(prop))
            ? propertyNameText(ts, prop.name)
            : '<spread>';
          if (key === 'firstRunWizardEnabled') {
            wizardSet = true;
            const init = ts.isPropertyAssignment(prop) ? unwrapParensAndFreeze(ts, prop.initializer) : null;
            if (init?.kind === ts.SyntaxKind.FalseKeyword) wizardForcedFalse = true;
            continue;
          }
          if (key === MOBILE_PROJECTED_ACCOUNT_PORT && ts.isPropertyAssignment(prop)) {
            const portObj = unwrapParensAndFreeze(ts, prop.initializer);
            const keys = portObj && ts.isObjectLiteralExpression(portObj)
              ? portObj.properties.map(p =>
                (ts.isPropertyAssignment(p) || ts.isMethodDeclaration(p) || ts.isShorthandPropertyAssignment(p))
                  ? propertyNameText(ts, p.name)
                  : '<spread>')
              : ['<opaque>'];
            if (keys.length === 1 && keys[0] === 'getAccountState') {
              accountPortsValid += 1;
            } else {
              accountPortsInvalid += 1;
              addViolation(
                violations,
                rel,
                'mobile-first-run-expanded',
                `createMobileCapabilities.${key} must only expose getAccountState, found [${keys.join(', ')}]`,
                { keys },
              );
            }
            continue;
          }
          addViolation(
            violations,
            rel,
            'mobile-projection-expanded',
            `createMobileCapabilities must project only the read-only account port; found ${key ?? '<computed>'}`,
            { key },
          );
        }
      });
    }
  });

  if (!foundCreateMobileCapabilities) {
    addViolation(violations, rel, 'missing-create-mobile-capabilities', 'createMobileCapabilities not found');
  } else {
    const wizardOff = wizardForcedFalse || (!wizardSet && firstRunWizardRetired(ts, root));
    if (!wizardOff) {
      addViolation(
        violations,
        rel,
        'mobile-wizard-not-disabled',
        'createMobileCapabilities must set firstRunWizardEnabled: false while the product has a first-run wizard (GuiCapabilities.firstRun/firstRunWizardEnabled or a first-run route)',
      );
    }
    if (accountPortsValid === 0 || accountPortsInvalid > 0) {
      addViolation(
        violations,
        rel,
        'mobile-first-run-invalid',
        'createMobileCapabilities must override the account port (formerly firstRun) with getAccountState only',
      );
    }
  }
  const overrideApplied = checkMobileOverrideApplied(root, violations);
  const accountProjected = foundCreateMobileCapabilities && accountPortsValid > 0 && accountPortsInvalid === 0 && overrideApplied;
  const forwardsCatalog = catalogForwarding.length === 1 && catalogForwarding[0];
  if (!forwardsCatalog) {
    addViolation(
      violations,
      rel,
      'mobile-backend-connection-missing',
      'mobile-shell.tsx must construct createBackendConnection forwarding descriptor.methods and descriptor.verifiedWrites',
    );
  }
  return { forwardsCatalog, accountProjected };
}

function checkMobileOverrideApplied(root, violations) {
  const full = join(root, APP_REL);
  const text = existsSync(full) ? readFileSync(full, 'utf8') : '';
  const applied = /\{\s*\.\.\.connectedCapabilities\s*,\s*\.\.\.\(\s*capabilities\s*\?\?\s*\{\}\s*\)\s*\}/.test(text);
  if (!applied) {
    addViolation(
      violations,
      APP_REL,
      'mobile-override-not-applied',
      'App.tsx must spread the composition capabilities (the mobile projection) after createConnectedGuiCapabilities so the read-only account port wins',
    );
  }
  return applied;
}

/** True only when no first-run wizard can exist: no capability names it and no route or route module offers it. */
export function firstRunWizardRetired(ts, root) {
  const caps = parseTsFile(ts, root, CAPABILITIES_REL);
  const routes = parseTsFile(ts, root, GUI_ROUTES_REL);
  if (!caps || !routes) return false;
  let retired = true;
  let foundCapabilities = false;
  let foundRoutes = false;
  visitAst(ts, caps, node => {
    if (ts.isInterfaceDeclaration(node) && node.name.text === 'GuiCapabilities') {
      foundCapabilities = true;
      for (const member of node.members) {
        const name = propertyNameText(ts, member.name);
        if (name === 'firstRun' || name === 'firstRunWizardEnabled') retired = false;
      }
    }
  });
  visitAst(ts, routes, node => {
    if (ts.isTypeAliasDeclaration(node) && node.name.text === 'GuiRoute') {
      foundRoutes = true;
      visitAst(ts, node.type, inner => {
        if (stringLiteralText(ts, inner) === 'first-run') retired = false;
      });
    }
  });
  const moduleDir = join(root, ROUTE_MODULE_DIR_REL);
  const moduleFiles = existsSync(moduleDir) ? readdirSync(moduleDir).filter(name => /\.tsx?$/.test(name)) : [];
  for (const name of moduleFiles) {
    const sf = parseTsFile(ts, root, `${ROUTE_MODULE_DIR_REL}/${name}`);
    if (!sf) continue;
    visitAst(ts, sf, node => {
      if ((ts.isPropertyAssignment(node) || ts.isMethodDeclaration(node)) && propertyNameText(ts, node.name) === 'first-run') {
        retired = false;
      }
    });
  }
  return retired && foundCapabilities && foundRoutes && moduleFiles.length > 0;
}

export function checkConnectionTs(ts, root, violations) {
  const rel = 'gui/src/app/backend/connection.ts';
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return false;
  }
  const factory = sf.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'createBackendConnection');
  const statements = factory?.body?.statements ?? [];
  const local = name => statements.filter(ts.isVariableStatement)
    .flatMap(stmt => [...stmt.declarationList.declarations])
    .find(decl => ts.isIdentifier(decl.name) && decl.name.text === name)?.initializer;
  const compact = node => node?.getText(sf).replace(/\s/g, '') ?? '';
  const invokingClient = local('client');
  const clientArgs = invokingClient && ts.isCallExpression(invokingClient) && compact(invokingClient.expression) === 'createGeneratedClient'
    ? invokingClient.arguments[0] : null;
  const invoke = clientArgs && ts.isObjectLiteralExpression(clientArgs)
    ? clientArgs.properties.find(prop => ts.isMethodDeclaration(prop) && propertyNameText(ts, prop.name) === 'invoke')
    : null;
  const invokeStatements = invoke?.body?.statements ?? [];
  const accessIndex = invokeStatements.findIndex(stmt => compact(stmt) === 'constavailability=methodAccess(method,params);');
  const check = invokeStatements[accessIndex + 1];
  const refusal = check && ts.isIfStatement(check) && compact(check.expression) === '!availability.available'
    && ts.isBlock(check.thenStatement) ? check.thenStatement.statements[0] : null;
  const appendDiagnostic = refusal && ts.isThrowStatement(refusal) && ts.isNewExpression(refusal.expression)
    && compact(refusal.expression.expression) === 'TransportError' ? refusal.expression.arguments?.[3] : null;
  const beforeDispatch = accessIndex >= 0 && accessIndex + 3 === invokeStatements.length
    && /^returntransport\.invoke<TResult>\(method,params,/.test(compact(invokeStatements[accessIndex + 2]));
  const readsDescriptorMethods = statements.some(stmt => ts.isIfStatement(stmt)
    && compact(stmt.expression) === 'descriptor.methods!==undefined'
    && /\bmethods=Object\.freeze\(descriptor\.methods\.map\(/.test(stmt.thenStatement.getText(sf).replace(/\s/g, '')));
  const methodStatus = compact(local('methodStatus'));
  const methodAccess = compact(local('methodAccess'));
  const failClosed = readsDescriptorMethods
    && methodStatus.includes('constdeclared=methods.find((entry)=>entry.name===method);if(declared===undefined){returnObject.freeze({available:false,')
    && methodStatus.includes('if(!declared.callable){returnObject.freeze({available:false,')
    && methodAccess.includes('constcatalogStatus=methodStatus(method);if(!catalogStatus.available||verifiedWrites===null)returncatalogStatus;')
    && beforeDispatch && appendDiagnostic && ts.isObjectLiteralExpression(appendDiagnostic)
    && appendDiagnostic.properties.some(prop => ts.isPropertyAssignment(prop)
      && propertyNameText(ts, prop.name) === 'dispatch' && stringLiteralText(ts, prop.initializer) === 'not-dispatched');
  if (!failClosed) {
    addViolation(
      violations,
      rel,
      'connection-not-fail-closed',
      'gui/src/app/backend/connection.ts must gate invoke against descriptor.methods with fail-closed not-dispatched refusal',
    );
  }
  return failClosed;
}

const HIDDEN_PAGE_RULES = [
  {
    id: 'shell',
    rel: SHELL_REL,
    patterns: [
      /if\s*\(\s*!shown\s*\)\s*hidden\.add\(\s*page\b/,
      /can\(\s*committedRoute\.page\s*\)\s*\?\s*committedRoute\s*:\s*pageRoute\(\s*fallbackPage\s*\)/,
      /methodAccess\s*!==\s*undefined\s*&&\s*accessRefusal\(\s*methodAccess\s*,\s*method\s*\)\s*===\s*null/,
    ],
  },
  {
    id: 'contacts',
    rel: ORG_ROUTES_REL,
    patterns: [
      /\bcontacts:\s*\(\s*\{\s*capabilities\s*,\s*ports\s*\}\s*\)\s*=>\s*capabilities\.agents\?\.list\s*!==\s*undefined\s*\|\|\s*ports\?\.users\s*!==\s*undefined\s*,/,
      /\busers:\s*createContactUsersPort\(\s*input\.client\s*,\s*input\.methodAccess\s*\)/,
    ],
  },
  {
    id: 'contacts',
    rel: CONTACT_USERS_REL,
    patterns: [/accessRefusal\(\s*methodAccess\s*,\s*'identity\.users\.list'\s*\)\s*!==\s*null\s*\)\s*\{\s*return\s+undefined\s*;/],
  },
  {
    id: 'connections',
    rel: DEVICE_ROUTES_REL,
    patterns: [
      /\bplatforms:\s*ctx\.canCall\(\s*'adapter\.list'\s*\)/,
      /section\s*!==\s*'overview'\s*&&\s*sectionsOf\(\s*ctx\s*,\s*ports\s*\)\[\s*section\s*\]\s*\?\s*section\s*:\s*null/,
    ],
  },
  {
    id: 'org',
    rel: ORG_ROUTES_REL,
    patterns: [
      /\borg:\s*useOrgAvailable\s*,/,
      /'org-manage':\s*useOrgAvailable\s*,/,
      /useOrgDomain\(\)\.snapshot\.status\s*!==\s*'unwired'/,
    ],
  },
  {
    id: 'org',
    rel: SHELL_REL,
    patterns: [/capabilities\.orgSource\s*\?\?\s*UNWIRED_SOURCE/],
  },
];

function checkHiddenPages(ts, root, violations) {
  for (const rule of HIDDEN_PAGE_RULES) {
    const full = join(root, rule.rel);
    if (!existsSync(full)) {
      addViolation(violations, rule.rel, 'missing-file', `missing ${rule.rel}`);
      continue;
    }
    const text = readFileSync(full, 'utf8');
    if (!rule.patterns.every(pattern => pattern.test(text))) {
      addViolation(
        violations,
        rule.rel,
        'missing-hidden-page-guard',
        `${rule.rel} must keep PC-only page ${rule.id} hidden when its capability or method is absent`,
        { page: rule.id },
      );
    }
  }
  if (!firstRunWizardRetired(ts, root) && !firstRunPageGuarded(ts, root)) {
    addViolation(
      violations,
      ROUTE_MODULE_DIR_REL,
      'missing-hidden-page-guard',
      'a first-run page exists again, so a route module must declare available[\'first-run\'] to hide it',
      { page: 'first-run' },
    );
  }
}

function firstRunPageGuarded(ts, root) {
  const moduleDir = join(root, ROUTE_MODULE_DIR_REL);
  if (!existsSync(moduleDir)) return false;
  let guarded = false;
  for (const name of readdirSync(moduleDir).filter(entry => /\.tsx?$/.test(entry))) {
    const sf = parseTsFile(ts, root, `${ROUTE_MODULE_DIR_REL}/${name}`);
    if (!sf) continue;
    visitAst(ts, sf, node => {
      if (!ts.isPropertyAssignment(node) || propertyNameText(ts, node.name) !== 'available') return;
      const obj = unwrapParensAndFreeze(ts, node.initializer);
      if (!obj || !ts.isObjectLiteralExpression(obj)) return;
      if (obj.properties.some(prop => ts.isPropertyAssignment(prop)
        && propertyNameText(ts, prop.name) === 'first-run'
        && /^\(\s*\{\s*capabilities\s*\}\s*\)\s*=>\s*capabilities\.firstRunWizardEnabled\s*===\s*true$/.test(prop.initializer.getText(sf)))) {
        guarded = true;
      }
    });
  }
  return guarded;
}

function gatedByAccess(ts, node, method) {
  let child = node;
  let current = node.parent;
  while (current) {
    if (ts.isConditionalExpression(current) && current.whenTrue === child) {
      const cond = unwrapParensAndFreeze(ts, current.condition);
      if (
        cond
        && ts.isBinaryExpression(cond)
        && cond.operatorToken.kind === ts.SyntaxKind.EqualsEqualsEqualsToken
        && cond.right.kind === ts.SyntaxKind.NullKeyword
        && ts.isCallExpression(cond.left)
        && ts.isIdentifier(cond.left.expression)
        && cond.left.expression.text === 'accessRefusal'
        && stringLiteralText(ts, cond.left.arguments[1]) === method
      ) {
        return true;
      }
    }
    child = current;
    current = current.parent;
  }
  return false;
}

function checkChatReader(ts, root, whitelist, violations) {
  const rel = CHAT_READER_REL;
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  const readerMethods = new Map([
    ['conversations', 'conversations.list'],
    ['history', 'conversations.history'],
    ['query', 'message.query'],
  ]);
  let reads = 0;
  visitAst(ts, sf, node => {
    if (
      !ts.isCallExpression(node)
      || !ts.isPropertyAccessExpression(node.expression)
      || !ts.isIdentifier(node.expression.expression)
      || node.expression.expression.text !== 'messageRead'
    ) {
      return;
    }
    reads += 1;
    const methodName = node.expression.name.text;
    const daemonMethod = readerMethods.get(methodName);
    if (daemonMethod && (whitelist.has(daemonMethod) || gatedByAccess(ts, node, daemonMethod))) return;
    addViolation(
      violations,
      rel,
      'mobile-chat-disallowed-method',
      `${rel} calls messageRead.${methodName}() without an accessRefusal(..., '${daemonMethod ?? '<unknown>'}') === null gate; it is outside MOBILE_WHITELIST`,
      { method: methodName },
    );
  });
  if (reads === 0) {
    addViolation(violations, rel, 'mobile-chat-reader-unverified', `${rel} no longer reads through messageRead; retarget this check`);
  }
}

function admitsMethod(ts, condition) {
  const cond = unwrapParensAndFreeze(ts, condition);
  if (!cond || !ts.isCallExpression(cond) || !ts.isIdentifier(cond.expression) || cond.expression.text !== 'admits') return null;
  return stringLiteralText(ts, cond.arguments[0]);
}

function clientChains(ts, sf, node) {
  const chains = [];
  visitAst(ts, node, inner => {
    if (ts.isCallExpression(inner) && ts.isPropertyAccessExpression(inner.expression)) {
      const chain = inner.expression.getText(sf);
      if (chain.startsWith('client.')) chains.push(chain);
    }
  });
  return chains;
}

function checkDeviceApis(ts, root, whitelist, violations) {
  const rel = DEVICE_APIS_REL;
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  const disallowed = (call, detail) => addViolation(
    violations,
    rel,
    'local-management-disallowed-rpc',
    detail,
    { call },
  );
  let factory = null;
  visitAst(ts, sf, node => {
    if (ts.isFunctionDeclaration(node) && node.name?.text === 'createDeviceApis') factory = node;
  });
  let admitsFailClosed = false;
  let statusGated = false;
  const localFns = new Map();
  let returned = null;
  for (const stmt of factory?.body?.statements ?? []) {
    if (ts.isVariableStatement(stmt)) {
      for (const decl of stmt.declarationList.declarations) {
        if (!ts.isIdentifier(decl.name) || !decl.initializer) continue;
        if (decl.name.text === 'admits') {
          admitsFailClosed = /^\(\s*method\s*:\s*string\s*\)\s*=>\s*accessRefusal\(\s*methodAccess\s*,\s*method\s*\)\s*===\s*null$/
            .test(decl.initializer.getText(sf));
        } else {
          localFns.set(decl.name.text, clientChains(ts, sf, decl.initializer));
        }
      }
    }
    if (ts.isReturnStatement(stmt) && stmt.expression) returned = unwrapParensAndFreeze(ts, stmt.expression);
  }
  if (!returned || !ts.isObjectLiteralExpression(returned)) {
    addViolation(violations, rel, 'local-management-adapter-missing', 'createDeviceApis must return an object literal of admits()-gated ports');
    return;
  }
  for (const prop of returned.properties) {
    const spread = ts.isSpreadAssignment(prop) ? unwrapParensAndFreeze(ts, prop.expression) : null;
    const method = spread && ts.isConditionalExpression(spread) ? admitsMethod(ts, spread.condition) : null;
    const port = method ? unwrapParensAndFreeze(ts, spread.whenTrue) : null;
    const empty = method ? unwrapParensAndFreeze(ts, spread.whenFalse) : null;
    if (
      !method || !port || !ts.isObjectLiteralExpression(port)
      || !empty || !ts.isObjectLiteralExpression(empty) || empty.properties.length > 0
    ) {
      disallowed(prop.getText(sf).slice(0, 60), `createDeviceApis port ${prop.getText(sf).slice(0, 60)} is not gated by admits('<method>') ? {...} : {}`);
      continue;
    }
    const expected = `client.${method}`;
    for (const inner of port.properties) {
      const chains = ts.isShorthandPropertyAssignment(inner)
        ? (localFns.get(inner.name.text) ?? ['<opaque>'])
        : clientChains(ts, sf, inner);
      for (const chain of chains) {
        if (chain !== expected) {
          disallowed(chain, `createDeviceApis calls ${chain} behind admits('${method}'); each port may call only ${expected}`);
        }
      }
      if (method === 'daemon.status' && chains.length > 0 && chains.every(chain => chain === expected)) statusGated = true;
    }
  }
  if (!factory || !admitsFailClosed || !statusGated || !whitelist.has('daemon.status')) {
    addViolation(
      violations,
      rel,
      'local-management-adapter-missing',
      'createDeviceApis must gate every port with admits = accessRefusal(methodAccess, method) === null and read status only through client.daemon.status',
    );
  }
}

export function checkAppShellAndMobilePages(ts, root, whitelist, violations) {
  checkHiddenPages(ts, root, violations);
  checkChatReader(ts, root, whitelist, violations);
  checkDeviceApis(ts, root, whitelist, violations);
}

export function checkMobileReachableComponents(ts, root, violations, { accountProjected = false } = {}) {
  const forbiddenCaps = new Set(FORBIDDEN_MOBILE_COMPONENT_CAPS);
  if (accountProjected) forbiddenCaps.delete(MOBILE_PROJECTED_ACCOUNT_PORT);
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
        && forbiddenCaps.has(node.name.text)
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
          if (prop && forbiddenCaps.has(prop)) {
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
