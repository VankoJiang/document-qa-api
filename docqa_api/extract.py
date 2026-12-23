"""Local text extraction. Runs as a subprocess so a hostile or broken file
cannot hang or crash the service: python -m docqa_api.extract <path> <ext> <workdir>
"""
import json
import posixpath
import re
import subprocess
import sys
import unicodedata
import zipfile
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from .config import ApiError

TEXT = {".txt", ".md", ".csv"}
OFFICE = {".docx", ".pptx", ".xlsx"}
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
AUDIO = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/x-m4a", ".aac": "audio/aac"}
LEGACY = {".doc", ".xls", ".ppt"}
SUPPORTED = TEXT | OFFICE | set(IMAGES) | set(AUDIO) | {".pdf", ".html"}
MAX_UNZIPPED = 300 * 1024 * 1024
CHUNK = 1200

# PDF fonts often map common characters to look-alike radicals, which breaks search.
# NFKC repairs the Kangxi block; most of the CJK supplement needs an explicit table.
# NFKC is limited to these ranges because it would also turn "，" into ",".
COMPATIBLE = re.compile("[\u2f00-\u2fdf\uf900-\ufaff\ufb00-\ufb06\uff10-\uff19\uff21-\uff3a\uff41-\uff5a]+")
RADICALS = str.maketrans(dict(zip(
    "⺁⺇⺈⺉⺊⺋⺌⺎⺏⺐⺑⺒⺓⺔⺕⺖⺗⺘⺙⺛⺝⺞⺟⺠⺡⺢⺣⺤⺥⺦⺨⺩⺪⺫⺬⺭⺮⺯⺰⺱⺲⺳⺴⺶⺷⺸⺹⺺⺻⺼⺽⺾⺿⻀⻁⻂⻃⻄⻅⻆⻇⻈⻉⻋⻌⻍⻎⻐⻑⻒⻓⻔⻖⻗⻘⻙⻚⻛⻜⻝⻟⻠⻢⻣⻤⻥⻦⻧⻨⻩⻪⻫⻬⻭⻮⻯⻰⻱⻲⻳",
    "厂几刀刂卜㔾小兀尣尢尢巳幺彑彐忄小扌攵旡月歺母民氵氺灬爫爫丬犭王疋罒示礻竹糸纟罓罒罓网羊羊羊耂肀聿月臼艹艹艹虎衤西西见角角讠贝车辶辶辶钅長镸长门阝雨青韦页风飞食飠饣马骨鬼鱼鸟卤麦黄黾斉齐歯齿竜龙龜龟龟")))


def normalize(text):
    text = COMPATIBLE.sub(lambda found: unicodedata.normalize("NFKC", found[0]), text.translate(RADICALS))
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text.replace("\r\n", "\n").replace("\r", "\n"))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()


def split_text(text, limit=CHUNK):
    """Split near paragraph or sentence ends, without overlap."""
    parts = []
    while len(text) > limit:
        window = text[:limit]
        cut = max(window.rfind("\n"), *(window.rfind(mark) + 1 for mark in ("。", "；", ". ", "！", "？")))
        cut = cut if cut > limit // 2 else limit
        parts.append(text[:cut].strip())
        text = text[cut:]
    parts.append(text.strip())
    return [part for part in parts if part]


def segments(kind, items):
    """items: (value, text). kind: page, slide, sheet, section."""
    return [{"kind": kind, "value": value, "text": part}
            for value, text in items for part in split_text(normalize(text))]


def extract_pdf(path, workdir):
    from pypdf import PdfReader, PdfWriter
    from pypdf.errors import PyPdfError
    try:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ApiError("file_encrypted", "PDF 有密码保护，请先解除密码。")
        total = len(reader.pages)
    except ApiError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        raise ApiError("file_corrupted", "无法读取 PDF，文件可能已损坏。") from None
    if not total:
        raise ApiError("file_empty", "PDF 没有页面。")
    texts, scans, broken = [], [], []
    for number, page in enumerate(reader.pages, 1):
        try:
            text = normalize(page.extract_text() or "")
        except Exception:  # a damaged page must not lose the rest of the document
            text = ""
        if needs_recognition(page, text):
            try:
                writer = PdfWriter()
                writer.add_page(page)
                writer.write(str(Path(workdir) / f"page-{number}.pdf"))
                scans.append(number)
                continue
            except Exception:
                if not text:
                    broken.append(number)
        texts.append((number, text))
    return {"total": total, "segments": segments("page", texts), "scans": scans, "broken": broken}


def needs_recognition(page, text):
    compact = re.sub(r"\s", "", text)
    odd = sum(char == "\ufffd" or unicodedata.category(char) in ("Co", "Cn") for char in compact)
    if compact and odd / len(compact) > 0.2:
        return True
    if len(compact) >= 20:
        return False
    try:
        if has_image(page.get("/Resources")):
            return True
        return not compact and bool(page.get_contents() and page.get_contents().get_data().strip())
    except Exception:
        return not compact


