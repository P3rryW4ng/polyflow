"""Read bounded local requirements with verifiable line, page and cell references."""
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import selectors
import shutil
import stat
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib


class IntakeError(ValueError):
    pass


MAX_FILE = 8 * 1024 * 1024
MAX_TEXT = 150_000
MAX_SEGMENTS = 5_000
MAX_PAGES = 100
MAX_ENTRIES = 1_024
MAX_PART = 4 * 1024 * 1024
MAX_EXPANDED = 24 * 1024 * 1024
WORKBOOK = "xl/workbook.xml"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_STRICT_REL = "http://purl.oclc.org/ooxml/officeDocument/relationships"
SHEET_NAMESPACES = {
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "http://purl.oclc.org/ooxml/spreadsheetml/main",
}
KINDS = {".md", ".markdown", ".txt", ".pdf", ".xlsx"}


def _file(path, root):
    if not all(hasattr(os, attr) for attr in ("O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK")):
        raise IntakeError("此版文件读取需要支持 POSIX 安全目录打开方式的系统。")
    root = Path(root).resolve(strict=True)
    supplied = Path(path)
    if supplied.is_absolute():
        try:
            supplied = supplied.relative_to(root)
        except ValueError:
            raise IntakeError("文件位于授权输入目录之外。") from None
    if not supplied.parts or ".." in supplied.parts:
        raise IntakeError("文件路径必须位于授权输入目录内。")
    if supplied.suffix.lower() not in KINDS:
        raise IntakeError("不支持该文件类型。可读取 Markdown、UTF-8 文本、PDF 和 XLSX。")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(root, flags | os.O_DIRECTORY)
    try:
        for part in supplied.parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(supplied.name, flags | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                raise IntakeError("需提供不超过 8 MiB 的普通文件。")
            raw = stream.read(MAX_FILE + 1)
    finally:
        os.close(parent)
    if not raw or len(raw) > MAX_FILE:
        raise IntakeError("文件为空或超过 8 MiB。")
    return supplied.name, raw


def _poppler(command, args, data, limit):
    tool = shutil.which(command)
    if not tool:
        raise IntakeError("PDF 读取需要本机 Poppler 的 pdfinfo 和 pdftotext。")
    # Stdin is the exact hashed byte snapshot. Never reopen an untrusted pathname.
    with tempfile.TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        with subprocess.Popen([tool, *args], stdin=source, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env={**os.environ, "LC_ALL": "C"}) as proc:
            deadline = time.monotonic() + 15
            output, errors = bytearray(), bytearray()
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ, (output, limit))
                    selector.register(proc.stderr, selectors.EVENT_READ, (errors, 8192))
                    while selector.get_map():
                        wait = deadline - time.monotonic()
                        if wait <= 0 or not (ready := selector.select(wait)):
                            raise IntakeError("PDF 解析超时。")
                        for key, _ in ready:
                            buf, budget = key.data
                            chunk = os.read(key.fd, 16384)
                            if not chunk:
                                selector.unregister(key.fd)
                            elif len(buf) + len(chunk) > budget:
                                raise IntakeError("PDF 的文字或解析信息超过限额。")
                            else:
                                buf.extend(chunk)
                if proc.wait(timeout=max(0.001, deadline - time.monotonic())):
                    msg = "PDF 已加密，无法读取。" if b"password" in errors.lower() else "PDF 无法解析，文件可能损坏或受保护。"
                    raise IntakeError(msg)
            except subprocess.TimeoutExpired:
                raise IntakeError("PDF 解析超时。") from None
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    return output.decode("utf-8", errors="strict")


def _pdf(data, add):
    if b"%PDF-" not in data[:1024]:
        raise IntakeError("该文件没有有效的 PDF 标识。")
    info = _poppler("pdfinfo", ["-"], data, 32768)
    if re.search(r"^Encrypted:\s+yes\b", info, re.M | re.I):
        raise IntakeError("PDF 已加密，无法读取。")
    found = re.search(r"^Pages:\s+(\d+)\s*$", info, re.M)
    if not found or not 1 <= int(found[1]) <= MAX_PAGES:
        raise IntakeError(f"PDF 页数无效或超过 {MAX_PAGES} 页。")
    text = _poppler("pdftotext", ["-layout", "-enc", "UTF-8", "-", "-"], data, MAX_TEXT * 4)
    pages = text.removesuffix("\f").split("\f")
    if len(pages) != int(found[1]):
        raise IntakeError("PDF 分页解析不完整。")
    for page, body in enumerate(pages, 1):
        if not any(c.isalpha() for c in body):
            raise IntakeError(f"PDF 第 {page} 页没有可辨识的文本层，请提供可选择文字的版本或 OCR 文本。")
        for line, value in enumerate(body.splitlines(), 1):
            add(f"P{page}:L{line}", value)


