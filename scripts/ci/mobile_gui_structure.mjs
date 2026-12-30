/**
 * Structural checks for the mobile catalog binding and its shared GUI entry points.
 * Match the reviewed AST shapes at the relevant declarations and return sites.
 * Changes to this wiring require updating the corresponding review fixtures.
 */

function childrenOf(ts, node) {
  const children = [];
  ts.forEachChild(node, child => { children.push(child); });
  return children;
}

function sameAst(ts, actual, expected) {
  if (!actual || !expected) return false;
  if (ts.isParenthesizedExpression(actual)) return sameAst(ts, actual.expression, expected);
  if (ts.isParenthesizedExpression(expected)) return sameAst(ts, actual, expected.expression);
  if (ts.isIdentifier(expected) && expected.text === '__diagnostic__') {
    return ts.isStringLiteralLike(actual) || (ts.isTemplateExpression(actual) && actual.templateSpans.every(span => {
      const value = span.expression;
      return ts.isIdentifier(value) || (ts.isPropertyAccessExpression(value) && ts.isIdentifier(value.expression));
    }));
  }
  if (actual.kind !== expected.kind) return false;
  if (ts.isIdentifier(expected) || ts.isStringLiteralLike(expected) || ts.isNumericLiteral(expected)
    || ts.isTemplateLiteralToken(expected)) {
    return actual.text === expected.text;
  }
  if (ts.isVariableDeclarationList(expected)
    && (actual.flags & ts.NodeFlags.BlockScoped) !== (expected.flags & ts.NodeFlags.BlockScoped)) return false;
  const left = childrenOf(ts, actual);
  const right = childrenOf(ts, expected);
  return left.length === right.length && left.every((node, index) => sameAst(ts, node, right[index]));
}

function parseExample(ts, code) {
  return ts.createSourceFile('shape.tsx', code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
}

export function matchesExpression(ts, node, expression) {
  return sameAst(ts, node, parseExample(ts, `(${expression});`).statements[0].expression);
}

export function matchesStatements(ts, nodes, source) {
  const expected = parseExample(ts, source).statements;
  return nodes.length === expected.length && nodes.every((node, index) => sameAst(ts, node, expected[index]));
}

export function namedFunction(ts, sf, name) {
  return sf?.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === name);
}

export function constInitializer(ts, statements, name) {
  const bindings = statements.filter(ts.isVariableStatement)
    .flatMap(statement => [...statement.declarationList.declarations])
    .filter(decl => ts.isIdentifier(decl.name) && decl.name.text === name);
  const [binding] = bindings;
  return bindings.length === 1 && binding.parent.declarations.length === 1 && (binding.parent.flags & ts.NodeFlags.Const)
    ? binding.initializer : undefined;
}

export function ownReturns(ts, body) {
  const returns = [];
  function walk(node) {
    if (ts.isFunctionLike(node)) return;
    if (ts.isReturnStatement(node)) returns.push(node);
    ts.forEachChild(node, walk);
  }
  if (body) walk(body);
  return returns;
}

export function singleReturn(ts, body) {
  const returns = ownReturns(ts, body);
  return returns.length === 1 && returns[0] === body.statements.at(-1) ? returns[0].expression : undefined;
}

export function explicitProperties(ts, obj) {
  if (!obj || !ts.isObjectLiteralExpression(obj)) return null;
  const properties = new Map();
  for (const prop of obj.properties) {
    if (!ts.isPropertyAssignment(prop) && !ts.isShorthandPropertyAssignment(prop) && !ts.isMethodDeclaration(prop)) return null;
    if (!ts.isIdentifier(prop.name) && !ts.isStringLiteralLike(prop.name)) return null;
    if (properties.has(prop.name.text)) return null;
    properties.set(prop.name.text, prop);
  }
  return properties;
}

export function initializer(ts, properties, name) {
  const prop = properties?.get(name);
  if (!prop) return undefined;
  if (ts.isPropertyAssignment(prop)) return prop.initializer;
  if (ts.isShorthandPropertyAssignment(prop) && !prop.objectAssignmentInitializer) return prop.name;
  return undefined;
}

