"""Extract a bounded, source-backed JVM type closure. Only test inputs, never patch files."""
from collections import defaultdict
from pathlib import PurePosixPath
import re

from android_scope import require
from archive_job import COMMIT
from common import WorkflowError, blobs, git, safe_path, sha


_DECL = re.compile(r"(?m)^[ \t]*(?:(?:public|internal|private|protected)[ \t]+)?"
                   r"(data\s+class|sealed\s+interface|enum\s+class|object)\s+([A-Za-z_]\w*)\b")
_IMPORT = re.compile(r"(?m)^[ \t]*import[ \t]+([\w.]+)(?:[ \t]+as[ \t]+(\w+))?[ \t]*\r?$")
_PACKAGE = re.compile(r"(?m)^[ \t]*package[ \t]+([\w.]+)[ \t]*\r?$")
_TOKEN = re.compile(r'//[^\n]*|/\*|""".*?"""|"(?:\\.|[^"\\])*"|'
                    r"'(?:\\.|[^'\\])*'|[(){}\[\]]", re.S)
_COMMENT = re.compile(r"/\*|\*/")
_RESOURCE = re.compile(r"(?m)^[ \t]*@DrawableRes\b")
_MEMBER = re.compile(r"\b(?:val|var|class|interface|object|init|companion|fun|typealias)\b")


def _scan(text):
    """Mask comments and literals while preserving offsets into the original text."""
    chars, stack, closes = list(text), [], {}
    end = 0
    while (m := _TOKEN.search(text, end)):
        end = m.end()
        token = m[0]
        if token in ("(", "[", "{"):
            stack.append((token, m.start()))
        elif token in (")", "]", "}"):
            require(stack and stack[-1][0] == {")": "(", "]": "[", "}": "{"}[token],
                    "Kotlin 声明边界不明确。")
            closes[stack.pop()[1]] = m.start()
        else:
            if token == "/*":
                depth = 1
                for marker in _COMMENT.finditer(text, end):
                    depth += 1 if marker[0] == "/*" else -1
                    if depth == 0:
                        end = marker.end()
                        break
                require(depth == 0, "Kotlin 注释未闭合。")
            chars[m.start():end] = re.sub(r"[^\r\n]", " ", text[m.start():end])
    require(not stack, "Kotlin 声明未闭合。")
    return "".join(chars), closes


def _object_end(code, ends, first, last):
    """Only remove a trailing group of resource methods, never other members."""
    markers = list(_RESOURCE.finditer(code, first, last))
    for i, marker in enumerate(markers):
        following = markers[i + 1].start() if i + 1 < len(markers) else last
        block = code[marker.start():following]
        members = [m[0] for m in _MEMBER.finditer(code, marker.start(), following)
                   if not any(first < a < m.start() < b for a, b in ends.items())]
        require(members == ["fun"]
                and re.match(r"\s*@DrawableRes\s+(?:(?:public|private|internal)\s+)?fun\s+", block)
                and re.search(r"\bR\.\w+\.", block),
                "无法确认 Android 资源方法位于工具对象末尾。")
    return markers[0].start() if markers else last


def _declarations(text, code, ends):
    types = {}
    for m in _DECL.finditer(code):
        if any(a < m.start() < b for a, b in ends.items()):
            continue
        kind, name = m[1], m[2]
        require(name not in types, "Kotlin 同名类型不唯一。")
        start = m.end()
        if kind.startswith("data"):
            head = re.match(r"\s*\(", code[start:])
            if not head:
                continue
            start = ends[start + head.end() - 1] + 1
        opening = re.match(r"\s*\{", code[start:])
        if not opening:
            if kind.startswith("data") and not re.match(r"\s*:", code[start:]):
                types[name] = text[m.start():start]
            continue
        first = start + opening.end() - 1
        last = ends[first]
        stop = _object_end(code, ends, first, last) if kind == "object" else last
        types[name] = text[m.start():stop] + text[last]
    return types


def _index(repo, base, roots):
    require(isinstance(base, str) and COMMIT.fullmatch(base) and roots and all(
        re.search(r"(?:^|/)src/main/(?:java|kotlin)$", root) for root in roots), "仅支持原基线主源码根。")
    paths = git(repo, "ls-tree", "-rz", "--name-only", base, "--", *roots).stdout.decode().split("\0")
    locations = defaultdict(list)
    owners = {}
    for path in paths:
        if path.endswith(".kt"):
            matches = [root for root in roots if path.startswith(root + "/")]
            require(len(matches) == 1, "模块源码根重叠或无法定位。")
            owners[path] = roots[matches[0]]
            locations[PurePosixPath(path).stem].append(path)
    return owners, locations


def project_state(repo, base, state_path, state_name, consumer_roots, library_roots):
    """Return actual Kotlin declarations by original path, plus the full source digests."""
    consumer, library, origins = {}, {}, {}
    roots = {safe_path(r): consumer for r in consumer_roots}
    libraries = {safe_path(r): library for r in library_roots}
    require(not set(roots).intersection(libraries), "模块源码根重叠。")
    owners, locations = _index(repo, base, {**roots, **libraries})
    require(owners.get(state_path) is consumer, "状态文件不在调用方主源码目录中。")
    pending, selected, parsed = [(state_path, state_name, None)], defaultdict(set), {}
    while pending:
        path, target, pkg = pending.pop()
        if path not in parsed:
            require(len(parsed) < 16, "状态依赖文件超过投影上限。")
            body, executable = blobs(repo, base, [path])[path]
            require(not executable and len(body) <= 180000, "状态依赖文件无效或过大。")
            origins[path] = sha(body)
            try:
                text = body.decode("utf-8")
            except UnicodeDecodeError:
                raise WorkflowError("状态依赖源码必须为 UTF-8。") from None
            code, ends = _scan(text)
            header = _PACKAGE.search(code)
            require(header, "状态依赖缺少明确 Kotlin 包名。")
            types = _declarations(text, code, ends)
            imports = list(_IMPORT.finditer(code))
            parsed[path] = (text, header, types, imports)
        text, header, types, imports = parsed[path]
        require(pkg in (None, header[1]) and target in types, f"无法确认 Kotlin 类型 {target} 的真实声明。")
        if target in selected[path]:
            continue
        selected[path].add(target)
        declaration = _scan(types[target])[0]
        if pkg is None:
            require(_DECL.match(declaration)[1].startswith("data"), "入口状态必须是源码中的 data class。")
        used = set(re.findall(r"\b\w+\b", declaration))
        for name in types.keys() & used:
            if name not in selected[path]:
                pending.append((path, name, header[1]))
        for m in imports:
            module, _, name = m[1].rpartition(".")
            if (m[2] or name) not in used or m[1].startswith(("java.", "kotlin.")):
                continue
            paths = locations[name]
            require(len(paths) == 1, f"无法在指定模块中唯一定位导入 {m[1]}。")
            source = paths[0]
            require(owners[path] is consumer or owners[source] is library, "共享模块不能反向依赖调用方。")
            pending.append((source, name, module))
    for path, (text, header, types, imports) in parsed.items():
        body = "\n\n".join(source for name, source in types.items() if name in selected[path])
        used = set(re.findall(r"\b\w+\b", _scan(body)[0]))
        lines = [text[header.start():header.end()]]
        lines += [text[m.start():m.end()] for m in imports if (m[2] or m[1].split(".")[-1]) in used]
        owners[path][path] = "\n".join(lines) + "\n\n" + body + "\n"
    return library, consumer, origins
