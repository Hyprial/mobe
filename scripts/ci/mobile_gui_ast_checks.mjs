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
 *   projection, main.tsx renderConnected handoff, and App.tsx provider merge all
 *   pass in the same run; otherwise account stays forbidden.
 * - #571 review: perform the connection and page availability proofs at their
 *   actual declarations. Ignore comments, and reject alternate factory returns
 *   and adapter references whose catalog checks cannot be verified.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative } from 'node:path';
import {
  connectionHasCatalogBoundary,
  constInitializer,
  explicitProperties,
  initializer,
  jsxAttribute,
  matchesExpression,
  matchesStatements,
  namedFunction,
  ownReturns,
  singleReturn,
} from './mobile_gui_structure.mjs';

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
  ['groupChatRead', new Set(['conversations.list', 'conversations.get', 'conversations.history'])],
  ['groupAdmin', new Set(['conversations.list', 'conversations.get', 'conversations.history'])],
  ['chatTargets', new Set(['targets'])],
]);
const FORBIDDEN_NETWORK_IDENTS = new Set([
  'fetch',
  'XMLHttpRequest',
  'WebSocket',
  'EventSource',
  'HttpTransport',
]);
const SHELL_REL = 'gui/src/app/shell/Shell.tsx';
const DEVICE_ROUTES_REL = 'gui/src/app/routes/device.tsx';
const GUI_ROUTES_REL = 'gui/src/state/routes.ts';
const CAPABILITIES_REL = 'gui/src/app/capabilities.tsx';
const APP_REL = 'gui/src/App.tsx';
const ROUTE_MODULE_DIR_REL = 'gui/src/app/routes';
const CHAT_READER_REL = 'gui/src/features/chat/impl/controller/shared-connected-chat.ts';
const DEVICE_APIS_REL = 'gui/src/features/settings/impl/api/device-apis.ts';
const MOBILE_PROJECTED_ACCOUNT_PORT = 'account';
const MOBILE_REACHABLE_COMPONENT_FILES = [
  'gui/src/app/AppShell.tsx',
  SHELL_REL,
  'gui/src/app/routes/conversations.tsx',
  DEVICE_ROUTES_REL,
  'gui/src/app/routes/org.tsx',
  'gui/src/features/account/impl/settings/use-user-settings-controller.ts',
  'gui/src/app/shell/Sidebar.tsx',
  'gui/src/features/settings/impl/device-page/use-device-page-controller.ts',
  'gui/src/features/settings/impl/device-page/DevicePageView.tsx',
  CHAT_READER_REL,
  'gui/src/features/chat/impl/controller/use-chat-controller.ts',
  'gui/src/features/account/impl/settings/UserSettingsView.tsx',
  'gui/src/features/account/impl/settings/LogoutConfirmView.tsx',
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
    return false;
  }
  let callsBridge = false;
  const mobileRoots = [];
  visitAst(ts, sf, node => {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 'getMobileShellBridge') {
      callsBridge = true;
    }
    if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node))
      && ts.isIdentifier(node.tagName) && node.tagName.text === 'MobileShellRoot') mobileRoots.push(node);
  });
  if (!callsBridge || mobileRoots.length !== 1) {
    addViolation(violations, rel, 'missing-mobile-shell-entry', 'main.tsx must detect the bridge and mount MobileShellRoot once');
    return false;
  }
  const renderConnected = jsxAttribute(ts, mobileRoots[0], 'renderConnected');
  const render = renderConnected && ts.isArrowFunction(renderConnected) ? renderConnected : undefined;
  const bindings = render?.parameters[0]?.name;
  const app = render ? unwrapParensAndFreeze(ts, render.body) : undefined;
  const passesProjection = bindings && ts.isObjectBindingPattern(bindings)
    && bindings.elements.some(el => !el.dotDotDotToken && !el.propertyName && !el.initializer
      && ts.isIdentifier(el.name) && el.name.text === 'capabilities')
    && app && ts.isJsxSelfClosingElement(app)
    && matchesExpression(ts, app.tagName, 'App')
    && matchesExpression(ts, jsxAttribute(ts, app, 'capabilities'), 'capabilities')
    && matchesExpression(ts, jsxAttribute(ts, app, 'backend'), "{ status: 'connected', connection }");
  if (!passesProjection) {
    addViolation(violations, rel, 'mobile-override-not-applied', 'MobileShellRoot.renderConnected must pass its capabilities and connection to App');
  }
  return passesProjection === true;
}