export function jsxAttribute(ts, element, name) {
  const attrs = element.attributes.properties;
  if (attrs.some(ts.isJsxSpreadAttribute)) return undefined;
  const matches = attrs.filter(attr => ts.isIdentifier(attr.name) && attr.name.text === name);
  const value = matches.length === 1 ? matches[0].initializer : undefined;
  return value && ts.isJsxExpression(value) ? value.expression : undefined;
}

const METHOD_CATALOG = `
let methods: readonly BackendMethod[] | null = null;
if (descriptor.methods !== undefined) {
  const seen = new Set<string>();
  for (const method of descriptor.methods) {
    if (!method || typeof method.name !== 'string' || !method.name.trim()
      || typeof method.callable !== 'boolean'
      || typeof method.state !== 'string' || !method.state.trim()
      || typeof method.mutates !== 'boolean') {
      throw new TypeError(__diagnostic__);
    }
    if (seen.has(method.name)) throw new TypeError(__diagnostic__);
    seen.add(method.name);
  }
  methods = Object.freeze(descriptor.methods.map((method) => Object.freeze({
    name: method.name, callable: method.callable, state: method.state, mutates: method.mutates,
    ...(method.mode === 'server-stream' ? { mode: method.mode } : {}),
  })));
}
let verifiedWrites: ReadonlySet<string> | null = null;
if (descriptor.verifiedWrites !== undefined) {
  const seen = new Set<string>();
  for (const method of descriptor.verifiedWrites) {
    if (typeof method !== 'string' || !method.trim() || seen.has(method)) {
      throw new TypeError(__diagnostic__);
    }
    if (methods !== null && !methods.some((entry) => entry.name === method && entry.mutates)) {
      throw new TypeError(__diagnostic__);
    }
    seen.add(method);
  }
  verifiedWrites = Object.freeze(new Set(seen));
}
`;

const METHOD_STATUS = `(method: string): MethodAvailability => {
  if (methods === null) return Object.freeze({ available: true });
  const declared = methods.find((entry) => entry.name === method);
  if (declared === undefined) {
    return Object.freeze({ available: false, code: 'METHOD_NOT_FOUND', reason: __diagnostic__ });
  }
  if (!declared.callable) {
    if (declared.state === 'incompatible') {
      return Object.freeze({ available: false, code: 'METHOD_INCOMPATIBLE', reason: __diagnostic__ });
    }
    if (declared.state === 'available' && declared.mutates && verifiedWrites !== null && !verifiedWrites.has(method)) {
      return Object.freeze({ available: false, code: 'WRITE_METHOD_UNVERIFIED', reason: __diagnostic__ });
    }
    return Object.freeze({ available: false, code: 'METHOD_NOT_CALLABLE', reason: __diagnostic__ });
  }
  return Object.freeze({ available: true });
}`;

const METHOD_ACCESS = `(method) => {
  const catalogStatus = methodStatus(method);
  if (!catalogStatus.available || verifiedWrites === null) return catalogStatus;
  const mutates = methods?.find((entry) => entry.name === method)?.mutates === true;
  if (mutates && !verifiedWrites.has(method)) {
    return Object.freeze({ available: false, code: 'WRITE_METHOD_UNVERIFIED', reason: __diagnostic__ });
  }
  return catalogStatus;
}`;

const INVOKE = `
if (retired) {
  throw new TransportError('configuration', 'BACKEND_CONNECTION_RETIRED', __diagnostic__, {
    method, requestId: null, status: null, dispatch: 'not-dispatched',
    catalogDigest: snapshot.catalogDigest, attempts: 0, startedAt: Date.now(), durationMs: 0,
  });
}
const availability = methodAccess(method, params);
if (!availability.available) {
  throw new TransportError('configuration', availability.code ?? 'METHOD_NOT_AVAILABLE',
    availability.reason ?? __diagnostic__, {
      method, requestId: null, status: null, dispatch: 'not-dispatched',
      catalogDigest: snapshot.catalogDigest, attempts: 0, startedAt: Date.now(), durationMs: 0,
    });
}
return transport.invoke<TResult>(method, params, { ...options, catalogDigest: snapshot.catalogDigest });
`;

