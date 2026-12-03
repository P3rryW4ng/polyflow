"""Select production source bodies for a single Android launcher navigation change."""
from collections import defaultdict
from pathlib import PurePosixPath
import re
import xml.etree.ElementTree as ET


ANDROID = "{http://schemas.android.com/apk/res/android}"
HOME = re.compile(r"主页面|主界面|首页面?|主页|主屏幕|\b(?:home|main|launcher)\s+(?:screen|page|activity)\b", re.I)
TITLE = r"[「“\"]?[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff -]{0,32}?[」”\"]?"
ZH_HOME = r"(?:首页面?|主页面?|主界面|主屏幕)"
ZH_REQUEST = re.compile(
    rf"(?:请)?(?:(?:在|为|给|向)?{ZH_HOME}(?:导航栏|导航)?(?:中|内|上)?\s*)?"
    rf"(?:新增|添加|增加|加入|加上?)(?:一个)?(?:新的?)?\s*(?P<title>{TITLE})\s*"
    rf"(?:Tab|页签|选项卡|标签页)(?:到{ZH_HOME})?", re.I)
EN_REQUEST = re.compile(
    r"(?:please )?add (?:a |an )?(?:new )?(?P<title>[a-z][a-z0-9 -]{0,32}?) tab"
    r"(?: (?:to|on) (?:the )?(?:home|main) (?:screen|page))?", re.I)
DECL = re.compile(r"\b(?:class|interface|object|enum)\s+([A-Za-z_]\w*)")
TOP_FUN = re.compile(r"^(?:@[A-Za-z_.]+[ \t]+)*(?:(?:private|internal|public|inline|suspend|operator|tailrec|infix)\s+)*fun\s+([A-Za-z_]\w*)", re.M)
PACKAGE = re.compile(r"\bpackage\s+([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")
TOKEN = re.compile(r"[A-Za-z_]\w*", re.ASCII)
LITERALS = re.compile(r'""".*?"""|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/|//[^\n]*', re.S)


def ui_evidence(originals, eligible):
    layouts = [p for p in eligible if p.endswith(".xml")]
    compose = []
    for path in eligible:
        if path.endswith(".kt"):
            source = LITERALS.sub(" ", originals[path][0].decode())
            if (re.search(r"^\s*import\s+androidx\.(?:compose|activity\.compose)\.", source, re.M)
                    and re.search(r"@(?:androidx\.compose\.runtime\.)?Composable\b|\bsetContent\s*[({]", source)):
                compose.append(path)
    return {"xml_layouts": layouts, "compose_sources": compose}


def navigation_request(request):
    # Positive, single-action grammar: a named secondary host or extra action keeps full context.
    text = request.strip().rstrip("。.!！")
    match = ZH_REQUEST.fullmatch(text) or EN_REQUEST.fullmatch(text)
    if not match:
        return False
    title = match["title"]
    return not re.search(r"以及|同时|并且|并|中的|里的|界面|页面|详情|\b(?:and|from|in|on|for|within|to)\b", title, re.I)


def navigation_evidence(body):
    if re.search(r"页签|选项卡|标签页|导航", body):
        return True
    # Split XML ids and camel-case code symbols. "mutableStateOf" does not contain a tab token.
    for token in TOKEN.findall(body):
        words = re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+", token)
        if any(word.lower() in {"tab", "tabs", "navigation", "nav", "pager"} for word in words):
            return True
    return False


def _launcher(originals, directory):
    main = directory + "/src/main/AndroidManifest.xml"
    if main not in originals or directory + "/src/debug/AndroidManifest.xml" in originals:
        return None
    xml = ET.fromstring(originals[main][0])
    package = xml.get("package")
    if not package:
        for suffix in ("/build.gradle", "/build.gradle.kts"):
            if directory + suffix in originals:
                found = re.search(rb"""\bnamespace\s*(?:=\s*)?["']([\w.]+)["']""", originals[directory + suffix][0])
                if found:
                    package = found[1].decode()
    targets = []
    for activity in xml.findall("./application/*"):
        if activity.tag not in ("activity", "activity-alias"):
            continue
        for intent in activity.findall("intent-filter"):
            if (any(e.get(ANDROID + "name") == "android.intent.action.MAIN" for e in intent.findall("action"))
                    and any(e.get(ANDROID + "name") == "android.intent.category.LAUNCHER" for e in intent.findall("category"))):
                if activity.get(ANDROID + "enabled", "true") != "true":
                    return None
                name = activity.get(ANDROID + ("name" if activity.tag == "activity" else "targetActivity"), "")
                if name.startswith(".") and package:
                    name = package + name
                elif "." not in name and package:
                    name = package + "." + name
                targets.append(name)
    if len(targets) == 1 and re.fullmatch(r"(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*", targets[0]):
        return main, targets[0]