export function checkMobileShellTsx(ts, root, whitelist, violations) {
  const rel = 'gui/src/app/backend/mobile-shell.tsx';
  const sf = parseTsFile(ts, root, rel);
  if (!sf) {
    addViolation(violations, rel, 'missing-file', `missing ${rel}`);
    return;
  }
  const shell = namedFunction(ts, sf, 'MobileShellRoot');
  const binding = constInitializer(ts, shell?.body?.statements ?? [], 'connectedBinding');
  const callback = binding && ts.isCallExpression(binding) && matchesExpression(ts, binding.expression, 'useMemo')
    ? binding.arguments[0] : undefined;
  const bindingBody = callback && ts.isArrowFunction(callback) && ts.isBlock(callback.body) ? callback.body : undefined;
  const connection = constInitializer(ts, bindingBody?.statements ?? [], 'connection');
  const catalogForwarding = [];
  const renderConnected = [];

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
        const properties = explicitProperties(ts, descriptorArg);
        catalogForwarding.push(node === connection
          && matchesExpression(ts, initializer(ts, properties, 'methods'), 'descriptor.methods')
          && matchesExpression(ts, initializer(ts, properties, 'verifiedWrites'), 'descriptor.verifiedWrites'));
      }
      if (ts.isIdentifier(node.expression) && node.expression.text === 'renderConnected') {
        renderConnected.push(explicitProperties(ts, node.arguments[0]));
      }
      if (
        ts.isPropertyAccessExpression(node.expression)
        && node.expression.name.text === 'invoke'
        && node.arguments.length >= 1
      ) {
        const receiver = node.expression.expression;
        const methodArg = ts.isIdentifier(receiver) && receiver.text === 'bridge' ? 2 : 0;
        const methodLit = stringLiteralText(ts, node.arguments[methodArg]);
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
  });

  const projection = namedFunction(ts, sf, 'createMobileCapabilities');
  const returned = singleReturn(ts, projection?.body);
  const properties = explicitProperties(ts, returned ? unwrapParensAndFreeze(ts, returned) : null);
  const account = initializer(ts, properties, MOBILE_PROJECTED_ACCOUNT_PORT);
  const accountValid = matchesExpression(ts, account, 'Object.freeze({ getAccountState: async () => snapshot })')
    && matchesExpression(ts, constInitializer(ts, projection.body.statements, 'snapshot'), `Object.freeze({
      account: Object.freeze({ status: 'authenticated' as const, owner: descriptor.ownerScope, username: descriptor.ownerName?.trim() || '我' }),
      device: Object.freeze({ status: 'ready' as const }),
    })`);
  const wizardKey = 'firstRunWizardEnabled';
  const wizardOff = properties?.has(wizardKey)
    ? matchesExpression(ts, unwrapParensAndFreeze(ts, initializer(ts, properties, wizardKey)), 'false')
    : firstRunWizardRetired(ts, root);
  const hostLinkKey = 'hostLink';
  const hostLinkValid = !properties?.has(hostLinkKey)
    || matchesExpression(ts, initializer(ts, properties, hostLinkKey), 'hostLink');
  if (!hostLinkValid) {
    addViolation(violations, rel, 'mobile-projection-expanded', 'the mobile projection may carry hostLink only as the host-link parameter');
  }
  const extraKeys = [...(properties?.keys() ?? [])]
    .filter(key => key !== MOBILE_PROJECTED_ACCOUNT_PORT && key !== wizardKey && key !== hostLinkKey);
  if (!projection) addViolation(violations, rel, 'missing-create-mobile-capabilities', 'createMobileCapabilities not found');
  if (account && !accountValid) {
    addViolation(violations, rel, 'mobile-first-run-expanded', 'the mobile account port must only expose the snapshot reader getAccountState');
  }
  if (!accountValid) {
    addViolation(violations, rel, 'mobile-first-run-invalid', 'createMobileCapabilities must return one object with a read-only account port');
  }
  if (!wizardOff) {
    addViolation(violations, rel, 'mobile-wizard-not-disabled', 'the mobile projection must force the first-run wizard off if it exists');
  }
  if (extraKeys.length > 0) {
    addViolation(violations, rel, 'mobile-projection-expanded', `unexpected mobile capabilities: ${extraKeys.join(', ')}`);
  }
  const bindingStatements = bindingBody?.statements ?? [];
  const finalBinding = bindingStatements.at(-1);
  const bound = finalBinding && ts.isReturnStatement(finalBinding) ? explicitProperties(ts, finalBinding.expression) : null;
  const hasBoundState = bindingStatements.length === 5 && ownReturns(ts, bindingBody).length === 2
    && matchesStatements(ts, bindingStatements.slice(0, 2), `
      if (state?.status !== 'connected') return null;
      const { targetHost, descriptor } = state;
    `);
  const render = renderConnected.length === 1 ? renderConnected[0] : null;
  const passesAccount = hasBoundState
    && matchesExpression(ts, constInitializer(ts, bindingStatements, 'capabilities'), 'createMobileCapabilities(descriptor, hostLink)')
    && matchesExpression(ts, initializer(ts, bound, 'capabilities'), 'capabilities')
    && matchesExpression(ts, initializer(ts, render, 'capabilities'), 'connectedBinding.capabilities');
  if (!passesAccount) {
    addViolation(violations, rel, 'mobile-override-not-applied', 'MobileShellRoot must pass the read-only account projection to renderConnected');
  }
  const overrideApplied = checkMobileOverrideApplied(ts, root, violations);
  const accountProjected = accountValid && wizardOff && extraKeys.length === 0 && passesAccount && overrideApplied;
  const forwardsCatalog = hasBoundState && catalogForwarding.length === 1 && catalogForwarding[0]
    && matchesExpression(ts, initializer(ts, bound, 'connection'), 'connection')
    && matchesExpression(ts, initializer(ts, render, 'connection'), 'connectedBinding.connection');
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

