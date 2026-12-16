"""Tests run against a throwaway local Postgres (docker compose up -d db) built from the UDR's structure.
They never connect to Hoistra's shared database: the URL below is local, and the suite refuses anything else."""
import os
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import pytest

ADMIN_URL = os.environ.get("CMMS_TEST_ADMIN_URL", "postgresql://cmms:cmms-local-only@127.0.0.1:55432/cmms")
TEST_URL = ADMIN_URL.rsplit("/", 1)[0] + "/cmms_test"
assert urlparse(TEST_URL).hostname in ("127.0.0.1", "localhost"), "tests only run against a local database"

os.environ.update({"CMMS_DATABASE_URL": TEST_URL, "CMMS_AUTH_MODE": "local", "CMMS_JWT_SECRET": "test-secret-not-for-use-0123456789abcdef", "CMMS_TODAY": "2026-12-01",
                   "CMMS_FILES_DIR": tempfile.mkdtemp(prefix="cmms-files-"), "CMMS_READ_ONLY": "false"})
PASSWORD = "correct horse battery staple"


def _fresh_db() -> None:
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute("DROP DATABASE IF EXISTS cmms_test WITH (FORCE)")
        c.execute("CREATE DATABASE cmms_test")
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        c.execute((Path(__file__).parent / "fixtures" / "udr_schema.sql").read_text())


@pytest.fixture(scope="session")
def ids():
    _fresh_db()
    from app import config, db, seed
    s = config.load()
    db.init(s)
    with db.connection() as conn:
        out = seed.seed(conn, s.today, PASSWORD)
    return out


@pytest.fixture(scope="session")
def client(ids):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        r = c.post("/api/auth/login", json={"email": "asha.patel@example.com", "password": PASSWORD})
        assert r.status_code == 200, r.text
        c.headers["Authorization"] = "Bearer " + r.json()["tokens"]["access_token"]
        yield c


@pytest.fixture
def boot(client):
    def get(building=None):
        r = client.get("/api/bootstrap" + (f"?building={building}" if building else ""))
        assert r.status_code == 200, r.text
        return r.json()
    return get


def find(D, key, **match):
    return next((r for r in D["records"][key] if all(r.get(k) == v for k, v in match.items())), None)
