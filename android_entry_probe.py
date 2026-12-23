"""Compile verbatim call sites and existing state transformations outside Android."""
import re

from android_entry_types import _scan
from android_slice import _require


def bridge(site, page):
    call = site["row_call"]
    _require(page.count(call) == 1, "插桩调用与实际页面不一致。")
    state, name = site["state"], site["state_name"]
    def capture(function, expression):
        return f"""internal fun {function}({state}: {name}): String? {{
    val {site['callback']}: () -> Unit = {{}}
    fun {site['row']}(
{site['params']}    ): String? = {expression}
    return {call.lstrip()}
}}
"""
    return (f"package {site['package']}\n\n"
            + capture("captureArgument", site["arg"]) + "\n"
            + capture("captureText", site["render"]) + "\n"
            + f"internal fun captureRowText({site['label']}: String, {site['arg']}: String?): String = {site['render']}\n"
            + f"internal fun captureUpdate(it: {name}, {site['incoming']}: List<String>): {name} = {site['update']}\n")


def break_lookup(source, function):
    # Limit the mutation to the body of a unique, top-level nullable selector.
    code, ends = _scan(source)
    patterns = list(re.finditer(
        rf"(?m)^(?:public[ \t]+)?fun[ \t]+(?:<[^>\n]+>[ \t]+)?{re.escape(function)}[ \t]*\(", code))
    error = "无法在共享函数建立可验证的空结果对照。"
    _require(len(patterns) == 1, error)
    params_end = ends[patterns[0].end() - 1] + 1
    declaration = re.match(r"[ \t]*:[ \t]*[A-Za-z_]\w*\?[ \t\n]*([={])", code[params_end:])
    _require(declaration is not None, error)
    start = params_end + declaration.end()
    if declaration[1] == "{":
        return source[:start] + "\n    return null\n" + source[ends[start-1]:]
    # Braced branches can span lines. Stop at the next top-level declaration;
    # the selectors accepted here live in ordinary Kotlin files, without scripts.
    token = re.search(r"\S", code[start:])
    _require(token is not None, error)
    first = start + token.start()
    boundary = re.compile(r"(?m)^[ \t]*(?:@|(?:(?:public|private|internal|inline|data|enum|sealed|open|abstract|annotation|value|const)[ \t]+)*"
                          r"(?:fun|val|var|class|interface|object|typealias)\b)")
    end = next((m.start() for m in boundary.finditer(code, first + 1)
                if not any(opener < m.start() < closer for opener, closer in ends.items())), len(code))
    _require(not any(character == ";" and not any(opener < pos < closer for opener, closer in ends.items())
                     for pos, character in enumerate(code[first:end], first)), error)
    end = start + len(source[start:end].rstrip())
    return source[:start] + " null" + source[end:]
