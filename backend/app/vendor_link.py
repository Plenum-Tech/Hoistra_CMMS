"""A link that lets a vendor work one job's SOP without an account.

Staff make it on a work order and send it to the vendor. It opens that job alone: the vendor reads what and where, chooses
the SOP they follow or writes a new one, and ticks its steps. It approves, completes and changes nothing else. The link is
signed, lasts 14 days, and stops at once when the job is completed, rejected or given to another vendor.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from . import rules, sops
from .auth import AuthError
from .rules import Actor, Refused
from .store import Store

DAYS = 14
OPEN = ("Approved", "In progress")
GONE = "This link no longer works. Ask the company that sent it for a new one."


def _key(files_dir: str) -> bytes:
    """CMMS_LINK_SECRET, else a key this server makes once and keeps beside its files, so links outlive a restart."""
    env = os.environ.get("CMMS_LINK_SECRET")
    if env:
        return hashlib.sha256(b"vendor-link:" + env.encode()).digest()
    p = Path(files_dir) / ".link-key"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            with os.fdopen(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(secrets.token_bytes(32))
        except FileExistsError:
            pass
    return p.read_bytes()


def _sign(files_dir: str, body: str) -> str:
    return hmac.new(_key(files_dir), body.encode(), hashlib.sha256).hexdigest()


def make(files_dir: str, org: str, wo: dict) -> tuple[str, int]:
    until = int(time.time()) + DAYS * 86400
    body = base64.urlsafe_b64encode(json.dumps({"o": org, "w": wo["id"], "v": wo["vendor"], "x": until}).encode()).decode().rstrip("=")
    return f"{body}.{_sign(files_dir, body)}", until


def read(files_dir: str, token: str) -> dict:
    body, _, sig = (token or "").partition(".")
    if not sig or not hmac.compare_digest(_sign(files_dir, body), sig):
        raise AuthError(GONE, 403)
    d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if d["x"] < time.time():
        raise AuthError(GONE, 403)
    return d


def job(st: Store, d: dict) -> dict:
    """The work order this link is for, while it is still this vendor's to do."""
    w = st.get("wo", d["w"]) or {}
    if w.get("status") not in OPEN or w.get("vendor") != d["v"] or rules.wo_blocked(st, w):
        raise AuthError(GONE, 403)
    return w


def view(st: Store, d: dict, company: str) -> dict:
    w = job(st, d)
    b, a = st.get("building", w.get("building")) or {}, st.get("asset", w.get("asset")) or {}
    lib = sops.list_sops(st.conn, st.org)
    return {"company": company, "vendor": (st.get("vendor", w["vendor"]) or {}).get("name", ""), "ref": w["ref"], "title": w["title"], "description": w.get("description") or "",
            "status": w["status"], "priority": w.get("priority") or "", "due": w.get("due") or "", "building": b.get("name", ""), "city": b.get("city", ""), "asset": a.get("name", ""),
            "steps": [{"t": t["t"], "done": bool(t.get("done"))} for t in w.get("tasks", [])], "sop": w.get("sop") or "",
            "sops": [{"id": x["id"], "name": x["name"], "steps": len(x.get("steps") or [])} for x in lib], "until": d["x"]}


def use_sop(st: Store, d: dict, body: dict) -> dict:
    """The vendor chooses an SOP from the library, or writes a new one, which goes into the library first."""
    w = job(st, d)
    actor = Actor(None, "Vendor " + (st.get("vendor", w["vendor"]) or {}).get("name", ""), "vendor")
    new = body.get("new")
    sid = sops.save_sop(st, actor, {"name": new.get("name"), "steps": new.get("steps")})["id"] if isinstance(new, dict) else str(body.get("sop") or "")
    if not sid:
        raise rules.ValidationError({"sop": "Choose an SOP, or write a new one."})
    return sops.apply_to_wo(st, actor, w["id"], sid)


def tick(st: Store, d: dict, body: dict) -> dict:
    w = job(st, d)
    try:
        i = int(body.get("index"))
    except (TypeError, ValueError) as e:
        raise Refused("That step is not on the job.") from e
    return rules.task_toggle(st, Actor(None, "Vendor", "vendor"), w["id"], i, bool(body.get("done")))
