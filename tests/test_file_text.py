"""Knowledge files: every accepted type is read, tables included, and a bad newer version of a
file never costs the bot what it already knew."""

import io
import zipfile
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import KnowledgeDoc, KnowledgeItem
from app.services.bot import file_text, ingest
from app.services.bot.file_text import IngestError, extract_text
from tests.test_bot import (  # noqa: F401 - fixtures
    NOW_MS,
    _project,
    admin,
    arq_pool,
    fake_embedder,
)

MAIN = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
REL = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
PKG = 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"'
DRAW = (
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
)


def _zip(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as package:
        for name, text in files.items():
            package.writestr(name, text)
    return out.getvalue()


def _xlsx() -> bytes:
    rows = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
        '<c r="C1" t="inlineStr"><is><t>Discount</t></is></c>'
        '<c r="D1" t="inlineStr"><is><t>Until</t></is></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" s="1"><v>1499</v></c>'
        '<c r="C2" s="2"><v>0.18</v></c><c r="D2" s="3"><v>46402</v></c></row>'
        '<row r="3"><c r="A3" t="inlineStr"><is><t>Silver plan</t></is></c>'
        '<c r="B3"><v>919876543210</v></c><c r="D3" s="3"><v>46402.5</v></c></row>'
    )
    return _zip(
        {
            "xl/workbook.xml": f"<workbook {MAIN} {REL}><sheets>"
            '<sheet name="Prices" sheetId="1" r:id="r1"/>'
            '<sheet name="Costs" sheetId="2" state="hidden" r:id="r2"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": f"<Relationships {PKG}>"
            '<Relationship Id="r1" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="r2" Target="/xl/worksheets/sheet2.xml"/></Relationships>',
            "xl/sharedStrings.xml": f"<sst {MAIN}><si><t>Plan</t></si>"
            "<si><r><t>Pri</t></r><r><t>ce</t></r></si><si><t>Gold plan</t></si></sst>",
            "xl/styles.xml": f"<styleSheet {MAIN}><numFmts>"
            '<numFmt numFmtId="170" formatCode="&quot;₹&quot;#,##0"/>'
            '<numFmt numFmtId="171" formatCode="dd\\-mmm\\-yyyy"/></numFmts><cellXfs>'
            '<xf numFmtId="0"/><xf numFmtId="170"/><xf numFmtId="9"/><xf numFmtId="171"/>'
            "</cellXfs></styleSheet>",
            "xl/worksheets/sheet1.xml": f"<worksheet {MAIN}><sheetData>{rows}</sheetData>"
            "</worksheet>",
            "xl/worksheets/sheet2.xml": f"<worksheet {MAIN}><sheetData><row><c t='inlineStr'>"
            "<is><t>our cost is 200</t></is></c></row></sheetData></worksheet>",
        }
    )


def _pptx() -> bytes:
    def slide(body: str, extra: str = "") -> str:
        return f"<p:sld {DRAW} {extra}>{body}</p:sld>"

    def text(words: str) -> str:
        return f"<a:p><a:r><a:t>{words}</a:t></a:r></a:p>"

    row = "<a:tr><a:tc>{}</a:tc><a:tc>{}</a:tc></a:tr>"
    table = (
        "<a:tbl>"
        + row.format(text("Room"), text("Rate"))
        + row.format(text("Deluxe"), text("Rs 4500"))
        + "</a:tbl>"
    )
    return _zip(
        {
            "ppt/presentation.xml": f"<p:presentation {DRAW} {REL}><p:sldIdLst>"
            '<p:sldId id="1" r:id="r2"/><p:sldId id="2" r:id="r1"/><p:sldId id="3" r:id="r3"/>'
            "</p:sldIdLst></p:presentation>",
            "ppt/_rels/presentation.xml.rels": f"<Relationships {PKG}>"
            + "".join(f'<Relationship Id="r{i}" Target="slides/s{i}.xml"/>' for i in (1, 2, 3))
            + "</Relationships>",
            "ppt/slides/s1.xml": slide(text("Room prices") + table),
            "ppt/slides/s2.xml": slide(text("Welcome") + text("We open at 7 AM.")),
            "ppt/slides/s3.xml": slide(text("hidden notes"), 'show="0"'),
        }
    )


