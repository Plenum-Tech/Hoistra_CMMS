"""Uploaded files (certificate PDFs, work order photos, a building's or an asset's documents). The bytes live on the CMMS file volume;
the record lives in Hoistra's plenum_cafm.documents table, so both systems can see the document."""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

ALLOWED = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "text/csv": ".csv",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
# Word and Excel files are zip archives.
ZIPPED = {ct for ct, ext in ALLOWED.items() if ext in (".docx", ".xlsx")}


def safe_name(name: str) -> str:
    base = os.path.basename(name or "file")
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip() or "file"
    return base[:180]


def guess_type(name: str, declared: str | None) -> str | None:
    n = (name or "").lower()
    if declared in ALLOWED:
        return declared
    for ct, ext in ALLOWED.items():
        if n.endswith(ext) or (ext == ".jpg" and n.endswith(".jpeg")):
            return ct
    return None


def looks_like(content_type: str, head: bytes) -> bool:
    """Check the first bytes match the declared type, so a renamed file cannot pass as a PDF."""
    if content_type == "application/pdf":
        return head.startswith(b"%PDF-")
    if content_type == "image/png":
        return head.startswith(b"\x89PNG")
    if content_type == "image/jpeg":
        return head.startswith(b"\xff\xd8")
    if content_type in ZIPPED:
        return head.startswith(b"PK\x03\x04")
    if content_type == "image/webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return True


def store(files_dir: str, org_id: str | None, data: bytes, name: str) -> tuple[str, str, int]:
    """Write the bytes under <files_dir>/<org>/<uuid><ext>. Returns (file_id, relative_path, size)."""
    fid = str(uuid.uuid4())
    ext = Path(name).suffix.lower()[:10]
    rel = f"{org_id or 'shared'}/{fid}{ext}"
    path = Path(files_dir) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return fid, rel, len(data)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def path_for(files_dir: str, rel: str) -> Path:
    p = (Path(files_dir) / rel).resolve()
    if not str(p).startswith(str(Path(files_dir).resolve())):
        raise PermissionError("bad path")
    return p