def has_image(resources, depth=0):
    if resources is None or depth > 3:
        return False
    objects = resources.get_object().get("/XObject")
    for item in (objects.get_object().values() if objects else ()):
        item = item.get_object()
        if item.get("/Subtype") == "/Image" or has_image(item.get("/Resources"), depth + 1):
            return True
    return False


class Package:
    """Read XML parts of an Office file, refusing zip bombs and DTDs."""

    def __init__(self, path):
        try:
            self.zip = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError):
            raise ApiError("file_corrupted", "无法读取该文件，可能已损坏、加密或扩展名不符。") from None
        if sum(item.file_size for item in self.zip.infolist()) > MAX_UNZIPPED:
            raise ApiError("file_too_large", "文件解压后过大。", 413)
        self.names = set(self.zip.namelist())

    def xml(self, name):
        raw = self.zip.read(name)
        if b"<!DOCTYPE" in raw[:2000]:
            raise ApiError("file_corrupted", "文件包含不允许的内容。")
        return ElementTree.fromstring(raw)

    def targets(self, part):
        folder, name = posixpath.split(part)
        rels = f"{folder}/_rels/{name}.rels"
        if rels not in self.names:
            return {}
        return {item.get("Id"): posixpath.normpath(
            item.get("Target", "").lstrip("/") if item.get("Target", "").startswith("/")
            else posixpath.join(folder, item.get("Target", ""))) for item in self.xml(rels)}


def local(element):
    return element.tag.rsplit("}", 1)[-1]


def paragraph_text(element):
    pieces = []
    for node in element.iter():
        name = local(node)
        if name == "t":
            pieces.append(node.text or "")
        elif name == "tab":
            pieces.append("\t")
        elif name in ("br", "cr"):
            pieces.append("\n")
    return "".join(pieces)


def table_rows(table):
    rows = []
    for row in (node for node in table if local(node) == "tr"):
        cells = [" ".join(filter(None, (paragraph_text(p).strip() for p in cell.iter() if local(p) == "p")))
                 for cell in row if local(cell) == "tc"]
        rows.append(" | ".join(cells))
    return rows


def extract_docx(path):
    package = Package(path)
    if "word/document.xml" not in package.names:
        raise ApiError("file_corrupted", "不是有效的 Word 文件。")
    lines = []

    def walk(parent):
        for node in parent:
            name = local(node)
            if name == "p":
                lines.append(paragraph_text(node))
            elif name == "tbl":
                lines.extend(table_rows(node))
            elif name in ("body", "sdt", "sdtContent"):
                walk(node)

    walk(package.xml("word/document.xml"))
    for name in ("word/footnotes.xml", "word/endnotes.xml"):
        if name in package.names:
            lines += [paragraph_text(node) for node in package.xml(name)]
    parts = split_text(normalize("\n".join(lines)))
    return {"total": len(parts), "segments": [
        {"kind": "section", "value": index, "text": text} for index, text in enumerate(parts, 1)]}


def extract_pptx(path):
    package = Package(path)
    if "ppt/presentation.xml" not in package.names:
        raise ApiError("file_corrupted", "不是有效的 PPT 文件。")
    targets = package.targets("ppt/presentation.xml")
    order = [targets.get(value) for node in package.xml("ppt/presentation.xml").iter() if local(node) == "sldId"
             for key, value in node.attrib.items() if key.endswith("}id")]
    slides = []
    for number, name in enumerate(order, 1):
        if name not in package.names:
            continue
        parts = [name] + [t for t in package.targets(name).values() if "/notesSlides/" in t and t in package.names]
        lines = []
        for index, part in enumerate(parts):
            found = [paragraph_text(node) for node in package.xml(part).iter() if local(node) == "p"]
            found = [line for line in found if line.strip()]
            lines += (["备注："] if index and found else []) + found
        slides.append((number, "\n".join(lines)))
    return {"total": len(order), "segments": segments("slide", slides)}


def extract_xlsx(path):
    package = Package(path)
    if "xl/workbook.xml" not in package.names:
        raise ApiError("file_corrupted", "不是有效的 Excel 文件。")
    shared = []
    if "xl/sharedStrings.xml" in package.names:
        shared = ["".join(node.text or "" for node in item.iter() if local(node) == "t")
                  for item in package.xml("xl/sharedStrings.xml")]
    dates = date_styles(package)
    workbook = package.xml("xl/workbook.xml")
    base = datetime(1904, 1, 1) if any(
        local(node) == "workbookPr" and node.get("date1904") in ("1", "true") for node in workbook) else datetime(1899, 12, 30)
    targets = package.targets("xl/workbook.xml")
    sheets, total = [], 0
    for sheet in (node for node in workbook.iter() if local(node) == "sheet"):
        name = targets.get(next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None))
        if name not in package.names or "/worksheets/" not in name:
            continue
        total += 1
        lines = []
        for row in (node for node in package.xml(name).iter() if local(node) == "row"):
            cells = [f"{cell.get('r', '')}: {value}" for cell in row if local(cell) == "c"
                     for value in [cell_value(cell, shared, dates, base)] if value]
            if cells:
                lines.append(" | ".join(cells))
        sheets.append((sheet.get("name") or str(total), "\n".join(lines)))
    return {"total": total, "segments": segments("sheet", sheets)}


