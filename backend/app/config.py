"""Settings, read once from the environment. Nothing secret has a default."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date


def _flag(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def plain_dsn(url: str) -> str:
    """Accept the SQLAlchemy-style DSN Hoistra stores (postgresql+asyncpg://...) and return one psycopg understands."""
    url = re.sub(r"^postgresql\+[a-z0-9]+://", "postgresql://", url.strip())
    url = re.sub(r"^postgres://", "postgresql://", url)
    return url


@dataclass(frozen=True)
class Settings:
    database_url: str
    schema: str
    read_only: bool
    jwt_secret: str
    jwt_algorithm: str
    jwt_audience: str | None
    session_cookie: str
    files_dir: str
    fixed_today: date | None
    max_upload_bytes: int
    cors_origins: tuple[str, ...]
    # A purchase order above this total needs an administrator to approve it (CMMS_PO_APPROVAL_LIMIT). None = no limit.
    po_approval_limit: float | None = None
    # Hoistra's Azure storage, so files open in both (app/share.py). Empty = files stay on this server.
    blob_connection: str = ""
    blob_container: str = "cmms-files"

    @property
    def today(self) -> date:
        return self.fixed_today or date.today()


def load() -> Settings:
    url = os.environ.get("CMMS_DATABASE_URL") or os.environ.get("PLENUM_DB_DSN") or ""
    if not url:
        raise RuntimeError(
            "Set CMMS_DATABASE_URL (or PLENUM_DB_DSN) to the Postgres database the CMMS should use. "
            "See .env.example."
        )
    secret = os.environ.get("CMMS_JWT_SECRET") or os.environ.get("JWT_SECRET") or ""
    if not secret:
        raise RuntimeError("Set CMMS_JWT_SECRET (the same secret Hoistra signs its tokens with). See .env.example.")
    today = os.environ.get("CMMS_TODAY")
    return Settings(
        database_url=plain_dsn(url),
        schema=os.environ.get("CMMS_DB_SCHEMA", "plenum_cafm"),
        read_only=_flag("CMMS_READ_ONLY", False),
        jwt_secret=secret,
        jwt_algorithm=os.environ.get("CMMS_JWT_ALGORITHM", "HS256"),
        jwt_audience=os.environ.get("CMMS_JWT_AUDIENCE") or None,
        session_cookie=os.environ.get("CMMS_SESSION_COOKIE", "cmms_session"),
        files_dir=os.environ.get("CMMS_FILES_DIR", "/data/files"),
        fixed_today=date.fromisoformat(today) if today else None,
        max_upload_bytes=int(os.environ.get("CMMS_MAX_UPLOAD_MB", "25")) * 1024 * 1024,
        cors_origins=tuple(o for o in os.environ.get("CMMS_CORS_ORIGINS", "").split(",") if o),
        po_approval_limit=_limit(os.environ.get("CMMS_PO_APPROVAL_LIMIT")),
        blob_connection=os.environ.get("CMMS_BLOB_CONNECTION", ""),
        blob_container=os.environ.get("CMMS_BLOB_CONTAINER") or "cmms-files",
    )


def _limit(raw: str | None) -> float | None:
    if raw in (None, ""):
        return None
    v = float(raw)
    if v < 0:
        raise RuntimeError("CMMS_PO_APPROVAL_LIMIT must be 0 or more.")
    return v
