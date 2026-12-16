"""Give three example users a password on the LOCAL dev database, for the role checks in cmms.e2e.js
(the same way backend/tests/test_roles.py signs them in). Refuses any database that is not the local one.
Lee Morgan is a technician (job title), Tom Reilly is staff, Sam Okafor is a viewer (Hoistra access role 'consultant').
Run from backend/:  uv run --python 3.12 python ../e2e/local_logins.py   (with .env loaded)."""
import os
import sys
from urllib.parse import urlparse

import psycopg

from app import auth, config

url = config.plain_dsn(os.environ.get("CMMS_DATABASE_URL", ""))
u = urlparse(url)
if u.hostname not in ("127.0.0.1", "localhost") or u.port != 55432:
    sys.exit("Refusing: not the local database.")
pw = os.environ.get("CMMS_SEED_ADMIN_PASSWORD") or ""
if len(pw) < 12:
    sys.exit("Set CMMS_SEED_ADMIN_PASSWORD in .env.")
with psycopg.connect(url) as c:
    for email, access in [("lee.morgan@example.com", None), ("tom.reilly@example.com", None), ("sam.okafor@example.com", "consultant")]:
        c.execute("UPDATE plenum_cafm.users SET password_hash = %s, access_role = %s WHERE email = %s", (auth.hash_password(pw), access, email))
print("local logins ready")