function checkMobileOverrideApplied(ts, root, violations) {
  const app = namedFunction(ts, parseTsFile(ts, root, APP_REL), 'App');
  const statements = app?.body?.statements ?? [];
  const merge = constInitializer(ts, statements, 'effectiveCapabilities');
  const returned = singleReturn(ts, app?.body);
  const providers = [];
  if (returned) visitAst(ts, returned, node => {
    if (ts.isJsxOpeningElement(node) && matchesExpression(ts, node.tagName, 'GuiCapabilitiesProvider')) providers.push(node);
  });
  const applied = matchesExpression(ts, merge, `useMemo<GuiCapabilities | undefined>(() =>
    connectedCapabilities === undefined ? capabilities : Object.freeze({ ...connectedCapabilities, ...(capabilities ?? {}) }),
    [capabilities, connectedCapabilities])`)
    && providers.length === 1
    && matchesExpression(ts, jsxAttribute(ts, providers[0], 'value'), 'effectiveCapabilities')
    && providers[0].parent.children.some(child => ts.isJsxSelfClosingElement(child) && matchesExpression(ts, child.tagName, 'AppShell'));
  if (!applied) {
    addViolation(violations, APP_REL, 'mobile-override-not-applied',
      'App must apply the mobile override after the connected capabilities and give the merged value to the provider wrapping AppShell');
  }
  return applied;
}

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
  const failClosed = connectionHasCatalogBoundary(ts, sf);
  if (!failClosed) {
    addViolation(violations, rel, 'connection-not-fail-closed',
      'connection.ts must return the generated client whose invoke checks catalog and verified writes before transport dispatch');
  }
  return failClosed;
}

function gatedByAccess(ts, node, method) {
  for (let child = node; child.parent; child = child.parent) {
    const parent = child.parent;
    if (ts.isConditionalExpression(parent) && parent.whenTrue === child
      && matchesExpression(ts, parent.condition, `accessRefusal(capabilities.methodAccess, ${JSON.stringify(method)}) === null`)) return true;
  }
  return false;
}

