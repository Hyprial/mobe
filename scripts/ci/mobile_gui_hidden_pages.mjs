/**
 * Check desktop destinations at their registered availability predicates and at the Shell
 * that consumes them. Feed, notifications and avatar retain their shared UI for authenticated
 * connections. Check method access at the controller, badge and adapter boundaries. Chat retains its admitted read and send ports; settings uses the
 * local account projection, and the device overview can open with daemon.status alone.
 */
import { existsSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { addViolation, firstRunWizardRetired, parseTsFile, unwrapParensAndFreeze } from './mobile_gui_ast_checks.mjs';
import { constInitializer, explicitProperties, initializer, matchesExpression, matchesStatements, namedFunction, singleReturn } from './mobile_gui_structure.mjs';

const SHELL = 'gui/src/app/shell/Shell.tsx';
const CAPS = 'gui/src/app/capabilities.tsx';
const DIR = 'gui/src/app/routes';
const USERS = 'gui/src/features/account/impl/contacts/contact-users.ts';
const PROVIDERS = 'gui/src/features/model/impl/provider-accounts-api.ts';

function statementsOf(ts, sf, name) {
  return namedFunction(ts, sf, name)?.body?.statements ?? [];
}

function routeModule(ts, sf, name) {
  const call = constInitializer(ts, sf?.statements ?? [], `${name}Module`);
  return call && ts.isCallExpression(call) && matchesExpression(ts, call.expression, 'defineRouteModule')
    ? explicitProperties(ts, call.arguments[0]) : null;
}

function propertyObject(ts, object, name) {
  const node = initializer(ts, object, name);
  return explicitProperties(ts, node && unwrapParensAndFreeze(ts, node));
}

const FEED_LIST = 'feed.blocks.list';
const ROUTE_GUARDS = [
  ['org', 'contacts', ['agent.list', 'identity.users.list'],
    '({ capabilities, ports }) => capabilities.agents?.list !== undefined || ports?.users !== undefined'],
  ['org', 'org', ['org.list'], 'useOrgAvailable'],
  ['org', 'org-manage', ['org.list'], 'useOrgAvailable'],
  ['agents', 'agent-create', ['agent.create'], "ctx => ctx.ports !== undefined && ctx.canCall('agent.create')"],
  ['agents', 'agent-edit', ['agent.cell.get'], "ctx => ctx.ports !== undefined && ctx.canCall('agent.cell.get')"],
  ['agents', 'avatar', ['avatar.list', 'avatar.set'], "ctx => ctx.authenticated && ctx.ports !== undefined"],
  ['feed', 'feed', [FEED_LIST], 'ctx => ctx.authenticated && !!ctx.ports?.feed'],
  ['feed', 'notifications', ['notifications.list'], 'ctx => ctx.authenticated && !!ctx.ports?.notifications'],
  ['conversations', 'chat-new', ['targets'],
    '({ capabilities }) => Boolean(capabilities.chatTargets && capabilities.messageRead && capabilities.chatSend && capabilities.chatSession?.actor)'],
  ['conversations', 'group-new', ['conversations.create'],
    "({ capabilities, canCall }) => Boolean(capabilities.groupAdmin) && canCall('conversations.create')"],
];

export function checkHiddenPages(ts, root, whitelist, violations) {
  const files = new Map();
  const read = rel => {
    if (!files.has(rel)) {
      const sf = parseTsFile(ts, root, rel);
      if (!sf) addViolation(violations, rel, 'missing-file', `missing ${rel}`);
      files.set(rel, sf);
    }
    return files.get(rel);
  };
  const requireHidden = (rel, page, valid) => {
    if (!valid) addViolation(violations, rel, 'missing-hidden-page-guard',
      `${rel} must preserve the reviewed availability and method guards for ${page}`, { page });
  };
  const outsideMobile = methods => methods.every(method => !whitelist.has(method));
  for (const [name, page, methods, predicate] of ROUTE_GUARDS) {
    const rel = `${DIR}/${name}.tsx`;
    const available = propertyObject(ts, routeModule(ts, read(rel), name), 'available');
    requireHidden(rel, page, outsideMobile(methods) && matchesExpression(ts, initializer(ts, available, page), predicate));
  }

  const shell = read(SHELL);
  const shellBody = statementsOf(ts, shell, 'ShellBody');
  const local = (statements, name, expected) => matchesExpression(ts, constInitializer(ts, statements, name), expected);
  const hidden = shellBody.findIndex(stmt => matchesStatements(ts, [stmt], 'const hidden = new Set<GuiPage>(composedHidden ?? []);'));
  requireHidden(SHELL, 'shell', hidden >= 0 && matchesStatements(ts, shellBody.slice(hidden + 1, hidden + 2), `
    for (const module of Object.values(registry.modules)) {
      for (const [page, available] of Object.entries(module.available ?? {})) {
        if (!available) continue;
        const shown = available({ capabilities, ports: portsOf(module), authenticated, canCall, composition });
        if (!shown) hidden.add(page as GuiPage);
      }
    }
  `)
    && local(shellBody, 'methodAccess', 'capabilities.methodAccess')
    && local(shellBody, 'canCall', 'useCallback((method: string) => methodAccess !== undefined && accessRefusal(methodAccess, method) === null, [methodAccess])')
    && local(shellBody, 'can', '(page: GuiPage) => registry.pages[page] !== undefined && !hidden.has(page)')
    && local(shellBody, 'route', "committedRoute.page === 'chat' || can(committedRoute.page) ? committedRoute : pageRoute(fallbackPage)"));
  requireHidden(SHELL, 'org', local(statementsOf(ts, shell, 'AccountAndDomain'), 'orgSource', 'capabilities.orgSource ?? UNWIRED_SOURCE'));

  const orgRel = `${DIR}/org.tsx`;
  const org = read(orgRel);
  requireHidden(orgRel, 'org', matchesExpression(ts, singleReturn(ts, namedFunction(ts, org, 'useOrgAvailable')?.body),
    "useOrgDomain().snapshot.status !== 'unwired'"));
  const orgPorts = initializer(ts, routeModule(ts, org, 'org'), 'createPorts');
  const users = orgPorts && ts.isArrowFunction(orgPorts)
    ? initializer(ts, explicitProperties(ts, unwrapParensAndFreeze(ts, orgPorts.body)), 'users') : null;
  requireHidden(orgRel, 'contacts', matchesExpression(ts, users, 'createContactUsersPort(input.client, input.methodAccess)'));
  requireHidden(USERS, 'contacts', matchesStatements(ts, statementsOf(ts, read(USERS), 'createContactUsersPort').slice(0, 2), `
    const port = client?.identity?.users;
    if (!port || typeof port.list !== 'function' || accessRefusal(methodAccess, 'identity.users.list') !== null) {
      return undefined;
    }
  `));

  const caps = statementsOf(ts, read(CAPS), 'createConnectedGuiCapabilities');
  requireHidden(CAPS, 'contacts', local(caps, 'agents', "directory.list !== undefined && accessRefusal(methodAccess, 'agent.list') === null ? directory : undefined"));
  requireHidden(CAPS, 'chat-new', local(caps, 'targetsReadable', "accessRefusal(methodAccess, 'targets', { kind: 'agent' }) === null"));

  const feedRel = `${DIR}/feed.tsx`;
  const feed = read(feedRel);
  for (const [page, func, method] of [
    ['feed', 'servedFeed', FEED_LIST],
    ['notifications', 'servedNotifications', 'notifications.list'],
  ]) {
    requireHidden(feedRel, page, matchesExpression(ts, singleReturn(ts, namedFunction(ts, feed, func)?.body),
      `ctx.canCall('${method}') ? ctx.ports?.${page} : undefined`));
  }

  const sidebar = propertyObject(ts, routeModule(ts, feed, 'feed'), 'sidebar');
  for (const [page, component, port, source, hook, badge] of [
    ['feed', 'FeedPage', 'feed', 'servedFeed(ctx)', 'useFeedController', 'ctx => useFeedEntryBadge(servedFeed(ctx), viewedOrg(ctx))'],
    ['notifications', 'Notifications', 'port', 'servedNotifications(ctx)', 'useNotificationsController', 'ctx => useNotificationsBadge(servedNotifications(ctx))'],
  ]) {
    const statements = statementsOf(ts, feed, component);
    const calls = statements.filter(ts.isVariableStatement)
      .flatMap(stmt => [...stmt.declarationList.declarations].map(decl => decl.initializer))
      .filter(node => node && ts.isCallExpression(node) && matchesExpression(ts, node.expression, hook));
    const args = calls.length === 1 ? explicitProperties(ts, calls[0].arguments[0]) : null;
    requireHidden(feedRel, page, local(statements, port, source)
      && matchesExpression(ts, initializer(ts, args, port), port)
      && matchesExpression(ts, initializer(ts, sidebar, page + 'Unread'), badge));
  }

  const avatarRel = 'gui/src/features/avatar/impl/data/ports.ts';
  const avatar = statementsOf(ts, read(avatarRel), 'buildPorts');
  for (const [action, methods] of [
    ['list', ['avatar.list']], ['readImage', ['avatar.image.read']], ['set', ['avatar.set']],
    ['upload', ['avatar.image.upload.begin', 'avatar.image.upload.append', 'avatar.image.upload.commit']],
  ]) {
    const expected = methods.map(method => `accessRefusal(access, '${method}')`).join(' ?? ');
    const writes = [];
    const visit = node => {
      if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken
          && matchesExpression(ts, node.left, 'ports.' + action)) writes.push(node);
      ts.forEachChild(node, visit);
    };
    avatar.forEach(visit);
    const block = writes[0]?.parent?.parent;
    const branch = block?.parent;
    const outer = branch?.parent;
    requireHidden(avatarRel, action, outsideMobile(methods) && writes.length === 1
      && ts.isBlock(block) && ts.isIfStatement(branch) && branch.thenStatement === block
      && matchesExpression(ts, branch.expression, 'refusal === null') && ts.isBlock(outer)
      && local(outer.statements, 'refusal', expected));
  }

  const deviceRel = `${DIR}/device.tsx`;
  const device = read(deviceRel);
  const sections = explicitProperties(ts, singleReturn(ts, namedFunction(ts, device, 'sectionsOf')?.body));
  const devicePorts = initializer(ts, routeModule(ts, device, 'device'), 'createPorts');
  const providers = devicePorts && ts.isArrowFunction(devicePorts)
    ? initializer(ts, explicitProperties(ts, unwrapParensAndFreeze(ts, devicePorts.body)), 'providers') : null;
  for (const [section, methods, guard] of [
    ['provider-keys', ['user.provider.list'], 'Boolean(ports.providers)'],
    ['platforms', ['adapter.list'], "ctx.canCall('adapter.list')"],
    ['diagnostics', ['top.snapshot', 'log.page'], 'Boolean(device.diagnostic || device.logs)'],
    ['updates', ['autoupdate.status', 'upgrade.steps.status', 'autoupdate.history'], 'Boolean(device.autoupdate || device.steps || device.history)'],
  ]) {
    requireHidden(deviceRel, section, outsideMobile(methods) && matchesExpression(ts, initializer(ts, sections, section), guard));
  }
  requireHidden(deviceRel, 'device section', local(statementsOf(ts, device, 'DevicePageRoute'), 'wanted',
    "ports && section && section !== 'overview' && sectionsOf(ctx, ports)[section] ? section : null"));
  requireHidden(deviceRel, 'provider-keys', matchesExpression(ts, providers, 'createProviderAccountsApi(input)'));
  requireHidden(PROVIDERS, 'provider-keys', matchesStatements(ts, statementsOf(ts, read(PROVIDERS), 'createProviderAccountsApi').slice(0, 3), `
    const provider = input.client.user?.provider;
    const can = (method: string, handler: unknown) =>
      typeof handler === 'function' && accessRefusal(input.methodAccess, method) === null;
    if (!provider || !can('user.provider.list', provider.list)) return undefined;
  `));

  if (!firstRunWizardRetired(ts, root)) {
    const directory = join(root, DIR);
    const routeFiles = existsSync(directory) ? readdirSync(directory).filter(name => /\.tsx?$/.test(name)) : [];
    const registered = [];
    for (const name of routeFiles) {
      const sf = read(`${DIR}/${name}`);
      const bindings = (sf?.statements ?? []).filter(ts.isVariableStatement)
        .flatMap(stmt => [...stmt.declarationList.declarations]);
      for (const { name: binding } of bindings) {
        if (!ts.isIdentifier(binding) || !binding.text.endsWith('Module')) continue;
        const module = routeModule(ts, sf, binding.text.slice(0, -'Module'.length));
        if (propertyObject(ts, module, 'pages')?.has('first-run')) {
          registered.push(propertyObject(ts, module, 'available'));
        }
      }
    }
    requireHidden(DIR, 'first-run', registered.length === 1 && matchesExpression(ts, initializer(ts, registered[0], 'first-run'),
      '({ capabilities }) => capabilities.firstRunWizardEnabled === true'));
  }
}
