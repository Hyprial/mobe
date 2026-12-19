import { readdirSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const requireGui = createRequire(new URL('../../gui/package.json', import.meta.url));
const postcss = requireGui('postcss');
const ts = requireGui('typescript');
const root = fileURLToPath(new URL('../../gui/src/', import.meta.url));
const library = /^(?:motion|framer-motion|motion-dom|animejs|tw-animate-css)(?:\/|$)/;
const property = /^(?:animation|transition)(?:-(?:duration|timing-function|delay|property))?$/i;
const time = /(?:^|[^\w-])(?:\d*\.)?\d+(?:ms|s)\b/i;
const curve = /(?:^|[\s,(])(?:ease(?:-in-out|-in|-out)?|linear|step-start|step-end|steps|cubic-bezier)(?=\s|$|[,()])/i;
const utility = /(?:^|:)!?(?:duration-|delay-|ease-|animate-(?!none$)|transition-all$|\[(?:transition|animation)(?:-[\w-]+)?:)/;
const tokenUtility = /(?:^|:)(?:duration|delay|ease)-\[var\(--ui-(?:motion|ease)-[\w-]+\)\]!?$/;

function invalidStyle(name, value) {
  if (name.startsWith('--')) return time.test(value) || curve.test(value);
  const prop = name.replace(/^(?:-webkit-|Webkit)/i, '').replace(/[A-Z]/g, c => `-${c.toLowerCase()}`).replace(/^-/, '');
  if (!property.test(prop) || /^(none|initial|unset|inherit|revert)$/.test(value)) return false;
  const rest = value.replace(/var\(\s*--ui-(?:motion|ease)-[\w-]+\s*\)/g, ' ');
  return time.test(rest) || curve.test(rest) || /\bvar\(|\ball\b|\$\{/.test(rest)
    || (/(?:duration|timing-function|delay)$/.test(prop) && /[^,\s]/.test(rest));
}

export function violations(file, source) {
  if (file === 'styles/tokens.css' || file.startsWith('components/motion/impl/')) return [];
  const errors = [];
  const report = (line, code) => errors.push(`${file}:${line} ${code}`);
  if (file.endsWith('.css')) {
    const css = postcss.parse(source, { from: file });
    css.walkDecls(decl => {
      if (invalidStyle(decl.prop, decl.value)) report(decl.source.start.line, decl.toString());
    });
    css.walkAtRules('import', rule => {
      if (library.test(rule.params.replace(/^["']/, ''))) report(rule.source.start.line, rule.params);
    });
    return errors;
  }
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  function visit(node) {
    const flag = code => report(tree.getLineAndCharacterOfPosition(node.getStart(tree)).line + 1, code);
    if (ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
      const parent = node.parent;
      if (library.test(node.text) && (ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent)
        || ts.isExternalModuleReference(parent) || (ts.isCallExpression(parent) && ['import', 'require'].includes(parent.expression.getText(tree))))) flag(node.text);
      for (const word of node.text.split(/\s+/)) {
        if (utility.test(word) && !tokenUtility.test(word)) flag(word);
      }
    }
    if (ts.isCallExpression(node)) {
      const call = node.expression;
      if ((ts.isPropertyAccessExpression(call) && call.name.text === 'animate')
        || (ts.isElementAccessExpression(call) && call.argumentExpression.text === 'animate')) flag('animate()');
      if (ts.isPropertyAccessExpression(call) && call.name.text === 'setProperty' && node.arguments[0]?.text
        && invalidStyle(node.arguments[0].text, node.arguments[1]?.text ?? '')) flag(call.getText(tree));
    }
    if (ts.isNewExpression(node) && /^(?:window\.)?(?:Animation|KeyframeEffect)$/.test(node.expression.getText(tree))) {
      flag(node.expression.getText(tree));
    }
    const assignment = ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken
      && (ts.isPropertyAccessExpression(node.left) || ts.isElementAccessExpression(node.left));
    if (ts.isPropertyAssignment(node) || ts.isJsxAttribute(node) || assignment) {
      const key = assignment ? node.left.name ?? node.left.argumentExpression : node.name;
      const name = ts.isComputedPropertyName(key) ? key.expression.text : key.text;
      const init = assignment ? node.right : node.initializer;
      if (name && init) {
        const value = ts.isJsxExpression(init) ? init.expression : init;
        if (invalidStyle(name, value?.text ?? value?.getText(tree) ?? '')
          || (property.test(name) && value && !ts.isStringLiteralLike(value))) flag(name);
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return errors;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const files = readdirSync(root, { recursive: true }).filter(path => /\.(?:css|[cm]?[jt]sx?)$/.test(path)).sort();
  const errors = files.flatMap(path => violations(path.replaceAll('\\', '/'), readFileSync(join(root, path), 'utf8')));
  if (!files.length) throw new Error('No GUI files scanned');
  for (const error of errors) console.error(error);
  console.log(`GUI motion: ${files.length} files, ${errors.length} violations. Use components/motion or --ui-motion-* and --ui-ease-*.`);
  if (errors.length) process.exitCode = 1;
}