export function connectionHasCatalogBoundary(ts, sf) {
  const factory = namedFunction(ts, sf, 'createBackendConnection');
  const body = factory?.body;
  if (!body || body.statements.length !== 14) return false;
  const statements = body.statements;
  const client = constInitializer(ts, [statements[11]], 'client');
  const result = singleReturn(ts, body);
  if (!result || !ts.isCallExpression(result) || result.arguments.length !== 1
    || !matchesExpression(ts, result.expression, 'Object.freeze') || !ts.isObjectLiteralExpression(result.arguments[0])) return false;
  return matchesStatements(ts, [statements[0]], `if (descriptor.interfaceVersion !== 1
    || !['daemon', 'contract-mock'].includes(descriptor.driver)
    || !['bootstrap', 'restoring', 'ready'].includes(descriptor.phase)
    || typeof descriptor.generation !== 'string' || !descriptor.generation.trim()
    || (descriptor.principalActor !== undefined && (typeof descriptor.principalActor !== 'string' || !descriptor.principalActor.trim()))
    || (descriptor.principalNode !== undefined && (typeof descriptor.principalNode !== 'string' || !descriptor.principalNode.trim()))
    || typeof descriptor.catalogDigest !== 'string' || !descriptor.catalogDigest.trim()) {
    throw new TypeError(__diagnostic__);
  }`)
    && matchesStatements(ts, statements.slice(1, 5), METHOD_CATALOG)
    && matchesExpression(ts, constInitializer(ts, [statements[5]], 'methodStatus'), METHOD_STATUS)
    && matchesExpression(ts, constInitializer(ts, [statements[6]], 'methodAccess'), METHOD_ACCESS)
    && matchesExpression(ts, constInitializer(ts, [statements[7]], 'snapshot'), `Object.freeze({
      interfaceVersion: 1, driver: descriptor.driver, phase: descriptor.phase,
      generation: descriptor.generation, catalogDigest: descriptor.catalogDigest,
      ...(descriptor.principalActor === undefined ? {} : { principalActor: descriptor.principalActor }),
      ...(descriptor.principalNode === undefined ? {} : { principalNode: descriptor.principalNode }),
      ...(methods === null ? {} : { methods }),
      ...(verifiedWrites === null ? {} : { verifiedWrites: Object.freeze([...verifiedWrites]) }),
    })`)
    && matchesStatements(ts, statements.slice(8, 11), `
      let retired = false;
      const lifetime = new AbortController();
      const streamable = methods?.some(entry => entry.mode === 'server-stream' && entry.callable && !entry.mutates
        && 'stream' in (methodMetadata[entry.name as keyof typeof methodMetadata] ?? {}));`)
    && matchesExpression(ts, client, `createGeneratedClient({
      async stream(method, params, signal, receive) {
        if (retired || !transport.stream || !streamable || !methodAccess(method, params).available) return 'refused';
        const combined = linkSignals(signal, lifetime.signal);
        try {
          return await transport.stream(method, params, combined.signal, bytes => {
            if (!combined.signal.aborted) receive(bytes);
          }, snapshot.catalogDigest);
        } finally {
          combined.release();
        }
      },
      async invoke<TResult>(method: string, params: object = {}, options: RequestOptions = {}): Promise<TResult> {
        ${INVOKE}
      },
    })`)
    && matchesExpression(ts, constInitializer(ts, [statements[12]], 'history'), `createHistoryWatcher(
      client.daemon.subscribe, Boolean(streamable && transport.stream),
      (epoch, phase) => transport.observeCatalog?.(epoch, phase), lifecycle.beginTransition)`)
    && matchesExpression(ts, result.arguments[0], `({
      descriptor: snapshot, watchHistory: streamable ? history.watchHistory : undefined, client, methods, methodStatus, methodAccess,
      ...(lifecycle.beginTransition ? { beginTransition: lifecycle.beginTransition } : {}),
      retire() { retired = true; history.retire(); lifetime.abort(); },
    })`);
}