def _docx(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    from docx import Document

    document = Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table:
        grid = document.add_table(rows=0, cols=len(table[0]))
        for row in table:
            for cell, words in zip(grid.add_row().cells, row, strict=True):
                cell.text = words
        document.add_paragraph("Prices include tax.")
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _read(name: str, content: bytes) -> str:
    return extract_text(name, content).replace(file_text.SECTION, "")


def test_word_tables_are_read_in_their_place() -> None:
    text = _read("p.docx", _docx(["Our prices"], [["Plan", "Price"], ["Gold plan", "Rs 1499"]]))
    assert "Plan | Price\nGold plan | Rs 1499" in text
    assert text.index("Our prices") < text.index("Gold plan") < text.index("include tax")


def test_excel_shows_what_a_person_sees() -> None:
    text = _read("Prices.XLSX", _xlsx())
    assert "Plan | Price | Discount | Until" in text
    assert "Gold plan | ₹1499 | 18% | 2027-01-15" in text
    assert "Silver plan | 919876543210 |  | 2027-01-15 12:00" in text
    assert "our cost" not in text  # a hidden sheet stays private


def test_powerpoint_slides_in_order_without_hidden_ones() -> None:
    text = _read("deck.pptx", _pptx())
    assert text.index("We open at 7 AM.") < text.index("Room prices")
    assert "Room | Rate\nDeluxe | Rs 4500" in text
    assert "hidden notes" not in text


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
def test_text_and_csv_from_any_windows_app(encoding: str) -> None:
    assert _read("a.txt", "Café costs £50".encode(encoding)) == "Café costs £50"
    text = _read("a.csv", 'Drink;Price\n"Café; large";£50\n'.encode(encoding))
    assert text == "Drink | Price\nCafé; large | £50"


def test_web_page_file_without_scripts_and_with_its_table() -> None:
    page = (
        b"<html><script>var junk=1</script><h2>Prices</h2><table><tr><td>Gold plan</td>"
        b"<td>Rs 1499</td></tr></table></html>"
    )
    text = _read("page.html", page)
    assert "Gold plan Rs 1499" in text and "junk" not in text


def test_unreadable_files_say_what_to_do() -> None:
    for name, content, words in (
        ("a.xls", b"x", "save it as .xlsx"),
        ("a.exe", b"x", "Upload a PDF"),
        ("a.xlsx", b"\xd0\xcf\x11\xe0rest", "locked with a password"),
        ("a.pptx", b"nonsense", "PowerPoint file looks damaged"),
        ("a.docx", b"nonsense", "Word file looks damaged"),
    ):
        with pytest.raises(IngestError, match=words):
            extract_text(name, content)


def test_small_file_that_unpacks_to_a_huge_one_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_text, "MAX_XML_BYTES", 100_000)
    bomb = _zip({"word/document.xml": "a" * 200_000})
    assert len(bomb) < 2_000
    for name in ("a.docx", "a.xlsx", "a.pptx"):
        with pytest.raises(IngestError, match="too big once opened"):
            extract_text(name, bomb)


def test_nothing_the_database_refuses() -> None:
    assert _read("a.txt", b"free\x00 delivery") == "free delivery"


def test_long_table_repeats_its_first_row_in_every_section() -> None:
    rows = "\n".join(f"Item {i},Rs {i}00,a few words about it" for i in range(200))
    chunks = ingest.chunk_text(extract_text("p.csv", f"Product,Price,Note\n{rows}".encode()))
    assert len(chunks) > 5
    assert all(c.startswith("Product | Price | Note\n") for c in chunks)
    assert sum(c.count("\nItem ") for c in chunks) == 200


