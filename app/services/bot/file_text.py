"""Read the text out of an uploaded file: PDF, Word, Excel, PowerPoint, web page, CSV or text.

The text comes back with a `SECTION` mark in front of every part that stands on its own (a
heading and what is under it, a slide, some rows of a table), so it can be cut there.
"""

import csv
import io
import logging
import posixpath
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = (
    ".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".txt", ".md", ".html", ".htm",
)
UNSUPPORTED_MESSAGE = (
    "Upload a PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), .csv, .txt, .md or .html file."
)
_OLD_OFFICE = {".doc": "Word", ".xls": "Excel", ".ppt": "PowerPoint"}

SECTION = "\x02"  # not a character Python counts as a space, so strip() leaves it alone
SECTION_WORDS = 60  # smaller parts are kept together with the next one
MAX_TABLE_SECTIONS = 800
MAX_COLUMNS = 100
HEADING_WORDS = 12
# Office files are zips: a tiny one can unpack to gigabytes and take the whole server down.
MAX_XML_BYTES = 40 * 1024 * 1024
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
MAX_ZIP_FILES = 5_000


class IngestError(Exception):
    """A document that can't be turned into knowledge; the message is shown to the user."""


def unsupported_message(filename: str) -> str:
    """Why this kind of file can't be used, with the way out for an old Office file."""
    name = filename.lower()
    for ending, app in _OLD_OFFICE.items():
        if name.endswith(ending):
            return (
                f"This is an old {app} file ({ending}). Open it, save it as {ending}x, "
                "then upload that."
            )
    return UNSUPPORTED_MESSAGE


def extract_text(filename: str, content: bytes) -> str:
    name = filename.lower()
    for endings, kind, read in _READERS:
        if name.endswith(endings):
            try:
                text = read(content)
            except IngestError:
                raise
            except Exception as exc:  # any parser failure means an unreadable file
                logger.info("could not read %s: %r", filename, exc)
                raise IngestError(
                    f"This {kind} looks damaged. Open it, save it again, then upload the new copy."
                ) from exc
            return _storable(text)
    raise IngestError(unsupported_message(filename))


def _storable(text: str) -> str:
    """Without the characters the database refuses (zero bytes, halves of a broken emoji)."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


# --- plain text ---------------------------------------------------------------------------------


def decode_text(content: bytes) -> str:
    """Bytes to text, also for files saved by Windows' Notepad or Excel."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16", errors="replace")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def _is_heading(line: str) -> bool:
    """A short line that isn't a sentence: "Delivery times", "Do you ship abroad?"."""
    return (
        0 < len(line.split()) <= HEADING_WORDS
        and line[-1] not in ".,;:!।"
        and any(c.isalpha() for c in line)
    )


def _join(paragraphs: Iterable[str]) -> str:
    parts = []
    for paragraph in paragraphs:
        clean = paragraph.strip()
        if clean:
            starts = clean[0] != SECTION and _is_heading(clean)
            parts.append(f"{SECTION}{clean}" if starts else clean)
    return "\n\n".join(parts)


def _read_plain(content: bytes) -> str:
    text = decode_text(content).replace(SECTION, "").replace("\r\n", "\n")
    if re.search(r"^topics:\s*$", text, re.MULTILINE):
        return text  # already arranged topic by topic
    return _join(re.split(r"\n\s*\n", re.sub(r"^(#{1,6} .+)$", r"\n\1\n", text, flags=re.M)))


def _read_html(content: bytes) -> str:
    from app.services.bot.crawler import extract_url_text

    return _join(extract_url_text("text/html", decode_text(content).encode()).split("\n\n"))


# --- tables -------------------------------------------------------------------------------------


def _table(rows: Iterable[list[str]], title: str = "") -> str:
    """Rows as "Gold plan | Rs 1499", cut into sections that each repeat the title and the first
    row, so a price far down a long table still says what it is the price of."""
    lines: list[str] = []
    for row in rows:
        cells = [re.sub(r"\s+", " ", cell).strip() for cell in row[:MAX_COLUMNS]]
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            lines.append(" | ".join(cells))
    if not lines:
        return ""
    head = next((i for i, line in enumerate(lines) if " | " in line), 0)
    top = [title] if title else []
    if head and sum(len(line.split()) for line in lines[:head]) <= SECTION_WORDS:
        top += lines[:head]  # a name written above the table
        lines = lines[head:]
    repeated = lines[0] if len(lines) > 1 and len(lines[0].split()) <= SECTION_WORDS else ""
    body = lines[1:] if repeated else lines
    if repeated:
        top.append(repeated)
    size = max(SECTION_WORDS, sum(len(line.split()) for line in body) // MAX_TABLE_SECTIONS)
    sections: list[str] = []
    current: list[str] = []
    count = 0
    for line in body:
        current.append(line)
        count += len(line.split())
        if count >= size:
            sections.append("\n".join([*top, *current]))
            current, count = [], 0
    if current:
        sections.append("\n".join([*top, *current]))
    return "\n\n".join(SECTION + section for section in sections)


def _read_csv(content: bytes) -> str:
    text = decode_text(content).replace(SECTION, "").replace("\x00", "")
    try:
        dialect: Any = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
        # The guess can mistake how quotes work; every spreadsheet writes "" for a quote.
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    return _table(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))


