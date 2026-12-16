"""Words the screens show, and the values stored in the UDR. Reading is forgiving (any spelling Hoistra or an
import may have written); writing always stores one canonical value."""
from __future__ import annotations

import re

# A work order moves Awaiting approval → Approved → In progress → Completed; an administrator can reject it while it
# waits or once approved. Rejected is stored as cancelled with approval_type 'rejected' and the reason in solution.
WO_STATUS = {"Awaiting approval": "pending_approval", "Approved": "open", "In progress": "in_progress", "Completed": "completed", "Rejected": "cancelled"}
WO_ACTIVE = ("Awaiting approval", "Approved", "In progress")
WO_REJECTED_APPROVAL = "rejected"  # work_orders.approval_type on a rejected order
WO_STATUS_READ = {
    "pending": "Awaiting approval", "pending_approval": "Awaiting approval", "awaiting_approval": "Awaiting approval", "draft": "Awaiting approval",
    "submitted": "Awaiting approval", "preparing": "Awaiting approval", "on_hold": "Awaiting approval", "onhold": "Awaiting approval",
    "hold": "Awaiting approval", "paused": "Awaiting approval", "waiting": "Awaiting approval", "awaiting_parts": "Awaiting approval",
    "open": "Approved", "new": "Approved", "assigned": "Approved", "scheduled": "Approved", "approved": "Approved", "prepared": "Approved", "raised": "Approved",
    "in_progress": "In progress", "inprogress": "In progress", "active": "In progress", "started": "In progress", "attended": "In progress",
    "completed": "Completed", "complete": "Completed", "closed": "Completed", "done": "Completed", "resolved": "Completed", "finished": "Completed",
    "cancelled": "Rejected", "canceled": "Rejected", "rejected": "Rejected", "void": "Rejected",
}
# Kinds of file on a work order (attach-wo-file), on its completion proof (complete-wo), and on an asset (attach-asset-doc).
WO_FILE_KINDS = {"site_clearance": "Site clearance", "police_clearance": "Police clearance", "vendor_prequalification": "Vendor prequalification",
                 "permit": "Permit", "other": "Other document"}
PROOF_KINDS = {"inspection_report": "Inspection report", "photo": "Photo", "other": "Other document"}
PROOF_REVIEWERS = ("Vendor", "Facility manager")
ASSET_DOC_KINDS = ("Certificate", "Warranty document", "Spec sheet", "Manual", "Photo", "Other")
PPM_ENDS_TRIGGER = "cmms_ends_on"  # schedule_triggers.trigger_type of the row that holds a PPM's end date
# Hoistra scores critical as P1, high as P2, medium as P3 and low as P4 (engines/contract_performance/scoring.py), and imported jobs carry P1 to P4.
PRIORITY = {"Critical": "critical", "High": "high", "Medium": "medium", "Low": "low"}
PRIORITY_READ = {"critical": "Critical", "emergency": "Critical", "p1": "Critical", "1": "Critical", "high": "High", "urgent": "High", "p2": "High", "2": "High",
                 "medium": "Medium", "normal": "Medium", "p3": "Medium", "3": "Medium", "routine": "Medium", "low": "Low", "p4": "Low", "4": "Low", "planned": "Low"}
ASSET_STATUS = {"Active": "active", "Inactive": "inactive", "Out of service": "out_of_service"}
ASSET_STATUS_READ = {"active": "Active", "in service": "Active", "in_service": "Active", "operational": "Active",
                     "inactive": "Inactive", "standby": "Inactive", "decommissioned": "Inactive", "disposed": "Inactive",
                     "out_of_service": "Out of service", "out of service": "Out of service", "faulty": "Out of service", "down": "Out of service"}
REQUEST_STATUS = {"Pending": "pending", "Approved": "approved", "Rejected": "rejected"}
REQUEST_STATUS_READ = {"pending": "Pending", "new": "Pending", "open": "Pending", "submitted": "Pending",
                       "approved": "Approved", "converted": "Approved", "accepted": "Approved",
                       "rejected": "Rejected", "declined": "Rejected", "cancelled": "Rejected"}
PO_STATUS = {"Draft": "draft", "Awaiting approval": "awaiting_approval", "Approved": "approved", "Received": "received", "Rejected": "rejected"}
PO_STATUS_READ = {v: k for k, v in PO_STATUS.items()} | {"pending": "Awaiting approval", "submitted": "Awaiting approval", "ordered": "Approved", "complete": "Received", "closed": "Received"}
CERT_SCOPE = {"Building": "Building", "Vendor": "Vendor"}  # Hoistra stores title case
# Months, as every plan in Hoistra's database is kept. The name on the right is how Hoistra writes it on a PPM visit.
FREQ = {"Weekly": ("weeks", 1), "Fortnightly": ("weeks", 2), "Monthly": ("months", 1), "Two-monthly": ("months", 2), "Quarterly": ("months", 3), "Four-monthly": ("months", 4),
        "6-monthly": ("months", 6), "Annual": ("months", 12), "Two-yearly": ("months", 24), "Five-yearly": ("months", 60)}
