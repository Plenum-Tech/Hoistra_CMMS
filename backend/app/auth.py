"""Who is calling, and what they may do.

Two modes (CMMS_AUTH_MODE):
  hoistra  (default) Sign-in is Hoistra's. The CMMS holds no password and no token secret: it passes the
           caller's bearer token to Hoistra's GET /api/auth/me, exactly like Hoistra's own services do, and
           takes the company, buildings and pages from the answer. Login/refresh/logout are passed through.
  local    For a local database and the test suite only. Passwords are checked against
           plenum_cafm.users.password_hash with bcrypt (the same hashing Hoistra uses), and the CMMS signs its
           own short-lived token with CMMS_JWT_SECRET.
"""
from __future__ import annotations

import os
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import bcrypt
import httpx
import jwt

from . import db

# Hoistra pages (engines/auth/pages.py) that cover each CMMS page.
PAGE_OF = {"buildings": "buildings", "assets": "assets", "energy": "energy", "asset-wos": "ops", "parts": "assets", "work-orders": "ops",
           "planned": "ops", "requests": "ops", "compliance": "compliance", "vendors": "vendors"}
ENTITY_PAGE = {"building": "buildings", "asset": "assets", "part": "assets", "meter": "energy", "ppm": "ops", "wo": "ops", "request": "ops",
               "vendor": "vendors", "cert": "compliance", "po": "assets", "person": None, "team": None}


@dataclass
class Principal:
    user_id: str
    email: str
    name: str
    org_id: str
    platform_role: str = "user"
    access_role: str | None = None
    building_ids: list[str] | None = None  # None means every building in the company
    pages: list[str] | None = None  # None means every page
    selected_building_id: str | None = None
    buildings: list[dict] = field(default_factory=list)
    # Hoistra's answer to the scope bar's headers (/api/auth/me scope_building_ids); has_scope says /me sent one.
    scope_building_ids: list[str] | None = None
    has_scope: bool = False
    job_title: str | None = None  # read by rbac.role_of, never written

    @property
    def is_superadmin(self) -> bool:
        return self.platform_role == "superadmin"

    @property
    def is_admin(self) -> bool:
        return self.platform_role in ("admin", "superadmin")

    def may_page(self, page: str | None) -> bool:
        return page is None or self.pages is None or page in self.pages

    def may_write(self, entity: str) -> bool:
        if entity in ("team", "person"):
            return self.is_admin
        return self.may_page(ENTITY_PAGE.get(entity))

    def public(self) -> dict:
        return {"id": self.user_id, "email": self.email, "name": self.name, "organizationId": self.org_id, "role": self.platform_role,
                "accessRole": self.access_role, "buildingIds": self.building_ids, "pages": self.pages, "selectedBuildingId": self.selected_building_id,
                "isAdmin": self.is_admin}


class AuthError(Exception):
    def __init__(self, message: str = "Sign in to continue.", status: int = 401):
        super().__init__(message)
        self.status = status


MODE = os.environ.get("CMMS_AUTH_MODE", "hoistra").strip().lower()
HOISTRA_URL = os.environ.get("CMMS_HOISTRA_AUTH_URL") or os.environ.get("OPERATIONS_INTELLIGENCE_BASE_URL", "http://127.0.0.1:8009")
CACHE_SECONDS = 60
_cache: dict[str, tuple[float, Principal]] = {}


def _principal_from_me(me: dict) -> Principal:
    """Hoistra answers {"ok": true, "user": {...}, "session_id": ...}: everything about the person is inside "user".

    For Hoistra, building_ids or pages of null means unrestricted and a list means only those. A limit that is missing
    altogether is read as "nothing" for anyone but an administrator, so a change in Hoistra's answer can never widen
    what a person sees. scope_organization_id is the company in view: a superadmin's chosen one, else their own."""
    u = me.get("user") or me
    role = str(u.get("role") or u.get("platform_role") or "user").strip().lower()
    admin = role in ("admin", "superadmin")

    def limit(key: str) -> list[str] | None:
        if key not in u:
            return None if admin else []
        return None if u[key] is None else [str(x) for x in u[key]]

    return Principal(user_id=str(u.get("id") or ""), email=u.get("email") or "", name=u.get("full_name") or u.get("name") or u.get("email") or "",
                     org_id=str(u.get("scope_organization_id") or u.get("organization_id") or ""), platform_role=role,
                     access_role=u.get("access_role"), building_ids=limit("building_ids"), pages=limit("pages"),
                     selected_building_id=u.get("selected_building_id"), buildings=u.get("buildings") or [],
                     scope_building_ids=[str(b) for b in u["scope_building_ids"]] if u.get("scope_building_ids") is not None else None,
                     has_scope="scope_building_ids" in u, job_title=u.get("job_title") or None)


def from_token(token: str, scope_headers: dict[str, str] | None = None, *, jwt_secret: str = "", algorithm: str = "HS256") -> Principal:
    if not token:
        raise AuthError()
    if MODE == "local":
        return _local_principal(token, jwt_secret, algorithm)
    key = token + "|" + "|".join(f"{k}={v}" for k, v in sorted((scope_headers or {}).items()))
    hit = _cache.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    try:
        r = httpx.get(HOISTRA_URL.rstrip("/") + "/api/auth/me", headers={"Authorization": "Bearer " + token} | (scope_headers or {}), timeout=10)
    except httpx.HTTPError as e:
        raise AuthError(f"Hoistra sign-in service is not reachable ({type(e).__name__}).", 503)
    if r.status_code in (401, 403):
        raise AuthError("Your session has ended. Sign in again.", 401)
    if r.status_code >= 400:
        raise AuthError(f"Hoistra sign-in service answered {r.status_code}.", 503)
    p = _principal_from_me(r.json())
    if not p.org_id:
        raise AuthError("Your account is not in a company yet.", 403)
    _cache[key] = (time.time() + CACHE_SECONDS, p)
    return p