def _check_zip(package):
    entries = package.infolist()
    if len(entries) > MAX_ENTRIES or sum(i.file_size for i in entries) > MAX_EXPANDED:
        raise IntakeError("工作簿的文件数或展开体积超过限额。")
    names = set()
    for item in entries:
        name = item.filename
        posix = PurePosixPath(name)
        if name in names or posix.is_absolute() or ".." in posix.parts or "\\" in name:
            raise IntakeError("工作簿内部路径无效或重复。")
        names.add(name)
        if item.flag_bits & 1:
            raise IntakeError("工作簿已加密。")
        if item.file_size > MAX_PART or (item.file_size > 256_000 and item.file_size > max(1, item.compress_size)*250):
            raise IntakeError("工作簿的单个部件或压缩比例超过限额。")
        if name.lower().endswith("vbaproject.bin"):
            raise IntakeError("请提供不含宏的 XLSX 工作簿。")


def _xml(package, name):
    try:
        data = package.read(name)
    except KeyError:
        raise IntakeError("工作簿缺失必需部件。") from None
    # OOXML UTF-8 and UTF-16 are both supported. A DTD is unnecessary here.
    if b"<!DOCTYPE" in data.replace(b"\0", b"").upper() or b"<!ENTITY" in data.replace(b"\0", b"").upper():
        raise IntakeError("工作簿 XML 含不支持的 DTD 或实体声明。")
    return ET.fromstring(data)


def _text_runs(node):
    if node is None:
        return ""
    runs = []
    for child in node:
        tag = child.tag.rpartition("}")[2]
        if tag == "t":
            runs.append(child.text or "")
        elif tag == "r":
            runs.append(child.findtext("{*}t", ""))
    return "".join(runs)


def _links(package):
    links = {}
    for node in _xml(package, "xl/_rels/workbook.xml.rels"):
        rid = node.get("Id")
        if not rid or rid in links:
            raise IntakeError("工作簿关系标识无效或重复。")
        target = node.get("Target", "")
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
        if node.get("TargetMode") == "External":
            links[rid] = ("external", "")
        else:
            if not path.startswith("xl/") or "\\" in path:
                raise IntakeError("工作簿内部引用指向了不支持的位置。")
            links[rid] = (node.get("Type", "").rsplit("/", 1)[-1], path)
    return links


def _value(cell, strings):
    kind = cell.get("t", "n")
    v = cell.find("{*}v")
    data = (v.text or "") if v is not None else None
    if kind == "inlineStr":
        return _text_runs(cell.find("{*}is"))
    if data is None:
        return None
    if kind == "s":
        if not data.isascii() or not data.isdigit() or int(data) >= len(strings):
            raise IntakeError("工作簿的共享字符串索引无效。")
        return strings[int(data)]
    if kind == "b":
        if data not in ("0", "1"):
            raise IntakeError("工作簿的布尔值无效。")
        return "TRUE" if data == "1" else "FALSE"
    if kind not in {"n", "d", "str", "e"}:
        raise IntakeError("工作簿使用了不支持的单元格类型。")
    return data


def _col_name(number):
    name = ""
    while number:
        number, digit = divmod(number - 1, 26)
        name = chr(65 + digit) + name
    return name


def _cells(sheet):
    last_row = 0
    for row in sheet.findall("{*}sheetData/{*}row"):
        number = int(row.get("r", last_row + 1))
        if not last_row < number <= 1048576:
            raise IntakeError("工作簿的行坐标无效。")
        last_row = number
        col = 0
        for cell in row.findall("{*}c"):
            address = cell.get("r", f"{_col_name(col + 1)}{number}")
            parsed = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
            if not parsed or int(parsed[2]) != number:
                raise IntakeError("工作簿的单元格坐标无效。")
            current = 0
            for char in parsed[1]:
                current = current * 26 + ord(char) - 64
            if not col < current <= 16384:
                raise IntakeError("工作簿的单元格坐标无效或重复。")
            col = current
            yield address, cell


