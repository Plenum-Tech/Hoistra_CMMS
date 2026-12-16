"""CMMS roles: what each person may do, worked out from what Hoistra already holds about them.

The CMMS never changes anyone's sign-in, role or page access; those stay in Hoistra's Users & access. It reads:
platform_role, access_role (Hoistra's labels: portfolio_management, property_manager, general_user,
compliance_officer, consultant) and the job title. Page access (allowed_pages) still narrows every write.

    admin              platform role admin or superadmin                    everything
    facility manager   access role property_manager, portfolio_management   approves work orders and purchase orders over the
                       or facility_manager                                  limit; adds and edits everything; no deletes
    technician         access role technician, or no access role and a      sees everything, raises tickets, works the jobs
                       job title naming a trade (technician, engineer, ...) assigned to them or their team
    viewer             access role consultant, viewer or vendor             reads only
    staff              anyone else (general_user, compliance_officer, none) adds and edits on their pages; no approvals

"technician", "facility_manager", "viewer" and "vendor" are not Hoistra access roles yet; the CMMS reads them so that
Hoistra can add them without a CMMS change. Vendors are read-only until vendor accounts are decided (decision 5).
"""
from __future__ import annotations

import re
from typing import Any

from .auth import AuthError, Principal
from .store import Store

ADMIN, MANAGER, TECHNICIAN, VIEWER, STAFF = "admin", "facility_manager", "technician", "viewer", "staff"
LABEL = {ADMIN: "Administrator", MANAGER: "Facility manager", TECHNICIAN: "Technician", VIEWER: "Viewer", STAFF: "Staff"}
MANAGER_ACCESS = {"property_manager", "portfolio_management", "facility_manager"}
VIEWER_ACCESS = {"consultant", "viewer", "vendor"}
TRADE = re.compile(r"\b(technician|engineer|electrician|plumber|fitter|mechanic|handyman|operative|tech)\b", re.I)

# What a technician may do, and only on a work order assigned to them or their team.
TECH_WO_ACTIONS = {"start-wo", "complete-wo", "log-time", "add-update", "toggle-task", "add-task", "issue-part", "attach-wo-file", "use-checklist", "apply-sop"}
# And, on any meter they can see: a reading taken on a walk round. A new SOP, written before it is put on their job.
TECH_OTHER_ACTIONS = {"add-reading", "create-sop"}
# Actions that decide rather than do.
DECIDE_ACTIONS = {"approve-wo", "reject-wo", "reopen-wo", "approve-request", "reject-request"}


def role_from(platform_role: str | None, access_role: str | None, job_title: str | None) -> str:
    if platform_role in ("admin", "superadmin"):
        return ADMIN
    access = (access_role or "").strip().lower()
    if access in MANAGER_ACCESS:
        return MANAGER
    if access in VIEWER_ACCESS:
        return VIEWER
    if access == TECHNICIAN or (not access and TRADE.search(job_title or "")):
        return TECHNICIAN
    return STAFF


def role_of(p: Principal) -> str:
    return role_from(p.platform_role, p.access_role, p.job_title)


def public(p: Principal) -> dict:
    r = role_of(p)
    return {"role": r, "label": LABEL[r], "canDecide": r in (ADMIN, MANAGER), "canDelete": r == ADMIN, "readOnly": r == VIEWER,
            "worksOwnJobsOnly": r == TECHNICIAN}


def _no(msg: str) -> None:
    raise AuthError(msg, 403)


def check_record(p: Principal, entity: str, op: str) -> None:
    """op: create, update or delete. Page access is checked separately (Principal.may_write)."""
    r = role_of(p)
    if r == VIEWER:
        _no("Your account can read the CMMS but not change it.")
    if op == "delete" and r != ADMIN:
        _no("Only an administrator can delete records.")
    if r == TECHNICIAN and not (entity == "request" and op == "create"):
        _no("A technician raises tickets and works the jobs assigned to them; ask a facility manager for this change.")


def check_action(p: Principal, name: str, assigned_to_me: bool | None = None) -> None:
    """assigned_to_me: for a work order action, whether the job is assigned to this person or their team."""
    r = role_of(p)
    if r == VIEWER:
        _no("Your account can read the CMMS but not change it.")
    if name in DECIDE_ACTIONS and r not in (ADMIN, MANAGER):
        _no("Only a facility manager or an administrator can approve, reject or reopen.")
    if r == TECHNICIAN:
        if name not in TECH_WO_ACTIONS | TECH_OTHER_ACTIONS:
            _no("A technician works the jobs assigned to them; ask a facility manager for this.")
        if assigned_to_me is False:
            _no("This job is not assigned to you or your team.")


def check_admin_area(p: Principal, what: str) -> None:
    """Imports, adding buildings, people's private documents of others: administrators only."""
    if role_of(p) != ADMIN:
        _no(f"Only an administrator can {what}.")


def assigned(st: Store, p: Principal, wo_id: Any) -> bool:
    """The job is this person's: they are its technician, or it is assigned to a team they are in."""
    w = st.get("wo", wo_id)
    if not w:
        return False
    if w.get("assignee") == p.user_id:
        return True
    me = st.get("person", p.user_id) or {}
    return bool(w.get("team")) and w.get("team") == me.get("team")


def may_decide(p: Principal) -> bool:
    return role_of(p) in (ADMIN, MANAGER)