def hoistra_passthrough(path: str, body: dict | None, token: str | None = None) -> tuple[int, dict]:
    """Login, refresh and logout go to Hoistra unchanged, so the CMMS never sees how sessions are kept."""
    headers = {"Authorization": "Bearer " + token} if token else {}
    try:
        r = httpx.post(HOISTRA_URL.rstrip("/") + "/api/auth/" + path, json=body or {}, headers=headers, timeout=15)
    except httpx.HTTPError as e:
        return 503, {"detail": f"Hoistra sign-in service is not reachable ({type(e).__name__})."}
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"detail": r.text[:300]}


# ------------------------------------------------------------------ local mode (local database and tests)
def _norm_pw(pw: str) -> bytes:
    return unicodedata.normalize("NFKC", pw).encode("utf-8")[:72]


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(_norm_pw(pw), bcrypt.gensalt(rounds=12)).decode("ascii")


def check_password(pw: str, stored: str) -> bool:
    if not stored or not stored.startswith("$2"):
        return False
    try:
        return bcrypt.checkpw(_norm_pw(pw), stored.encode("utf-8"))
    except ValueError:
        return False


def local_login(email: str, password: str, secret: str, algorithm: str) -> dict:
    with db.connection(read_only=True) as conn:
        u = conn.execute(f"SELECT * FROM {db._schema}.users WHERE lower(email) = lower(%s) AND NOT is_group LIMIT 1", (email or "",)).fetchone()
    if not u or (u.get("status") or "active") not in ("active", "pending_verification") or not check_password(password or "", u["password_hash"]):
        raise AuthError("That email and password do not match an account.", 401)
    return {"ok": True, "user": {"id": str(u["id"]), "email": u["email"], "full_name": u["full_name"]}, "tokens": _local_tokens(str(u["id"]), secret, algorithm)}


ACCESS_HOURS = 8
REFRESH_DAYS = 14


def _local_tokens(user_id: str, secret: str, algorithm: str) -> dict:
    """An access token and a refresh token, the same pair Hoistra's sign-in returns. The screens keep the access token in
    memory and the refresh token in localStorage, so a reload signs back in through /api/auth/refresh as it does on Hoistra."""
    now = datetime.now(timezone.utc)
    access = jwt.encode({"sub": user_id, "typ": "access", "iat": now, "exp": now + timedelta(hours=ACCESS_HOURS)}, secret, algorithm=algorithm)
    refresh = jwt.encode({"sub": user_id, "typ": "refresh", "iat": now, "exp": now + timedelta(days=REFRESH_DAYS), "jti": os.urandom(12).hex()}, secret, algorithm=algorithm)
    return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": ACCESS_HOURS * 3600}


def local_refresh(refresh_token: str, secret: str, algorithm: str) -> dict:
    """Local mode only: exchange a refresh token for a new pair. Stateless (nothing is revoked server-side), which is
    acceptable for a local database; in production sign-in is Hoistra's and refresh is passed through to it."""
    try:
        claims = jwt.decode(refresh_token or "", secret, algorithms=[algorithm], options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError:
        raise AuthError("Your session has ended. Sign in again.", 401)
    if claims.get("typ") != "refresh":
        raise AuthError("Your session has ended. Sign in again.", 401)
    with db.connection(read_only=True) as conn:
        u = conn.execute(f"SELECT * FROM {db._schema}.users WHERE id::text = %s AND NOT is_group", (claims["sub"],)).fetchone()
    if not u or (u.get("status") or "active") not in ("active", "pending_verification"):
        raise AuthError("Your session has ended. Sign in again.", 401)
    return {"ok": True, "user": {"id": str(u["id"]), "email": u["email"], "full_name": u["full_name"]}, "tokens": _local_tokens(str(u["id"]), secret, algorithm)}


def _local_principal(token: str, secret: str, algorithm: str) -> Principal:
    try:
        claims = jwt.decode(token, secret, algorithms=[algorithm], options={"require": ["exp", "iat", "sub"]})
    except jwt.PyJWTError:
        raise AuthError("Your session has ended. Sign in again.", 401)
    if claims.get("typ") != "access":
        raise AuthError()
    with db.connection(read_only=True) as conn:
        u = conn.execute(f"SELECT * FROM {db._schema}.users WHERE id::text = %s", (claims["sub"],)).fetchone()
        if not u or (u.get("status") or "active") not in ("active", "pending_verification"):
            raise AuthError()
        role = u.get("platform_role") or "user"
        bids = None
        if role not in ("admin", "superadmin") and db.has_table(conn, "user_buildings"):
            rows = conn.execute(f"SELECT building_id FROM {db._schema}.user_buildings WHERE user_id = %s", (u["id"],)).fetchall()
            bids = [str(r["building_id"]) for r in rows] if rows else None
    return Principal(user_id=str(u["id"]), email=u["email"], name=u["full_name"], org_id=str(u["organization_id"]), platform_role=role,
                     access_role=u.get("access_role"), building_ids=bids, pages=list(u["allowed_pages"]) if u.get("allowed_pages") else None,
                     selected_building_id=str(u["selected_building_id"]) if u.get("selected_building_id") else None,
                     job_title=u.get("job_title") or u.get("role") or None)