FREQ_VISIT = {"6-monthly": "Six-monthly"}
CRITICALITY = {"Critical": "critical", "High": "high", "Medium": "medium", "Low": "low"}
CRITICALITY_READ = {"critical": "Critical", "high": "High", "l1": "High", "medium": "Medium", "med": "Medium", "l2": "Medium", "low": "Low", "l3": "Low"}
CERT_RESULTS = ("Pass", "Satisfactory", "Advisory", "Unsatisfactory", "Fail")
CERT_RESULTS_OPEN = ("Advisory", "Unsatisfactory", "Fail")  # these open a remedial in Hoistra
REMEDIAL = ("Open", "In Progress", "Closed")
REQUEST_TYPES = {"Repair": "repair", "Maintenance": "maintenance", "Inspection": "inspection", "Installation": "installation"}

# A request (a ticket) lives in plenum_cafm.work_orders with wo_type 'request', so Hoistra sees it with the other jobs.
# Its decision uses words Hoistra already understands: pending_approval while it waits, closed once approved
# (approved_at set, solution names the work order made from it), cancelled when rejected (solution holds the reason).
# The ticket itself is Open until it is rejected or its work order is completed or rejected (closed_at set).
REQUEST_WO_TYPE = "request"
REQUEST_WRITE = {"Pending": "pending_approval", "Approved": "closed", "Rejected": "cancelled"}


def request_status_read(w: dict) -> str:
    st = str(w.get("status") or "").lower()
    if st in ("cancelled", "canceled", "rejected", "declined"):
        return "Rejected"
    if w.get("approved_at") or st in ("approved", "closed", "completed", "converted"):
        return "Approved"
    return "Pending"


# Hoistra's human-verification record (engines/compliance/human_verification.py OUTCOMES).
VERIFY_WRITE = {"confirmed": {"status": "human_verified", "verified": True},
                "not_found": {"status": "human_not_found", "verified": False},
                "mismatch": {"status": "human_mismatch", "verified": False}}
VERIFY_READ = {"human_verified": "confirmed", "human_confirmed": "confirmed", "verified": "confirmed", "confirmed": "confirmed",
               "human_not_found": "not_found", "not_found": "not_found", "human_mismatch": "mismatch", "mismatch": "mismatch"}

# Hoistra's certificate status ladder (engines/compliance/lifecycle.py).
def cert_status(days_to_expiry: int | None) -> str:
    if days_to_expiry is None:
        return "Not on record"
    d = days_to_expiry
    if d < 0:
        return "Lapsed"
    if d <= 7:
        return "Critical"
    if d <= 30:
        return "Overdue"
    if d <= 60:
        return "Due for Renewal"
    if d <= 90:
        return "Expiring Soon"
    return "Current"


def norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def read(table: dict, value, default: str = "") -> str:
    if value is None or value == "":
        return default
    v = str(value).strip()
    return table.get(v.lower()) or table.get(v.lower().replace("-", "_").replace(" ", "_")) or table.get(norm(v)) or default or v


def freq_read(ftype, fval) -> str:
    t = str(ftype or "").lower().strip()
    try:
        n = int(fval or 1)
    except (TypeError, ValueError):
        n = 1
    words = {"weekly": ("weeks", 1), "fortnightly": ("weeks", 2), "biweekly": ("weeks", 2), "monthly": ("months", 1), "bimonthly": ("months", 2), "quarterly": ("months", 3), "quarter": ("months", 3 * n),
             "halfyearly": ("months", 6), "sixmonthly": ("months", 6), "annual": ("months", 12), "annually": ("months", 12), "yearly": ("months", 12), "biennial": ("months", 24), "fiveyearly": ("months", 60)}
    key = t.replace("-", "").replace(" ", "")
    if key in words:
        unit, k = words[key]
    elif t.startswith("week"):
        unit, k = "weeks", n
    elif t.startswith("month"):
        unit, k = "months", n
    elif t.startswith(("year", "annual")):
        unit, k = "months", 12 * n
    elif t.startswith("day"):
        unit, k = ("weeks", n // 7) if n % 7 == 0 else ("days", n)
    else:
        return str(ftype or "") if ftype else "Annual"
    return next((name for name, f in FREQ.items() if f == (unit, k)), f"Every {k} {unit}")