# --- PDF ----------------------------------------------------------------------------------------


def _read_pdf(content: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    if reader.is_encrypted and not reader.decrypt(""):
        raise IngestError("This PDF is locked with a password. Save a copy without it first.")
    blocks: list[str] = []
    for page in reader.pages:
        ended = True  # the line before finished its sentence, so a short line now is a heading
        for raw in (page.extract_text() or "").replace(SECTION, "").splitlines():
            line = raw.strip()
            if not line:
                ended = True
            elif ended and _is_heading(line) and not line[0].islower():
                blocks.append(SECTION + line)
            elif blocks and not blocks[-1].startswith(SECTION):
                blocks[-1] += "\n" + line
                ended = line[-1] in ".!?।"
            else:
                blocks.append(line)
                ended = line[-1] in ".!?।"
    return "\n\n".join(blocks)


# --- Office files -------------------------------------------------------------------------------


def _open_office(content: bytes, app: str) -> zipfile.ZipFile:
    if content.startswith(b"\xd0\xcf\x11\xe0"):
        raise IngestError(
            f"This {app} file is locked with a password or saved in the old format. "
            "Save a normal copy, then upload that."
        )
    package = zipfile.ZipFile(io.BytesIO(content))
    files = package.infolist()
    xml = sum(f.file_size for f in files if f.filename.lower().endswith((".xml", ".rels")))
    if (
        len(files) > MAX_ZIP_FILES
        or xml > MAX_XML_BYTES
        or sum(f.file_size for f in files) > MAX_UNPACKED_BYTES
    ):
        raise IngestError(f"This {app} file is too big once opened. Split it into smaller files.")
    return package


def _read_docx(content: bytes) -> str:
    _open_office(content, "Word")
    from docx import Document
    from docx.table import Table

    blocks: list[str] = []
    for block in Document(io.BytesIO(content)).iter_inner_content():
        if isinstance(block, Table):
            blocks.append(_table(_word_rows(block)))
            continue
        text = block.text.replace(SECTION, "").strip()
        style = (block.style.name if block.style is not None else "") or ""
        if text and style.startswith(("Heading", "Title")):
            text = SECTION + text
        blocks.append(text)
    return _join(blocks)


def _word_rows(table: Any) -> Iterator[list[str]]:
    for row in table.rows:
        cells: list[str] = []
        previous = None
        for cell in row.cells:
            if cell._tc is not previous:  # a merged cell is listed once per column it covers
                cells.append(cell.text.replace(SECTION, ""))
            previous = cell._tc
        yield cells


def _xml(package: zipfile.ZipFile, path: str) -> Any:
    from lxml import etree

    return etree.fromstring(
        package.read(path),
        etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
    )


def _all(node: Any, name: str) -> Any:
    """Every element called `name` below, whichever of the two Office dialects it's in."""
    return node.iterfind(f".//{{*}}{name}")


def _attr(node: Any, name: str) -> str:
    """An attribute by its last name: "id" of r:id="rId3"."""
    return next((v for k, v in node.attrib.items() if k.endswith("}" + name)), "")


def _parts(package: zipfile.ZipFile, main: str, item: str) -> list[tuple[Any, str]]:
    """The sheets or slides that `main` lists, in order, each with where its content is."""
    folder, name = posixpath.split(main)
    targets = {
        r.get("Id"): r.get("Target") or ""
        for r in _all(_xml(package, f"{folder}/_rels/{name}.rels"), "Relationship")
    }
    found = []
    for node in _all(_xml(package, main), item):
        target = targets.get(_attr(node, "id"))
        if target:
            path = target[1:] if target[0] == "/" else posixpath.normpath(f"{folder}/{target}")
            found.append((node, path))
    return found


def _read_pptx(content: bytes) -> str:
    package = _open_office(content, "PowerPoint")
    slides: list[str] = []
    for _node, path in _parts(package, "ppt/presentation.xml", "sldId"):
        slide = _xml(package, path)
        if slide.get("show") in ("0", "false"):
            continue  # hidden in the presentation
        lines = [
            _runs(p)
            for p in _all(slide, "p")
            if next(p.iterancestors("{*}tbl"), None) is None
        ]
        lines = [line for line in lines if line]
        if lines:
            slides.append(SECTION + "\n".join(lines))
        for table in _all(slide, "tbl"):
            rows = [
                [" ".join(filter(None, map(_runs, _all(cell, "p")))) for cell in _all(row, "tc")]
                for row in _all(table, "tr")
            ]
            slides.append(_table(rows, lines[0] if lines else ""))
    return "\n\n".join(filter(None, slides))


def _runs(paragraph: Any) -> str:
    parts = [
        (node.text or "") if node.tag.endswith("}t") else " "
        for node in paragraph.iter("{*}t", "{*}br", "{*}tab")
    ]
    return "".join(parts).replace(SECTION, "").strip()


_DATE_FORMATS = {*range(14, 23), *range(45, 48)}
_CURRENCY_RE = re.compile(r"[₹$€£¥]")


def _read_xlsx(content: bytes) -> str:
    package = _open_office(content, "Excel")
    names = set(package.namelist())
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        shared = [_cell_words(si) for si in _all(_xml(package, "xl/sharedStrings.xml"), "si")]
    formats = _cell_formats(package) if "xl/styles.xml" in names else []
    book = _xml(package, "xl/workbook.xml")
    from_1904 = any(p.get("date1904") in ("1", "true") for p in _all(book, "workbookPr"))
    start = datetime(1904, 1, 1) if from_1904 else datetime(1899, 12, 30)
    sheets = [
        (node.get("name") or "", path)
        for node, path in _parts(package, "xl/workbook.xml", "sheet")
        if node.get("state") not in ("hidden", "veryHidden") and path in names
    ]
    tables = []
    for title, path in sheets:
        rows = _sheet_rows(_xml(package, path), shared, formats, start)
        tables.append(_table(rows, title if len(sheets) > 1 else ""))
    return "\n\n".join(filter(None, tables))


def _cell_words(node: Any) -> str:
    """A cell's text, without the small reading aid some Japanese cells carry."""
    return "".join(
        t.text or "" for t in _all(node, "t") if next(t.iterancestors("{*}rPh"), None) is None
    ).replace(SECTION, "")


def _cell_formats(package: zipfile.ZipFile) -> list[tuple[int, str]]:
    styles = _xml(package, "xl/styles.xml")
    codes = {int(n.get("numFmtId", 0)): n.get("formatCode") or "" for n in _all(styles, "numFmt")}
    used = styles.find("{*}cellXfs")
    ids = [int(xf.get("numFmtId", 0)) for xf in _all(used, "xf")] if used is not None else []
    return [(i, codes.get(i, "")) for i in ids]


def _sheet_rows(
    sheet: Any, shared: list[str], formats: list[tuple[int, str]], start: datetime
) -> Iterator[list[str]]:
    for row in _all(sheet, "row"):
        cells: list[str] = []
        for cell in _all(row, "c"):
            letters = re.match(r"[A-Z]+", cell.get("r") or "")
            column = len(cells)
            if letters:
                column = 0
                for letter in letters.group():
                    column = column * 26 + ord(letter) - 64
                column -= 1
            if column >= MAX_COLUMNS:
                break
            cells += [""] * (column - len(cells))
            cells.append(_cell_value(cell, shared, formats, start))
        yield cells


def _cell_value(
    cell: Any, shared: list[str], formats: list[tuple[int, str]], start: datetime
) -> str:
    """What a person sees in the cell: "18%", "2027-01-15", "₹1499", not 0.18 or 46402."""
    kind = cell.get("t") or "n"
    if kind == "inlineStr":
        return _cell_words(cell)
    value = cell.findtext("{*}v") or ""
    if not value or kind == "e":
        return ""
    if kind == "s":
        number = int(value)
        return shared[number] if number < len(shared) else ""
    if kind == "b":
        return "Yes" if value == "1" else "No"
    if kind != "n":
        return value.replace(SECTION, "")
    amount = float(value)
    style = int(cell.get("s") or 0)
    format_id, code = formats[style] if style < len(formats) else (0, "")
    plain = re.sub(r'"[^"]*"|\\.', "", code)  # without the fixed words in it
    symbol = _CURRENCY_RE.search(code)
    if format_id in (9, 10) or "%" in plain:
        return f"{_number(amount * 100)}%"
    dated = re.search(r"[ymdhs]", re.sub(r"\[[^\]]*\]", "", plain), re.IGNORECASE)
    if (format_id in _DATE_FORMATS or dated) and 0 <= amount < 2_958_466:
        moment = start + timedelta(seconds=round(amount * 86_400))
        if amount < 1:
            return moment.strftime("%H:%M")
        return moment.strftime("%Y-%m-%d" if amount == int(amount) else "%Y-%m-%d %H:%M")
    return (symbol.group() if symbol else "") + _number(amount)


def _number(amount: float) -> str:
    rounded = round(amount, 6)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


_READERS: list[tuple[tuple[str, ...], str, Callable[[bytes], str]]] = [
    ((".pdf",), "PDF", _read_pdf),
    ((".docx",), "Word file", _read_docx),
    ((".xlsx",), "Excel file", _read_xlsx),
    ((".pptx",), "PowerPoint file", _read_pptx),
    ((".csv",), "CSV file", _read_csv),
    ((".html", ".htm"), "web page", _read_html),
    ((".txt", ".md"), "text file", _read_plain),
]
