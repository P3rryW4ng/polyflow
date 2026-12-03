"""Index public names in pinned Git objects, without importing repository code."""
import ast
from pathlib import Path, PurePosixPath
import json
import re
import shutil
import subprocess
import tempfile

from common import WorkflowError, blobs, canonical, git, safe_path, sha

MAX_FILES = 120
MAX_FILE_BYTES = 192_000
MAX_TOTAL_BYTES = 2_000_000
MAX_SYMBOLS = 180
EXCLUDED = {"test", "tests", "__tests__", "testfixtures", "androidtest", "private", "private-roles",
            "role-docs", "secrets", "credentials", "node_modules", "build", "dist", "target", "vendor"}


def _eligible(name):
    try:
        safe_path(name)
    except WorkflowError:
        return False
    p = PurePosixPath(name)
    return (not any(part.casefold() in EXCLUDED for part in p.parts)
            and not p.name.startswith("test_")
            and not re.search(r"\.(?:test|spec)\.[cm]?js$", p.name))


def _python_names(path, source):
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[0] == "src":
        parts.pop(0)
    if parts and parts[-1] == "__init__":
        parts.pop()
    if not parts or any(not p.isidentifier() or p.startswith("_") for p in parts):
        return []
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    declarations = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    exported = None
    for statement in module.body:
        if isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                value = statement.value
                if (isinstance(statement, ast.AugAssign) or not isinstance(value, (ast.List, ast.Tuple))
                        or not all(isinstance(v, ast.Constant) and isinstance(v.value, str) for v in value.elts)):
                    return []
                exported = {v.value for v in value.elts}
    names = []
    for declaration in module.body:
        if (not isinstance(declaration, declarations) or declaration.name.startswith("_")
                or (exported is not None and declaration.name not in exported)):
            continue
        public = ".".join([*parts, declaration.name])
        names.append(public)
        if isinstance(declaration, ast.ClassDef):
            names.extend(public + "." + member.name for member in declaration.body
                         if isinstance(member, declarations) and not member.name.startswith("_"))
    return names


# Acorn is Node's own JavaScript parser. Parse JSON from stdin; never import, evaluate
# or run project modules. If Node does not ship this parser, expose no JS targets.
NODE_PARSE = r"""
const fs = require("node:fs");
const acorn = require("internal/deps/acorn/acorn/dist/acorn");
const ownId = n => n && n.type === "Identifier" ? n.name : null;
function names([path, source]) {
  let tree;
  try { tree = acorn.parse(source, {ecmaVersion:"latest", sourceType:"module"}); }
  catch { try { tree = acorn.parse(source, {ecmaVersion:"latest", sourceType:"script"}); } catch { return []; } }
  const out = new Set();
  const add = n => { if (n && /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(n)) out.add(n); };
  const esm = path.endsWith(".mjs") || tree.body.some(s => /^(Export|Import)/.test(s.type));
  const shadowsCommonJS = tree.body.some(s => {
    const ids = s.type === "VariableDeclaration" ? s.declarations.map(d => ownId(d.id)) : [ownId(s.id)];
    return ids.some(id => id === "exports" || id === "module");
  });
  const isExports = n => n && n.type === "MemberExpression" && !n.computed
    && ownId(n.object) === "module" && ownId(n.property) === "exports";
  for (const stmt of tree.body) {
    if (stmt.type === "ExportNamedDeclaration") {
      const d = stmt.declaration;
      if (d?.type === "VariableDeclaration") for (const v of d.declarations) add(ownId(v.id));
      else if (d) add(ownId(d.id));
      for (const spec of stmt.specifiers || []) add(ownId(spec.exported));
    } else if (stmt.type === "ExportDefaultDeclaration") {
      add("default");
    } else if (stmt.type === "ExportAllDeclaration" && stmt.exported) {
      add(ownId(stmt.exported));
    } else if (!esm && !shadowsCommonJS && stmt.type === "ExpressionStatement") {
      const a = stmt.expression;
      if (a.type !== "AssignmentExpression" || a.operator !== "=") continue;
      const member = a.left;
      if (member.type !== "MemberExpression" || member.computed) continue;
      if (ownId(member.object) === "exports" || isExports(member.object)) add(ownId(member.property));
      else if (isExports(member) && a.right.type === "ObjectExpression") {
        for (const p of a.right.properties) if (p.type === "Property" && !p.computed) add(ownId(p.key));
      } else if (isExports(member)) out.add("module.exports");
    }
  }
  return Array.from(out).sort();
}
const sources = JSON.parse(fs.readFileSync(0, "utf8"));
console.log(JSON.stringify(sources.map(names)));
"""


