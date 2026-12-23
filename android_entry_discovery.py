"""Narrow, fail-closed discovery of a Compose string argument from an approved batch."""
from pathlib import PurePosixPath
import re

from android_entry_types import _scan
from android_slice import _package, _require
from common import blobs, git, sha, text_files

NAME = r"[A-Za-z_][A-Za-z_0-9]*"
ROW = re.compile(
    rf"(?m)^(?P<pad> +)(?P<row>{NAME})\(\n"
    rf" +(?P<label>{NAME}) = (?P<state>{NAME})\.(?P<key>{NAME}),\n"
    rf" +(?P<arg>{NAME}) = (?P<expr>(?P=state)\.(?P<value>{NAME})\.takeIf "
    rf"\{{ (?P=state)\.(?P<actual>{NAME}) == (?P=state)\.(?P=key) \}}),\n"
    rf" +(?P<action>{NAME}) = (?P<callback>{NAME}),\n(?P=pad)\)$")


def _roots(project, kind):
    return [p for p in project["sources"].get(kind, [])
            if p in [f"{project['directory']}/src/{kind}/{lang}" for lang in ("java", "kotlin")]]


def _one(pattern, source):
    matches = list(re.finditer(pattern, source, re.M))
    return matches[0] if len(matches) == 1 else None


def _line(text, pos):
    return text.count("\n", 0, pos) + 1


def _state_source(model, ends, symbol, flow, state):
    """Identify the single backing field of the flow collected by this screen."""
    owner = _one(rf"^(?:internal )?class {symbol}\b([^{{}}]*)\{{", model)
    if not owner or re.search(r"\b(?:class|object|interface|fun)\b", owner[1]):
        return
    start = owner.end() - 1
    stop = ends[start]

    def member(pattern):
        hits = [m for m in re.compile(pattern, re.M).finditer(model, start, stop)
                if not any(start < a < m.start() < b for a, b in ends.items())]
        return hits[0] if len(hits) == 1 else None

    exposed = member(rf"^ +val {flow}: StateFlow<{state}> = ({NAME})\.asStateFlow\(\) *$")
    if not exposed:
        return
    source = exposed[1]
    if not member(rf"^ +private val {source} = MutableStateFlow\({state}\(\)\) *$"):
        return
    # A shadowing local or parameter makes the receiver ambiguous.
    if not _one(rf"\b(?:val|var) +{source}\b|\b{source}\s*:", model[start:stop]):
        return
    return source, start, stop


def _success_update(model, ends, start, stop, update):
    """A branch name elsewhere in the method cannot prove this update ran on success."""
    branch = _one(r"^ +is Result\.Success -> \{", model[start:stop])
    if not branch:
        return False
    opening = start + branch.end() - 1
    closing = ends[opening]
    if not opening < update.start() < update.end() <= closing < stop:
        return False
    # Both statements must be directly in the success block. In a nested
    # lambda the same identifier could instead refer to a shadowing parameter.
    incoming = update[3]
    declaration = _one(rf"^ +val {incoming} = ", model[opening:closing])
    if not declaration or incoming == "it":
        return False
    assigned = opening + declaration.start()
    return assigned < update.start() and not any(
        opening < a and (a < assigned < b or a < update.start() < b) for a, b in ends.items())