function memberName(ts, access) {
  if (ts.isPropertyAccessExpression(access)) return access.name.text;
  if (ts.isElementAccessExpression(access)) return stringLiteralText(ts, access.argumentExpression);
  return null;
}

function memberOf(ts, access, receiver) {
  return (ts.isPropertyAccessExpression(access) || ts.isElementAccessExpression(access)) && access.expression === receiver;
}

function isReaderBinding(ts, node) {
  const binding = node.parent;
  const declaration = binding.parent?.parent;
  return ts.isBindingElement(binding) && binding.name === node && !binding.propertyName && !binding.initializer
    && declaration && ts.isVariableDeclaration(declaration) && declaration.initializer
    && matchesExpression(ts, declaration.initializer, 'capabilities');
}

function transparentParent(ts, expression) {
  let node = expression;
  while (node.parent && (ts.isParenthesizedExpression(node.parent) || ts.isNonNullExpression(node.parent)
    || ts.isAsExpression(node.parent) || ts.isSatisfiesExpression(node.parent)) && node.parent.expression === node) node = node.parent;
  return node;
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
    if (ts.isIdentifier(node) && node.text === 'messageRead') {
      if (isReaderBinding(ts, node)) return;
      if (ts.isPropertyAccessExpression(node.parent) && node.parent.name === node) return;
    } else if ((!ts.isPropertyAccessExpression(node) && !ts.isElementAccessExpression(node))
      || memberName(ts, node) !== 'messageRead') return;

    const reader = transparentParent(ts, node);
    const expression = reader.parent;
    if (ts.isPrefixUnaryExpression(expression) && expression.operator === ts.SyntaxKind.ExclamationToken
      && expression.parent && ts.isIfStatement(expression.parent) && expression.parent.expression === expression) return;
    const member = memberOf(ts, expression, reader) ? memberName(ts, expression) : null;
    const daemonMethod = readerMethods.get(member);
    if (daemonMethod) {
      reads += 1;
      if (whitelist.has(daemonMethod) || gatedByAccess(ts, expression, daemonMethod)) return;
    }
    addViolation(violations, rel, 'mobile-chat-disallowed-method',
      `messageRead.${member ?? '<opaque>'} needs an explicit port and a catalog guard for every method outside MOBILE_WHITELIST`,
      { method: member });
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

function clientChains(ts, node) {
  const chains = [];
  visitAst(ts, node, inner => {
    if (!ts.isIdentifier(inner) || inner.text !== 'client') return;
    if (ts.isPropertyAccessExpression(inner.parent) && inner.parent.name === inner) return;
    const names = ['client'];
    let receiver = transparentParent(ts, inner);
    while (memberOf(ts, receiver.parent, receiver)) {
      const name = memberName(ts, receiver.parent);
      if (!name) break;
      names.push(name);
      receiver = transparentParent(ts, receiver.parent);
    }
    chains.push(names.length > 1 && ts.isCallExpression(receiver.parent) && receiver.parent.expression === receiver
      ? names.join('.') : '<opaque client reference>');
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
  const factory = namedFunction(ts, sf, 'createDeviceApis');
  const statements = factory?.body?.statements ?? [];
  const admitsFailClosed = matchesExpression(ts, constInitializer(ts, statements, 'admits'),
    '(method: string) => accessRefusal(methodAccess, method) === null');
  const restart = constInitializer(ts, statements, 'restart');
  const returnedExpr = singleReturn(ts, factory?.body);
  const returned = returnedExpr && unwrapParensAndFreeze(ts, returnedExpr);
  let statusGated = false;
  if (statements.length !== 3 || !restart || !returned || !ts.isObjectLiteralExpression(returned)) {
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
      const source = ts.isShorthandPropertyAssignment(inner) && inner.name.text === 'restart' ? restart
        : ts.isPropertyAssignment(inner) ? inner.initializer : null;
      const chains = source ? clientChains(ts, source) : [];
      if (chains.length === 0) disallowed(inner.getText(sf), 'each admitted device port must resolve to its explicit client method');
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

export function checkMobileAdapters(ts, root, whitelist, violations) {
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