def _node_names(sources):
    node = shutil.which("node")
    if not node or not sources:
        return {}
    paths = list(sources)
    try:
        parsed = subprocess.run([node, "--expose-internals", "-e", NODE_PARSE], cwd="/",
                                input=canonical([[p, sources[p]] for p in paths]), capture_output=True,
                                timeout=12, env={"LANG": "C"})
        if parsed.returncode:
            return {}
        names = json.loads(parsed.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return {}
    return dict(zip(paths, names, strict=True))


def _go_names(sources):
    go = shutil.which("go")
    helper = Path(__file__).resolve().with_name("go_symbols.go")
    if not go or not helper.is_file() or not sources:
        return {}
    try:
        # Build only our bundled parser in its own directory, with no user GOENV,
        # project go.mod/go.work, dependency downloads, cgo or toolchain switching.
        with tempfile.TemporaryDirectory(prefix="polyflow-go-symbols-") as scratch:
            env = {"HOME": scratch, "TMPDIR": scratch, "GOTMPDIR": scratch,
                   "GOCACHE": str(Path(scratch)/"cache"), "GOENV": "off", "GOWORK": "off",
                   "GO111MODULE": "off", "GOPROXY": "off", "GOSUMDB": "off",
                   "GOTOOLCHAIN": "local", "GOTELEMETRY": "off", "CGO_ENABLED": "0",
                   "GOMAXPROCS": "2", "PATH": str(Path(go).resolve().parent) + ":/usr/bin:/bin"}
            parsed = subprocess.run([go, "run", "-p=2", "-trimpath", str(helper)], cwd=scratch,
                                    env=env, input=canonical(sources), capture_output=True, timeout=60)
        if parsed.returncode:
            return {}
        return json.loads(parsed.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def _base_files(repo, base, requested):
    """Select only small, regular, tracked blobs; do not open working tree paths."""
    small = []
    total = 0
    for row in git(repo, "ls-tree", "-rlz", base).stdout.split(b"\0"):
        if not row:
            continue
        meta, raw = row.split(b"\t", 1)
        path = raw.decode("utf-8", errors="surrogateescape")
        if path not in requested:
            continue
        mode, kind, _, size = meta.split()
        if mode not in (b"100644", b"100755") or kind != b"blob" or not size.isdigit():
            continue
        size = int(size)
        if size <= MAX_FILE_BYTES and total + size <= MAX_TOTAL_BYTES and len(small) < MAX_FILES:
            small.append(path)
            total += size
    return small


def public_index(repo, base, plan):
    """Return bounded, baseline-specific target IDs. Android module entries are scope evidence only."""
    if (not isinstance(base, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", base)
            or plan.get("base_commit", base) != base):
        raise WorkflowError("术语目标索引需绑定到同一基线提交。")
    kind = plan.get("kind")
    if kind not in {"python", "node", "go", "android"}:
        return []
    allowed = set(plan.get("production_files", [])) - set(plan.get("test_files", []))
    candidates = set()
    for path in allowed:
        if not _eligible(path):
            continue
        suffix = PurePosixPath(path).suffix
        if ((kind == "python" and suffix == ".py") or (kind == "node" and suffix in {".js", ".mjs", ".cjs"})
                or (kind == "go" and suffix == ".go" and not path.endswith("_test.go"))
                or (kind == "android" and re.search(r"(?:^|/)res/layout(?:-[\w-]+)?/[a-z][a-z0-9_]*\.xml$", path))):
            candidates.add(path)
    verified = _base_files(repo, base, candidates) if candidates else []
    names = {}
    if kind == "android":
        names = {p: ["R.layout." + PurePosixPath(p).stem] for p in verified}
    else:
        sources = {}
        for path, (body, _) in blobs(repo, base, verified).items():
            try:
                sources[path] = body.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
        if kind == "go":
            names = _go_names(sources)
        elif kind == "node":
            names = _node_names(sources)
        else:
            names = {p: _python_names(p, text) for p, text in sources.items()}
    if kind == "android" and not names:
        modules = set(plan.get("modules", []))
        evidence = {p for p in plan.get("evidence", []) if _eligible(p)
                    and PurePosixPath(p).name in {"build.gradle", "build.gradle.kts"}
                    and str(PurePosixPath(p).parent) in modules}
        for path in _base_files(repo, base, evidence):
            folder = str(PurePosixPath(path).parent)
            if folder != "." or len(modules) == 1:
                names[path] = ["Gradle module directory " + folder]
    rows = []
    for path in sorted(names):
        for symbol in sorted(set(names[path])):
            if len(symbol) > 240:
                continue
            identifier = kind + ":" + sha(canonical([base, path, symbol]))[:24]
            rows.append({"id": identifier, "path": path, "symbol": symbol})
            if len(rows) == MAX_SYMBOLS:
                return rows
    return rows


def validate_bindings(bindings, index, docs):
    """Check provenance and types, without treating reference validity as proof of semantic judgment."""
    if not isinstance(bindings, list) or len(bindings) > 60:
        raise WorkflowError("项目术语绑定数量无效。")
    targets = {row["id"] for row in index}
    known = {segment["id"] for doc in docs for segment in doc["segments"]}
    pairs = set()
    for row in bindings:
        if not isinstance(row, dict) or set(row) != {"term", "target_id", "reason", "refs"}:
            raise WorkflowError("术语绑定字段无效。")
        for field, limit in [("term", 200), ("target_id", 160), ("reason", 1500)]:
            value = row[field]
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise WorkflowError("术语绑定须提供非空的术语、目标和理由。")
        target = row["target_id"]
        if target not in targets:
            raise WorkflowError("术语绑定目标不在本次公开符号索引中。")
        refs = row["refs"]
        if (not isinstance(refs, list) or not 1 <= len(refs) <= 80
                or any(not isinstance(ref, str) or ref not in known for ref in refs)
                or len(refs) != len(set(refs))):
            raise WorkflowError("术语绑定引用了无效或重复的需求来源。")
        pair = (row["term"].strip(), target)
        if pair in pairs:
            raise WorkflowError("同一术语与目标重复绑定。")
        pairs.add(pair)
    return bindings