def test_each_topic_of_an_ordinary_document_is_its_own_section() -> None:
    answer = "This part has plenty of words about one single subject. " * 9
    text = f"Delivery times\n\n{answer}\n\nRefund rules\n\n{answer}\n\nContact\n\nCall us."
    chunks = ingest.chunk_text(extract_text("guide.txt", text.encode()))
    assert [c.split("\n")[0] for c in chunks] == ["Delivery times", "Refund rules", "Contact"]
    assert not any(file_text.SECTION in c for c in chunks)


def test_very_long_document_still_fits() -> None:
    text = "\n\n".join(f"Topic {i}\n\n" + "word " * 65 + "." for i in range(1_500))
    chunks = ingest.chunk_text(extract_text("big.txt", text.encode()))
    assert 0 < len(chunks) <= ingest.MAX_CHUNKS_PER_DOC


async def _known(db: AsyncSession, project_id: int) -> str:
    items = await db.scalars(select(KnowledgeItem).where(KnowledgeItem.project_id == project_id))
    return " ".join(i.text or "" for i in items)


async def test_bad_new_version_keeps_the_old_knowledge(
    admin: AsyncClient,  # noqa: F811
    db_session: AsyncSession,
    arq_pool: AsyncMock,  # noqa: F811
) -> None:
    up = await admin.post("/api/knowledge/docs", files={"file": ("hours.txt", b"Open at 7 AM.")})
    doc_id = up.json()["id"]
    doc = await db_session.scalar(select(KnowledgeDoc).where(KnowledgeDoc.id == doc_id))
    assert doc is not None
    await ingest.ingest_document(db_session, doc_id)

    async def update(name: str, content: bytes) -> None:
        url = f"/api/knowledge/docs/{doc_id}/replace"
        r = await admin.post(url, files={"file": (name, content)})
        assert r.status_code == 200
        await db_session.refresh(doc)
        assert "7 AM" in await _known(db_session, doc.project_id)  # also while it is being read
        await ingest.ingest_document(db_session, *arq_pool.enqueue_job.await_args.args[1:])
        await db_session.refresh(doc)

    await update("new.pdf", b"broken")
    assert (doc.status, doc.filename, doc.chunk_count) == ("ready", "hours.txt", 1)
    assert "still uses the older version" in (doc.error or "") and doc.content is None
    assert "7 AM" in await _known(db_session, doc.project_id)

    await update("new.txt", b"Open at 9 AM.")
    assert (doc.status, doc.filename, doc.error) == ("ready", "new.txt", None)
    known = await _known(db_session, doc.project_id)
    assert "9 AM" in known and "7 AM" not in known


async def test_long_file_name_keeps_its_ending(
    admin: AsyncClient,  # noqa: F811
    arq_pool: AsyncMock,  # noqa: F811
) -> None:
    r = await admin.post("/api/knowledge/docs", files={"file": ("n" * 400 + ".pdf", b"x")})
    assert r.status_code == 201
    assert r.json()["filename"].endswith("n.pdf") and len(r.json()["filename"]) <= 256


async def test_file_only_counts_once_towards_the_project_limit(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = await _project(db_session)
    monkeypatch.setattr(ingest, "MAX_ITEMS_PER_PROJECT", 1)
    doc = KnowledgeDoc(
        project_id=project.id, filename="a.txt", content=b"Version one.", status="processing",
        created_at_ms=NOW_MS,
    )
    db_session.add(doc)
    await db_session.commit()
    await ingest.ingest_document(db_session, doc.id)
    doc.content, doc.status = b"Version two.", "processing"
    await db_session.commit()
    await ingest.ingest_document(db_session, doc.id, "a.txt")
    assert doc.error is None and await _known(db_session, project.id) == "Version two."
