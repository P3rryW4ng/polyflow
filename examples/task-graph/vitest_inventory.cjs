// Read the synthetic Vitest history as data. Only load the supplied compiler.
'use strict';
const fs = require('node:fs');
const path = require('node:path');

function check(ok, message) {
  if (!ok) throw new Error(message);
}

function inventory(ts, text, legacyNull) {
  const file = ts.createSourceFile('history.test.ts', text, ts.ScriptTarget.Latest);
  const lines = text.split(/\r\n|[\r\n\u2028\u2029]/);
  check(!file.parseDiagnostics.length && file.statements.length === 3,
    '历史测试必须包含两条导入和一个 describe。');

  function imports(node) {
    const clause = node.importClause;
    const bindings = clause?.namedBindings;
    check(ts.isImportDeclaration(node) && !node.modifiers && !node.attributes &&
      ts.isStringLiteral(node.moduleSpecifier) &&
      bindings && ts.isNamedImports(bindings) && !clause.isTypeOnly && !clause.name &&
      bindings.elements.every(item => !item.propertyName && !item.isTypeOnly),
      '只支持直接命名导入。');
    return bindings.elements.map(item => item.name.text);
  }

  function direct(node, name, count) {
    check(ts.isCallExpression(node) && !node.questionDotToken && !node.typeArguments &&
      ts.isIdentifier(node.expression) && node.expression.text === name &&
      (count === undefined || node.arguments.length === count), `需要直接调用 ${name}。`);
    return node.arguments;
  }

  function group(statement, name) {
    check(ts.isExpressionStatement(statement), `需要 ${name} 调用。`);
    const [title, fn] = direct(statement.expression, name, 2);
    check(ts.isStringLiteral(title) && title.text.trim() &&
      ts.isArrowFunction(fn) && !fn.parameters.length && !fn.modifiers && !fn.typeParameters &&
      !fn.type && ts.isBlock(fn.body) && fn.body.statements.length,
      `${name} 需要固定标题和非空的同步无参箭头函数。`);
    return [title.text, fn.body.statements];
  }

  function literal(node) {
    if (ts.isStringLiteral(node)) return node.text;
    if (node.kind === ts.SyntaxKind.TrueKeyword) return true;
    if (node.kind === ts.SyntaxKind.FalseKeyword) return false;
    // An assertion for a JavaScript caller may use null! at the TypeScript boundary.
    if (legacyNull && (node.kind === ts.SyntaxKind.NullKeyword ||
        (ts.isNonNullExpression(node) && node.expression.kind === ts.SyntaxKind.NullKeyword))) return null;
    throw new Error('调用参数不是支持的字面量。');
  }

  const [vitest, subject, describe] = file.statements;
  const api = imports(vitest);
  const names = imports(subject);
  check(vitest.moduleSpecifier.text === 'vitest' && api.length === 3 &&
    ['describe', 'expect', 'it'].every(name => api.includes(name)),
    '必须从 vitest 导入 describe、expect 和 it。');
  check(/^\.\.?\/.+/.test(subject.moduleSpecifier.text) && names.length === 1 && !api.includes(names[0]),
    '必须从相对路径直接导入一个被测函数。');
  const [suite, tests] = group(describe, 'describe');
  const titles = new Set();
  const inputs = new Set();
  const rows = [];
  for (const test of tests) {
    const [title, statements] = group(test, 'it');
    check(!titles.has(title), 'it 标题不能重复。');
    titles.add(title);
    for (const statement of statements) {
      const line = file.getLineAndCharacterOfPosition(statement.getStart(file)).line + 1;
      const quote = lines[line - 1].trim();
      check(ts.isExpressionStatement(statement) && quote === statement.getText(file),
        `第 ${line} 行必须为独占一行的断言。`);
      const matcher = statement.expression;
      const access = matcher.expression;
      check(ts.isCallExpression(matcher) && !matcher.questionDotToken && !matcher.typeArguments &&
        ts.isPropertyAccessExpression(access) && !access.questionDotToken &&
        access.name.text === 'toBe' && matcher.arguments.length === 1 &&
        ts.isStringLiteral(matcher.arguments[0]), `第 ${line} 行必须用 toBe 比较完整字符串。`);
      const [target] = direct(access.expression, 'expect', 1);
      const args = direct(target, names[0]).map(literal);
      const key = JSON.stringify(args);
      check(!inputs.has(key), `第 ${line} 行的输入重复。`);
      inputs.add(key);
      rows.push({ line, quote, title, suite, expected: matcher.arguments[0].text,
        call: target.getText(file), args });
    }
  }
  return rows;
}

try {
  const legacyNull = process.argv.length === 4 && process.argv[3] === '--legacy-null';
  check((process.argv.length === 3 || legacyNull) && path.isAbsolute(process.argv[2]),
    '请提供 TypeScript 模块的绝对路径。');
  const ts = require(process.argv[2]);
  const text = new TextDecoder('utf-8', { fatal: true }).decode(fs.readFileSync(0));
  process.stdout.write(JSON.stringify(inventory(ts, text, legacyNull)));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