def _xlsx(data, add, warnings):
    if data.startswith(bytes.fromhex("D0CF11E0")):
        raise IntakeError("工作簿可能已加密或为旧版 XLS，请提供普通 XLSX。")
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        _check_zip(package)
        content = _xml(package, "[Content_Types].xml")
        if any("macroenabled" in part.get("ContentType", "").lower() for part in content):
            raise IntakeError("请提供不含宏的 XLSX 工作簿。")
        workbook = _xml(package, WORKBOOK)
        if workbook.tag not in {"{" + ns + "}workbook" for ns in SHEET_NAMESPACES}:
            raise IntakeError("文件不是电子表格工作簿。")
        links = _links(package)
        strings, number_formats = [], ["0"]
        for kind, path in links.values():
            if kind == "sharedStrings":
                strings = [_text_runs(s) for s in _xml(package, path).findall("{*}si")]
            elif kind == "styles":
                styles = _xml(package, path).findall("{*}cellXfs/{*}xf")
                if styles:
                    number_formats = [style.get("numFmtId", "0") for style in styles]
        has_formula = False
        styled_number = False
        names = set()
        for entry in workbook.findall("{*}sheets/{*}sheet"):
            name = entry.get("name", "")
            if not name or len(name) > 31 or name.casefold() in names:
                raise IntakeError("工作表名称无效或重复。")
            names.add(name.casefold())
            state = entry.get("state", "visible")
            if state in ("hidden", "veryHidden"):
                warnings.append(f"工作表“{name}”的状态为 {state}；已读取其中的单元格。")
            elif state != "visible":
                raise IntakeError("工作表显示状态无效。")
            rid = entry.get("{" + NS_REL + "}id") or entry.get("{" + NS_STRICT_REL + "}id")
            kind, path = links.get(rid, ("", ""))
            if kind != "worksheet":
                raise IntakeError("工作簿含无法按单元格读取的工作表或外部引用。")
            sheet = _xml(package, path)
            if sheet.tag not in {"{" + ns + "}worksheet" for ns in SHEET_NAMESPACES}:
                raise IntakeError("工作表部件无效。")
            label = "'" + name.replace("'", "''") + "'!"
            for address, cell in _cells(sheet):
                value = _value(cell, strings)
                formula = cell.find("{*}f")
                if formula is not None:
                    has_formula = True
                    expression = ("=" + formula.text) if formula.text else "（此单元格未保存公式正文）"
                    if formula.get("si") is not None:
                        expression += f"（共享公式编号 {formula.get('si')}）"
                    cached = f"文件内缓存：{value}" if value else "缓存未知"
                    value = f"公式 {expression}；{cached}"
                elif cell.get("t", "n") == "n" and value is not None:
                    style = int(cell.get("s", "0"))
                    if not 0 <= style < len(number_formats):
                        raise IntakeError("工作簿的数字样式引用无效。")
                    styled_number |= number_formats[style] != "0"
                if value:
                    add(label + address, value)
        if has_formula:
            warnings.append("已保留公式和文件内缓存，未执行或重算公式。缓存可能过期。")
        if styled_number:
            warnings.append("数值按单元格存储值读取，显示格式（如日期或百分比）未展开。")


_ATX_HEADING = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*)|$)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _markdown(text, add):
    headings = {}
    chapter_line = None
    fence = None
    block = []
    start_line = 0

    def emit(lines, first, last):
        body = "".join(lines[:-1]) + lines[-1].rstrip("\r\n")
        add(f"L{first}", body, chapter_line=chapter_line,
            heading_path=list(headings.values()), start_line=first, end_line=last)

    def flush(last):
        if block:
            emit(block, start_line, last)
            block.clear()

    number = 0
    for number, raw in enumerate(text.splitlines(keepends=True), 1):
        line = raw.rstrip("\r\n")
        marker = _FENCE.fullmatch(line)
        if fence:
            block.append(raw)
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                flush(number)
                fence = None
            continue
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
            flush(number - 1)
            start_line = number
            fence = marker[1]
            block.append(raw)
            continue
        heading = _ATX_HEADING.fullmatch(line)
        if heading:
            flush(number - 1)
            level = len(heading[1])
            title = re.sub(r"(?:^|[ \t]+)#+[ \t]*$", "", (heading[2] or "")).strip()
            headings = {depth: name for depth, name in headings.items() if depth < level}
            headings[level] = title
            if level <= 2:
                chapter_line = number if level == 2 else None
            emit([raw], number, number)
        elif not line.strip():
            flush(number - 1)
        else:
            if not block:
                start_line = number
            block.append(raw)
    flush(number)


def read_requirement(path, allowed_root, *, markdown_sections=False):
    """Read one file beneath allowed_root. Relative paths start at allowed_root."""
    try:
        name, data = _file(path, allowed_root)
        digest = hashlib.sha256(data).hexdigest()
        segments, warnings = [], []
        length = 0
        def add(location, text, **metadata):
            nonlocal length
            if not text.strip():
                return
            length += len(text)
            if length > MAX_TEXT or len(segments) >= MAX_SEGMENTS:
                raise IntakeError("需求文本超过可读取的字符数或片段数。")
            segments.append({"id": digest[:12] + "#" + location, "text": text, **metadata})

        extension = Path(name).suffix.lower()
        structured_markdown = markdown_sections and extension in {".md", ".markdown"}
        if extension == ".pdf":
            _pdf(data, add)
        elif extension == ".xlsx":
            _xlsx(data, add, warnings)
        else:
            text = data.decode("utf-8-sig", errors="strict")
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text):
                raise IntakeError("文本包含二进制控制字符。")
            if structured_markdown:
                _markdown(text, add)
            else:
                for line, value in enumerate(text.splitlines(), 1):
                    add(f"L{line}", value)
        if not segments:
            raise IntakeError("未找到可读取的需求文字或非空单元格。")
        return {"name": name, "sha256": digest, "segments": segments, "warnings": warnings}
    except IntakeError:
        raise
    except UnicodeError:
        raise IntakeError("文字编码无效，请使用 UTF-8 文本、带文本层的 PDF 或普通 XLSX。") from None
    except (zipfile.BadZipFile, zlib.error, EOFError, ET.ParseError, ValueError, OverflowError,
            NotImplementedError, RuntimeError):
        raise IntakeError("文件格式或内部内容无效，无法完整解析。") from None
    except OSError:
        raise IntakeError("无法在授权输入目录读取文件，请检查文件类型、路径、权限和符号链接。") from None
