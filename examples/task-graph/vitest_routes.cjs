// Read one direct presentation call or the subject import of an inventoried test.
'use strict';
const fs = require('node:fs');
const path = require('node:path');

function check(ok, message) {
  if (!ok) throw new Error(message);
}

function directImport(ts, node) {
  const clause = node.importClause;
  const bindings = clause?.namedBindings;
  check(ts.isImportDeclaration(node) && !node.modifiers && !node.attributes &&
    ts.isStringLiteral(node.moduleSpecifier) && /^\.\.?\/.+/.test(node.moduleSpecifier.text) &&
    bindings && ts.isNamedImports(bindings) && !clause.name && !clause.isTypeOnly &&
    !clause.phaseModifier && bindings.elements.length === 1,
    '需要从相对路径直接导入一个具名函数。');
  const [item] = bindings.elements;
  check(!item.propertyName && !item.isTypeOnly, '不支持导入别名或类型导入。');
  return { specifier: node.moduleSpecifier.text, imported: item.name.text };
}

function presentation(ts, statements) {
  const kind = ts.SyntaxKind;
  const [subject, fn] = statements;
  check(statements.length === 2 && ts.isFunctionDeclaration(fn) && fn.name && fn.body &&
    !fn.asteriskToken && !fn.typeParameters && fn.modifiers?.length === 1 &&
    fn.modifiers[0].kind === kind.ExportKeyword && fn.type?.kind === kind.StringKeyword &&
    fn.parameters.length === 2 && fn.body.statements.length === 1,
    '展示模块只支持一条导入和一个直接导出的同步双参函数，返回类型为 string。');
  const route = directImport(ts, subject);
  const names = new Set([route.imported, fn.name.text]);
  check(names.size === 2, '导出函数不能与导入函数同名。');
  for (const param of fn.parameters) {
    check(ts.isIdentifier(param.name) && param.name.text !== 'this' && !names.has(param.name.text) &&
      param.type && !param.modifiers && !param.initializer && !param.dotDotDotToken && !param.questionToken,
      '参数必须是互异的必填标识符，不得遮蔽函数名或使用默认值。');
    names.add(param.name.text);
  }
  const [status, flag] = fn.parameters;
  check(ts.isUnionTypeNode(status.type) && status.type.types.length > 1 &&
    flag.type.kind === kind.BooleanKeyword, '参数依次为字符串字面量联合和 boolean。');
  const statuses = status.type.types.map(item => {
    check(ts.isLiteralTypeNode(item) && ts.isStringLiteral(item.literal) &&
      /^[A-Za-z0-9_-]+$/.test(item.literal.text), '状态值必须是有效的字符串枚举值。');
    return item.literal.text;
  });
  check(new Set(statuses).size === statuses.length, '状态枚举值不能重复。');

  const [statement] = fn.body.statements;
  const value = statement.expression;
  check(ts.isReturnStatement(statement) && value && ts.isBinaryExpression(value) &&
    value.operatorToken.kind === kind.PlusToken && ts.isStringLiteral(value.left) && value.left.text,
    '只能返回固定的字符串前缀与调用结果之和。');
  const call = value.right;
  check(ts.isCallExpression(call) && !call.questionDotToken && !call.typeArguments &&
    ts.isIdentifier(call.expression) && call.expression.text === route.imported &&
    call.arguments.length === 3, '需要直接调用导入的函数并传入三个参数。');
  const [channel, first, second] = call.arguments;
  check(ts.isStringLiteral(channel) && /^[A-Za-z0-9_-]+$/.test(channel.text) &&
    ts.isIdentifier(first) && first.text === status.name.text &&
    ts.isIdentifier(second) && second.text === flag.name.text,
    '渠道必须是固定的字符串枚举值，其余两个参数须按原顺序直接传入。');
  return { name: fn.name.text, ...route, prefix: value.left.text, channel: channel.text, statuses };
}

function inspect(ts, data) {
  check(data && typeof data === 'object' && Object.keys(data).length === 1 &&
    (typeof data.source === 'string' || typeof data.test === 'string'),
    '每次只接受 source 或 test 中的一份源码。');
  const file = ts.createSourceFile('route.ts', data.source ?? data.test, ts.ScriptTarget.Latest);
  check(!file.parseDiagnostics.length, 'TypeScript 源码存在语法错误。');
  if (data.source !== undefined) return presentation(ts, file.statements);

  // vitest_inventory.cjs checks the suite, assertion syntax and calls separately.
  const [vitest, subject] = file.statements;
  check(file.statements.length === 3 && ts.isImportDeclaration(vitest) &&
    ts.isStringLiteral(vitest.moduleSpecifier) && vitest.moduleSpecifier.text === 'vitest',
    '需要已核对的 Vitest 测试文件。');
  return directImport(ts, subject);
}

try {
  check(process.argv.length === 3 && path.isAbsolute(process.argv[2]), '请提供 TypeScript 模块的绝对路径。');
  const ts = require(process.argv[2]);
  const text = new TextDecoder('utf-8', { fatal: true }).decode(fs.readFileSync(0));
  process.stdout.write(JSON.stringify(inspect(ts, JSON.parse(text))));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