def _chain(screen, model, symbol, match):
    original_screen, original_model = screen, model
    screen, _ = _scan(screen)
    model, ends = _scan(model)
    if screen[match.start():match.end()] != match[0]:
        return
    parts = match.groupdict()
    row, state, arg = (parts[k] for k in ("row","state","arg"))
    # The whole named call, host and receiver must be present in the same file.
    functions = list(re.finditer(rf"^@Composable\n(?:private )?fun ({NAME})\(\n", screen, re.M))
    hosts = [fn for fn in functions if fn.start() < match.start()]
    if not hosts or "\n}" in screen[hosts[-1].end():match.start()]:
        return
    host = hosts[-1][1]
    header = screen[hosts[-1].end():match.start()].partition("\n) {")[0]
    typed = _one(rf"^ +{state}: ({NAME}),$", header)
    root = _one(rf"^@Composable\nfun ({NAME})\(\n([^{{}}]*?)^ +({NAME}): {symbol} = hiltViewModel\(\),\n\) \{{", screen)
    target = _one(rf"^@Composable\nprivate fun {row}\(\n( +{parts['label']}: String,\n +{arg}: String\?,\n +{parts['action']}: \(\) -> Unit,\n)\) \{{", screen)
    if not (typed and root and target):
        return
    state_type = typed[1]
    body = screen[root.end():].partition("\n}")[0]
    flow = _one(rf"^ +val {state} by {root[3]}\.({NAME})\.collectAsStateWithLifecycle\(\)$", body)
    passes = _one(rf"^ +{host}\(\n +{state} = {state},$", body)
    sink = _one(rf"^ +text = (if \({arg} != null\) [^\n]+),$", screen[target.end():].partition("\n}")[0])
    if not (flow and passes and sink and flow.start() < passes.start()
            and _one(rf"^data class {state_type}\(", model)
            and _package(screen) == _package(model) and screen.count(match["expr"]) == 1):
        return
    if (re.search(rf"\b(?:val|var) {state}\b|\b{state}\s*->", screen[hosts[-1].end():match.start()])
            or re.search(rf"\b(?:val|var) {state}\b|\b{state}\s*->", body[flow.end():passes.start()])):
        return
    source = _state_source(model, ends, symbol, flow[1], state_type)
    if not source:
        return
    receiver, owner, stop = source
    # Bind the one-field success update to the actual state collected above.
    updates = []
    pattern = re.compile(rf"^ +{receiver}\.update \{{ (it\.copy\(({NAME}) = ({NAME})\)) \}}$", re.M)
    for found in pattern.finditer(model, owner, stop):
        if _one(rf"^ +val {found[2]}: List<String> = .+", model):
            updates.append(found)
    if len(updates) != 1:
        return
    update = updates[0]
    method = list(re.finditer(r"^    (?:private )?fun .+", model[:update.start()], re.M))
    if not method or method[-1].start() <= owner or any(
            owner < a < method[-1].start() < b for a, b in ends.items()):
        return
    end = model.find("\n    }", update.end())
    if end < 0 or end - method[-1].start() > 2500:
        return
    if not _success_update(model, ends, method[-1].start(), end+6, update):
        return
    # Use original byte-for-byte excerpts, not the comment/literal-masked text.
    context = original_model[method[-1].start():end+6]
    render = original_screen[target.end()+sink.start(1):target.end()+sink.end(1)]
    return dict(parts, entry=root[1], host=host, package=_package(model), state_name=state_type,
                row_call=match[0], params=target[1], render=render, line=_line(screen,match.start("expr")),
                assignment=flow[0].strip(), pass_state=passes[0].strip(),
                update=update[1], field=update[2], incoming=update[3], update_context=context,
                update_line=_line(model, update.start()), render_line=_line(screen,target.end()+sink.start()))


def discover(repo, frozen, pin):
    pending = {r["id"] for r in frozen["prior_plan"]["coverage"] if r["category"] == "integration"}
    criteria = {r["id"]: r["check"] for r in frozen["contract"]["acceptance"] if r["id"] in pending}
    _require(len(criteria) == len(pending) == pin["integration_count"], "原批次的待集成范围不完整。")
    symbols = {}
    for key, check in criteria.items():
        for symbol in re.findall(NAME + r"ViewModel(?![a-zA-Z_0-9])", check):
            symbols.setdefault(symbol, set()).add(key)
    base, library = pin["base_commit"], pin["module"]
    projects = {r["path"]:r for r in frozen["model"]["projects"]}
    _require(library in projects and _roots(projects[library], "main"),
             "Gradle 模型缺少已验收的共享模块或其主源码目录。")
    tree = set(git(repo, "ls-tree", "-rz", "--name-only", base).stdout.decode().split("\0"))
    candidates, inspected = [], []
    for module, project in projects.items():
        if module == library or library not in project["dependencies"] or not project["android"]:
            continue
        build = project["directory"] + "/build.gradle.kts"
        roots = _roots(project, "main")
        paths = sorted(p for p in tree if p.endswith("ViewModel.kt") and
                       any(p.startswith(root+"/") for root in roots) and PurePosixPath(p).stem in symbols)
        if not paths or build not in tree:
            continue
        pairs = [(path, path.removesuffix("ViewModel.kt")+"Screen.kt") for path in paths]
        pairs = [(path,page) for path,page in pairs if page in tree]
        names = [build, *(p for pair in pairs for p in pair)]
        _require(len(names) <= 33, "需缩小单模块页面匹配范围。")
        data = blobs(repo, base, names)
        build_text = text_files(data,[build])[build]
        dep = _one(rf'^ +(?:api|implementation)\(project\("{re.escape(library)}"\)\)$', build_text)
        if not dep or "project(" not in _scan(build_text)[0][dep.start():dep.end()]:
            continue
        for path, page in pairs:
            model, screen = text_files(data, [path])[path], text_files(data, [page])[page]
            symbol = PurePosixPath(path).stem
            inspected.append(dict(module=module, symbol=symbol, state_path=path, screen=page))
            if data[page][1] or len(symbols[symbol]) != 1:
                continue
            for match in ROW.finditer(screen):
                chain = _chain(screen, model, symbol, match)
                if chain and _roots(project, "test"):
                    candidates.append(dict(chain, **inspected[-1], focus_id=next(iter(symbols[symbol])),
                        build=build, dependency=dep[0].strip(), originals={p:sha(data[p][0]) for p in (build,path,page)},
                        consumer_roots=roots, test_root=_roots(project, "test")[0],
                        library_roots=_roots(projects[library], "main")))
    _require(0 < len(candidates) <= 8, "没有可唯一追踪的跨模块页面参数和状态更新，或候选超限。停止自动修改。")
    return dict(criteria=criteria, inspected=inspected, candidates=candidates)