def select_sources(originals, eligible, module_dirs, request, mode, specification=""):
    eligible = sorted(eligible)
    inventory = ui_evidence(originals, eligible)
    full = {"mode": "full", "ui_evidence": inventory, "reason": "使用已定位模块的全部获准生产文件。", "manifest": None,
            "entry": None, "edges": [], "production_files": eligible}
    if mode == "full":
        return {**full, "reason": "使用原有的完整模块投递。"}
    if len(module_dirs) != 1 or not navigation_request(request) or not any(inventory.values()):
        return full
    # The short request can be generic while the accepted specification names a different host.
    scope = HOME.sub("", specification)
    if re.search(r"(?:页(?:面)?|界面|屏幕|Screen|Activity|Fragment)\s*(?:中|内|上)?\s*(?:新增|添加|增加)"
                 r"|(?:在|添加到|加到|加入到|增加到|位于|放在|放到)[^，。；\s]{1,24}(?:页(?:面)?|屏幕|界面)"
                 r"|\b(?:to|on|in|within|under|for)\s+(?:[a-z0-9_-]+\s+){0,5}(?:screen|page|activity|fragment)\b",
                 scope, re.I):
        return full
    try:
        launcher = _launcher(originals, module_dirs[0])
    except ET.ParseError:
        launcher = None
    if not launcher:
        return {**full, "reason": "无法从静态清单唯一确认启动入口。"}
    manifest, target = launcher
    symbols, layouts = defaultdict(set), defaultdict(set)
    qualified, sources, xml_refs = defaultdict(set), {}, {}
    for path in eligible:
        name = PurePosixPath(path)
        if name.suffix == ".xml":
            layouts[name.stem].add(path)
            continue
        body = LITERALS.sub(" ", originals[path][0].decode())
        sources[path] = body
        declared = DECL.findall(body)
        pkg = PACKAGE.search(body)
        for symbol in declared:
            if pkg:
                qualified[pkg[1] + "." + symbol].add(path)
        for symbol in set(declared) | set(TOP_FUN.findall(body)):
            symbols[symbol].add(path)
    entries = qualified.get(target, set())
    if len(entries) != 1:
        return {**full, "reason": "启动组件源码缺失或有多个版本。"}
    entry, = entries
    pending, reached, edges = [entry], {entry}, [{"from": manifest, "to": entry}]
    while pending:
        path = pending.pop()
        if path in sources:
            body = sources[path]
            if re.search(r"\b(?:getIdentifier|Class\.forName|R\.navigation)\b", body):
                return {**full, "reason": "启动链包含动态引用或外部导航图，保留完整模块上下文。"}
            names = set(TOKEN.findall(body))
            resources = set(re.findall(r"\bR\.layout\.([a-z][\w]*)", body))
            for binding in re.findall(r"\b([A-Z]\w*)Binding\b", body):
                resources.add(re.sub(r"(?<!^)(?=[A-Z])", "_", binding).lower())
        else:
            try:
                root = ET.fromstring(originals[path][0])
            except ET.ParseError:
                return {**full, "reason": "入口引用的布局无法静态解析。"}
            # XML references can name custom views, fragments, and included layouts.
            body = " ".join([token for node in root.iter() for token in (node.tag, *node.attrib.values())])
            if re.search(r"@(?:navigation|menu)/|\bNavHostFragment\b", body):
                return {**full, "reason": "布局通过导航图、菜单或宿主 Fragment 分派目标，保留完整模块上下文。"}
            xml_refs[path] = body
            names = {token for token in TOKEN.findall(body) if token[:1].isupper()}
            resources = set(re.findall(r"@layout/([a-z][\w]*)", body))
        next_paths = set()
        for symbol in names & symbols.keys():
            if len(symbols[symbol]) > 1:
                return {**full, "reason": "启动链引用的名称对应多个源码文件。"}
            next_paths.update(symbols[symbol])
        for resource in resources:
            next_paths.update(layouts[resource])
        for dest in sorted(next_paths - reached):
            reached.add(dest)
            pending.append(dest)
            edges.append({"from": path, "to": dest})
    if len(reached) == len(eligible):
        return {**full, "reason": "启动入口已引用模块的全部生产文件。"}
    if not HOME.search(request):
        widgets = re.compile(r"\b(?:TabLayout|TabHost|TabRow|ScrollableTabRow|PrimaryTabRow|SecondaryTabRow|"
                             r"PrimaryScrollableTabRow|SecondaryScrollableTabRow|NavigationBar|NavHost|"
                             r"BottomNavigationView|ViewPager2?)\b")
        for path in set(eligible) - reached:
            if path in sources:
                candidate = sources[path]
            else:
                try:
                    root = ET.fromstring(originals[path][0])
                except ET.ParseError:
                    return full
                candidate = " ".join(node.tag for node in root.iter())
            if widgets.search(candidate):
                return {**full, "reason": "其他界面也有导航宿主，需求未指定首页。"}
    if not any(navigation_evidence(sources.get(p, xml_refs.get(p, ""))) for p in reached):
        return {**full, "reason": "启动链中未找到可确认的导航标识。"}
    return {"mode": "entry", "ui_evidence": inventory, "reason": "清单中唯一的启动组件及其源码、布局引用可定位导航。",
            "manifest": manifest, "entry": entry, "edges": edges, "production_files": sorted(reached)}
