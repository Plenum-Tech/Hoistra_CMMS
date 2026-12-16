"""The text of an uploaded file, put where Hoistra searches documents.

Ask Hoistra answers "what does the document say" from plenum_cafm.document_chunks, joined to ingestion_documents by the
file's name and held to the documents the asker's company owns (svc-operations-intelligence engines/document_search.py).
The CMMS reads the text itself and writes those rows with the upload, so nothing leaves for another service. A scan or a
photo has no text to read: it is on file and cannot be quoted, as in Hoistra. A person's private papers are never read.
"""
from __future__ import annotations

import io
import logging
import re
import uuid
import zipfile
from typing import Any
from xml.etree import ElementTree

from . import db, files

log = logging.getLogger("cmms.doctext")
MAX_PAGES, MAX_CHUNKS, CHUNK = 400, 1500, 1200
MAX_XML = 60 * 1024 * 1024  # a Word file's text, unpacked
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _pdf(data: bytes) -> list[tuple[int | None, str]]:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    if r.is_encrypted and not r.decrypt(""):
        return []
    return [(i + 1, r.pages[i].extract_text() or "") for i in range(min(len(r.pages), MAX_PAGES))]


def _docx(data: bytes) -> list[tuple[int | None, str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.getinfo("word/document.xml").file_size > MAX_XML:
            return []
        raw = z.read("word/document.xml")
    if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw[:2000]:  # Word writes neither; entities are how XML is made to explode
        return []
    root = ElementTree.fromstring(raw)
    return [(None, "\n".join("".join(t.text or "" for t in p.iter(_W + "t")) for p in root.iter(_W + "p")))]


def _xlsx(data: bytes) -> list[tuple[int | None, str]]:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets[:30]:
        rows = []
        for row in ws.iter_rows(max_row=5000, max_col=60, values_only=True):
            cells = [str(c) for c in row if c not in (None, "")]
            if cells:
                rows.append(" | ".join(cells))
        out.append((None, ws.title + "\n" + "\n".join(rows)))
    wb.close()
    return out


def read(name: str, ctype: str, data: bytes) -> list[tuple[int | None, str]]:
    """[(page, text)] of a file, or [] when there is none to read. A damaged file is stored all the same."""
    ext = files.ALLOWED.get(ctype, "")
    try:
        if ext == ".pdf":
            return _pdf(data)
        if ext == ".docx":
            return _docx(data)
        if ext == ".xlsx":
            return _xlsx(data)
        if ext == ".csv":
            return [(None, data.decode("utf-8-sig", "replace"))]
    except Exception as e:  # noqa: BLE001 — any reader may choke on any file
        log.info("no text read from %s: %s", name, type(e).__name__)
    return []


def chunks(pages: list[tuple[int | None, str]]) -> list[dict]:
    """Passages of about CHUNK characters, each on one page, broken at a line or a sentence."""
    out: list[dict] = []
    for page, text in pages:
        t = re.sub(r"[ \t]+", " ", (text or "").replace("\x00", "")).strip()
        while t and len(out) < MAX_CHUNKS:
            cut = len(t) if len(t) <= CHUNK else max(t.rfind("\n", CHUNK // 2, CHUNK), t.rfind(". ", CHUNK // 2, CHUNK) + 1)
            cut = cut if cut > 0 else CHUNK
            part, t = t[:cut].strip(), t[cut:].strip()
            if len(part) > 2:
                out.append({"page": page, "text": part})
    return out


def own_name(conn, name: str) -> str:
    """Hoistra finds a document's text by the file's name alone, whoever uploaded it. A name already in use gets a number,
    so one document can never be answered from another's text."""
    S = db._schema
    if not db.has_table(conn, "ingestion_documents"):
        return name
    stem, dot, ext = name.rpartition(".")
    stem, ext = (stem, dot + ext) if dot else (name, "")
    used = {r["n"] for r in conn.execute(
        f"SELECT original_filename AS n FROM {S}.ingestion_documents WHERE left(original_filename, %s) = %s UNION SELECT file_name FROM {S}.documents WHERE left(file_name, %s) = %s",
        (len(stem), stem, len(stem), stem)).fetchall()}
    n, out = 1, name
    while out in used:
        n += 1
        out = f"{stem} ({n}){ext}"
    return out


def file_text(st: Any, document_id: str, name: str, ctype: str, kind: str, data: bytes, pages: list, user_id: str | None) -> bool:
    """The search rows of one document, under its own id. The chunks are not copied into the change log; Undo removes them with it."""
    L = chunks(pages)
    if not L or not db.has_table(st.conn, "ingestion_documents") or not db.has_table(st.conn, "document_chunks"):
        return False
    from .rules import _uuid, now
    st.cs.insert("ingestion_documents", {"id": document_id, "source_type": "document", "agent_id": "hoistra-cmms", "original_filename": name, "status": "indexed",
                                         "page_count": len(pages) if pages[0][0] else None, "mime_type": ctype, "document_type": kind[:64], "file_hash_sha256": files.sha256(data),
                                         "uploaded_by": _uuid(user_id), "uploaded_at": now(), "processed_at": now()})
    with st.conn.cursor() as cur:
        cur.executemany(f"INSERT INTO {db._schema}.document_chunks (id, ingestion_id, source_filename, doc_type, chunk_index, chunk_text, page_start, page_end, block_type) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'paragraph')",
                        [(str(uuid.uuid4()), document_id, name, kind[:50], i, x["text"], x["page"], x["page"]) for i, x in enumerate(L)])
    return True