def date_styles(package):
    if "xl/styles.xml" not in package.names:
        return set()
    root = package.xml("xl/styles.xml")
    custom = {node.get("numFmtId"): re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", node.get("formatCode", ""))
              for node in root.iter() if local(node) == "numFmt"}
    result = set()
    for block in (node for node in root if local(node) == "cellXfs"):
        for index, style in enumerate(block):
            code = style.get("numFmtId", "0")
            if 14 <= int(code) <= 22 or 27 <= int(code) <= 36 or re.search(r"[ymdhs]", custom.get(code, "").lower()):
                result.add(str(index))
    return result


def cell_value(cell, shared, dates, base):
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(node.text or "" for node in cell.iter() if local(node) == "t").strip()
    value = next((node.text for node in cell if local(node) == "v"), None)
    if value is None:
        return ""
    if kind == "s":
        return shared[int(value)].strip() if value.isdigit() and int(value) < len(shared) else ""
    if kind == "b":
        return "TRUE" if value == "1" else "FALSE"
    if kind in (None, "n") and cell.get("s") in dates:
        try:
            moment = base + timedelta(seconds=round(float(value) * 86400))
            return moment.strftime("%Y-%m-%d" if float(value).is_integer() else "%Y-%m-%d %H:%M:%S")
        except (ValueError, OverflowError):
            pass
    return value.strip()


def decode(raw, charset=None):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    for name in filter(None, ("utf-8-sig", charset, "gb18030")):
        try:
            return raw.decode(name)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


class PageText(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "nav", "footer", "aside", "form", "iframe", "select"}
    BLOCK = {"p", "div", "li", "br", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table",
             "ul", "ol", "pre", "blockquote", "dd", "dt", "main", "header"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pieces, self.title, self.skipping, self.in_title = [], "", [], False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping.append(tag)
        elif tag == "title" and not self.title:
            self.in_title = True
        elif tag in self.BLOCK:
            self.pieces.append("\n")
        elif tag in ("td", "th"):
            self.pieces.append(" | ")

    def handle_endtag(self, tag):
        if tag in self.skipping:
            while self.skipping.pop() != tag:
                pass
        elif tag == "title":
            self.in_title = False
        elif tag in self.BLOCK:
            self.pieces.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skipping:
            self.pieces.append(re.sub(r"\s+", " ", data))


def extract_html(path):
    raw = Path(path).read_bytes()
    declared = re.search(rb"charset=[\"']?([\w-]+)", raw[:4096], re.I)
    parser = PageText()
    parser.feed(decode(raw, declared and declared[1].decode()))
    parser.close()
    text = normalize(re.sub(r"\n\s*\n+", "\n", "".join(parser.pieces)))
    if len(re.sub(r"\s", "", text)) < 30:
        raise ApiError("page_empty", "网页没有可读取的正文，可能需要登录或由脚本动态加载。")
    parts = split_text(text)
    return {"title": normalize(parser.title)[:200], "total": len(parts), "segments": [
        {"kind": "section", "value": index, "text": part} for index, part in enumerate(parts, 1)]}


def extract_text(path):
    parts = split_text(normalize(decode(Path(path).read_bytes())))
    return {"total": len(parts), "segments": [
        {"kind": "section", "value": index, "text": part} for index, part in enumerate(parts, 1)]}


def extract(path, ext, workdir):
    if ext == ".pdf":
        return extract_pdf(path, workdir)
    if ext == ".html":
        return extract_html(path)
    if ext in TEXT:
        return extract_text(path)
    try:
        return {".docx": extract_docx, ".pptx": extract_pptx, ".xlsx": extract_xlsx}[ext](path)
    except (ElementTree.ParseError, KeyError, zipfile.BadZipFile, RuntimeError, ValueError):
        raise ApiError("file_corrupted", "无法读取该文件，可能已损坏或加密。") from None


def run(path, ext, workdir, timeout):
    """Extract in a child process and return its result."""
    try:
        done = subprocess.run([sys.executable, "-m", "docqa_api.extract", str(path), ext, str(workdir)],
                              capture_output=True, timeout=timeout, cwd=Path(__file__).resolve().parent.parent)
    except subprocess.TimeoutExpired:
        raise ApiError("extract_timeout", "文件过于复杂，提取文字超时。") from None
    try:
        result = json.loads(done.stdout)
    except ValueError:
        raise ApiError("file_corrupted", "无法读取该文件。") from None
    if "error" in result:
        raise ApiError(result["error"]["code"], result["error"]["message"])
    return result


if __name__ == "__main__":
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
    except (ImportError, ValueError, OSError):
        pass  # not supported on this system
    try:
        output = extract(sys.argv[1], sys.argv[2], sys.argv[3])
    except ApiError as error:
        output = error.body()
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode("utf-8", "replace"))
