// Extract finite inputs without loading or running the submitted module.
'use strict';
const fs = require('node:fs');
const path = require('node:path');

function check(ok, message) {
  if (!ok) throw new Error(message);
}

function domain(ts, text) {
  const file = ts.createSourceFile('subject.ts', text, ts.ScriptTarget.Latest);
  const kind = ts.SyntaxKind;
  check(!file.parseDiagnostics.length && file.statements.length === 1,
    '源码必须只包含一个函数声明，且无语法错误。');
  const [fn] = file.statements;
  check(ts.isFunctionDeclaration(fn) && fn.name && fn.body && !fn.asteriskToken &&
    !fn.typeParameters && fn.modifiers?.length === 1 && fn.modifiers[0].kind === kind.ExportKeyword &&
    fn.parameters.length && (!fn.type || fn.type.kind === kind.StringKeyword),
    '需要直接导出的同步具名函数，带有必填参数，返回类型可标注为 string。');

  function values(type) {
    if (type.kind === kind.BooleanKeyword) return [false, true];
    check(ts.isUnionTypeNode(type) && type.types.length > 1, '参数只支持 boolean 或字符串字面量联合。');
    const items = type.types.map(item => {
      check(ts.isLiteralTypeNode(item) && ts.isStringLiteral(item.literal) &&
        /^[A-Za-z0-9_-]+$/.test(item.literal.text), '枚举值仅允许字母、数字、下划线和连字符。');
      return item.literal.text;
    });
    check(new Set(items).size === items.length, '参数枚举值不能重复。');
    return items;
  }

  const names = new Set();
  const parameters = fn.parameters.map(param => {
    check(ts.isIdentifier(param.name) && param.name.text !== 'this' && !names.has(param.name.text) &&
      param.type && !param.modifiers && !param.initializer && !param.dotDotDotToken && !param.questionToken,
      '参数必须是互异的必填标识符，显式声明类型且无默认值。');
    names.add(param.name.text);
    return { name: param.name.text, values: values(param.type) };
  });

  const operators = new Set([kind.EqualsEqualsEqualsToken, kind.ExclamationEqualsEqualsToken,
    kind.AmpersandAmpersandToken, kind.BarBarToken]);
  function expression(node) {
    if (ts.isIdentifier(node)) return names.has(node.text);
    if (ts.isParenthesizedExpression(node)) return expression(node.expression);
    if (ts.isPrefixUnaryExpression(node)) {
      return node.operator === kind.ExclamationToken && expression(node.operand);
    }
    if (ts.isBinaryExpression(node)) {
      return operators.has(node.operatorToken.kind) && expression(node.left) && expression(node.right);
    }
    if (ts.isConditionalExpression(node)) {
      return expression(node.condition) && expression(node.whenTrue) && expression(node.whenFalse);
    }
    return ts.isStringLiteral(node) || ts.isNumericLiteral(node) || node.kind === kind.NullKeyword ||
      node.kind === kind.TrueKeyword || node.kind === kind.FalseKeyword;
  }

  let hasReturn = false;
  function statement(node) {
    if (ts.isBlock(node)) {
      node.statements.forEach(statement);
    } else if (ts.isIfStatement(node)) {
      check(expression(node.expression), '分支条件含不支持的表达式。');
      statement(node.thenStatement);
      if (node.elseStatement) statement(node.elseStatement);
    } else {
      check(ts.isReturnStatement(node) && node.expression && expression(node.expression),
        '函数体只支持条件分支、语句块和无副作用的返回表达式。');
      hasReturn = true;
    }
  }
  statement(fn.body);
  check(hasReturn, '函数缺少返回语句。');
  const signature = { name: fn.name.text, parameters };
  if (process.argv[3] === '--include-return') signature.explicitString = !!fn.type;
  return signature;
}

try {
  check((process.argv.length === 3 || (process.argv.length === 4 && process.argv[3] === '--include-return')) &&
    path.isAbsolute(process.argv[2]), '请提供 TypeScript 模块的绝对路径。');
  const ts = require(process.argv[2]);
  const text = new TextDecoder('utf-8', { fatal: true }).decode(fs.readFileSync(0));
  process.stdout.write(JSON.stringify(domain(ts, text)));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
