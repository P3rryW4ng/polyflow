// Describe one forwarding step without resolving imports or executing the source.
'use strict';
const fs = require('node:fs');
const path = require('node:path');

function check(ok, message) {
  if (!ok) throw new Error(message);
}

function binding(ts, node) {
  check(node && ts.isIdentifier(node), '需要具名标识符。');
  const kind = ts.SyntaxKind;
  const keyword = ts.identifierToKeywordKind(node);
  check(!(keyword >= kind.FirstReservedWord && keyword <= kind.LastFutureReservedWord) &&
    !['await', 'eval', 'arguments'].includes(node.text), '不能使用模块保留字作为标识符。');
  return node.text;
}

function directImport(ts, node) {
  const clause = node.importClause;
  const bindings = clause?.namedBindings;
  check(ts.isImportDeclaration(node) && !node.modifiers && !node.attributes &&
    ts.isStringLiteral(node.moduleSpecifier) && /^\.\.?\/[^\\?#\x00-\x1f]+$/.test(node.moduleSpecifier.text) &&
    bindings && ts.isNamedImports(bindings) && !clause.name && !clause.isTypeOnly &&
    !clause.phaseModifier && bindings.elements.length === 1,
    '需要从相对路径直接导入一个具名函数。');
  const [item] = bindings.elements;
  check(!item.propertyName && !item.isTypeOnly, '不支持导入别名或类型导入。');
  return { specifier: node.moduleSpecifier.text, imported: binding(ts, item.name) };
}

function enumValue(ts, node) {
  check(ts.isStringLiteral(node) && /^[A-Za-z0-9_-]+$/.test(node.text),
    '枚举值仅允许字母、数字、下划线和连字符。');
  return node.text;
}

function domain(ts, type) {
  if (type.kind === ts.SyntaxKind.BooleanKeyword) return [false, true];
  check(ts.isUnionTypeNode(type) && type.types.length > 1, '参数只支持 boolean 或字符串字面量联合。');
  const values = type.types.map(item => {
    check(ts.isLiteralTypeNode(item), '只支持字符串字面量联合。');
    return enumValue(ts, item.literal);
  });
  check(new Set(values).size === values.length, '参数枚举值不能重复。');
  return values;
}

function argumentsFor(ts, call, parameters) {
  const kind = ts.SyntaxKind;
  const unused = new Map(parameters.map(p => [p.name, p.values]));
  function take(node, booleanOnly = false) {
    check(ts.isIdentifier(node) && unused.has(node.text), '只能引用尚未转发的形参。');
    check(!booleanOnly || typeof unused.get(node.text)[0] === 'boolean', '取反和条件选择只支持布尔形参。');
    unused.delete(node.text);
    return node.text;
  }
  const args = call.arguments.map(arg => {
    if (ts.isIdentifier(arg)) return { param: take(arg) };
    if (ts.isPrefixUnaryExpression(arg) && arg.operator === kind.ExclamationToken) {
      return { not: take(arg.operand, true) };
    }
    if (ts.isConditionalExpression(arg)) {
      const yes = enumValue(ts, arg.whenTrue);
      const no = enumValue(ts, arg.whenFalse);
      check(yes !== no, '条件选择的两个枚举值不能相同。');
      return { choose: take(arg.condition, true), yes, no };
    }
    if (arg.kind === kind.TrueKeyword || arg.kind === kind.FalseKeyword) {
      return { literal: arg.kind === kind.TrueKeyword };
    }
    return { literal: enumValue(ts, arg) };
  });
  check(!unused.size, '每个形参都必须转发一次。');
  return args;
}

function forward(ts, text) {
  const file = ts.createSourceFile('forward.ts', text, ts.ScriptTarget.Latest);
  const kind = ts.SyntaxKind;
  const [subject, fn] = file.statements;
  check(!file.parseDiagnostics.length && file.statements.length === 2 &&
    ts.isFunctionDeclaration(fn) && fn.body && !fn.asteriskToken && !fn.typeParameters &&
    fn.modifiers?.length === 1 && fn.modifiers[0].kind === kind.ExportKeyword &&
    fn.type?.kind === kind.StringKeyword && fn.parameters.length && fn.body.statements.length === 1,
    '转发模块须仅含一条导入和一个直接导出的同步函数，带有必填参数且返回 string。');
  const route = directImport(ts, subject);
  const name = binding(ts, fn.name);
  const names = new Set([route.imported, name]);
  check(names.size === 2, '导出函数不能与导入函数同名。');
  const parameters = fn.parameters.map(param => {
    const name = binding(ts, param.name);
    check(!names.has(name) && param.type && !param.modifiers && !param.initializer &&
      !param.dotDotDotToken && !param.questionToken, '形参须互异、必填且不能遮蔽函数名。');
    names.add(name);
    return { name, values: domain(ts, param.type) };
  });

  const [statement] = fn.body.statements;
  check(ts.isReturnStatement(statement) && statement.expression, '只允许一条返回语句。');
  let prefix = '';
  let call = statement.expression;
  if (ts.isBinaryExpression(call)) {
    check(call.operatorToken.kind === kind.PlusToken && ts.isStringLiteral(call.left) &&
      call.left.text, '前缀须为非空的字符串字面量。');
    prefix = call.left.text;
    call = call.right;
  }
  check(ts.isCallExpression(call) && !call.questionDotToken && !call.typeArguments &&
    ts.isIdentifier(call.expression) && call.expression.text === route.imported,
    '只允许直接调用导入的函数。');
  return { name, ...route, parameters, prefix, args: argumentsFor(ts, call, parameters) };
}

module.exports = forward;

if (require.main === module) {
  try {
    check(process.argv.length === 3 && path.isAbsolute(process.argv[2]), '请提供 TypeScript 模块的绝对路径。');
    const ts = require(process.argv[2]);
    const text = new TextDecoder('utf-8', { fatal: true }).decode(fs.readFileSync(0));
    process.stdout.write(JSON.stringify(forward(ts, text)));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
