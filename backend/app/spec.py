"""Constants the rules and the screens share: required fields, certificate types and their registers, checklists."""
from __future__ import annotations

PRIMARY_USE = ["Commercial", "Residential", "Retail", "Mixed", "Industrial", "Logistics", "Hospital", "Hotel", "Education", "Laboratory", "Leisure", "Other"]

# Fields that must be filled before a record is saved. The building comes first, so everything sits in the right building.
REQ = {
    "building": ["name"], "asset": ["name", "building"], "part": ["name"], "meter": ["name", "building", "utility"],
    "ppm": ["title", "asset", "frequency", "nextDue"], "wo": ["title", "building"], "request": ["title", "building"],
    "vendor": ["name"], "cert": ["type", "holder", "expires"], "po": ["part", "quantity", "vendor"], "team": ["name"], "person": ["name", "email"],
}

LABELS = {
    "building": {"name": "Name", "code": "Building code", "primaryUse": "Primary use", "floors": "Floors", "gfa": "Gross area (sq ft)"},
    # What Hoistra shows about each record, so nothing added here reads as a dash there. Places (space, section) are picked, see PLACE_FIELDS.
    "asset": {"name": "Asset name", "building": "Building", "tag": "Asset code", "category": "Category", "location": "Space", "status": "Status", "vendor": "Maintained by",
              "criticality": "Criticality", "parent": "Parent asset", "manufacturer": "Manufacturer", "model": "Model", "serial": "Serial number",
              "installed": "Installation date", "warranty": "Warranty expiry", "notes": "Notes", "condition": "Condition grade", "replacement": "Replacement value", "life": "Design life (years)"},
    "part": {"name": "Part name", "partNo": "Part code", "asset": "Fits asset", "quantity": "Stock quantity", "minQuantity": "Reorder level", "unitCost": "Unit price",
             "vendor": "Supplier", "uom": "Unit of measure", "store": "Bin number", "description": "Description", "maxQuantity": "Maximum stock", "warrantyMonths": "Warranty (months)"},
    "meter": {"name": "Meter name", "building": "Building", "asset": "Asset", "utility": "Meter type", "mpan": "MPAN / MPRN", "triggerAbove": "Alert level", "readIn": "Readings are taken in", "serial": "Meter serial number", "tariff": "Tariff per kWh"},
    "ppm": {"title": "Description", "asset": "Asset", "frequency": "Frequency", "nextDue": "Next due date", "vendor": "Vendor", "maintType": "Maintenance type",
            "statutory": "Statutory", "certType": "Certificate it renews", "endsOn": "Ends on", "code": "PPM reference", "contract": "Under contract", "hours": "Hours per visit"},
    "wo": {"title": "Title", "building": "Building", "asset": "Asset", "description": "Description", "priority": "Priority", "due": "SLA due", "vendor": "Assigned vendor",
           "assignee": "Assigned technician", "team": "Assigned team", "maintType": "Maintenance type", "status": "Status", "ppm": "Maintenance plan", "cost": "Actual cost", "estimate": "Estimated cost", "kind": "Type of request", "scheduled": "Scheduled for", "requester": "Requested by", "requesterEmail": "Requester email", "requesterPhone": "Requester phone"},
    # wo "status" is shown but never saved from the form: it moves only through approve-wo, reject-wo, start-wo, complete-wo and reopen-wo.
    # A ticket's decision (Pending / Approved / Rejected) changes only through Approve and Reject, so it is not a form field.
    "request": {"title": "Title", "building": "Building", "asset": "Asset", "raisedBy": "Requested by", "priority": "Priority", "raised": "Reported at"},
    "vendor": {"name": "Vendor name", "code": "Vendor code", "trade": "Trade", "contact": "Contact name", "email": "Contact email", "phone": "Phone", "address": "Address",
               "city": "City", "postcode": "Postal code", "website": "Website", "accreditation": "Accreditation", "country": "Country", "buildings": "Buildings served"},
    "cert": {"type": "Certificate type", "holder": "Scope", "building": "Building", "asset": "Asset", "vendor": "Vendor", "certNo": "Certificate number", "issued": "Issue date",
             "expires": "Expiry date", "issuer": "Issuer", "inspector": "Inspector name", "accreditation": "Inspector accreditation number", "result": "Result", "defects": "Defects found", "remedial": "Remedial actions", "remedialStatus": "Remedial status", "rating": "Energy rating", "score": "Energy score", "state": "State or region"},
    "po": {"part": "Part", "quantity": "Quantity", "vendor": "Supplier", "status": "Status", "notes": "Notes"},
    "team": {"name": "Full name", "description": "Role"},
    "person": {"name": "Full name", "email": "Email", "role": "Role", "team": "Team", "phone": "Phone", "code": "Personnel code"},
}

NUMBER_FIELDS = {"building": ["floors", "gfa"], "part": ["quantity", "minQuantity", "maxQuantity", "unitCost", "warrantyMonths"], "meter": ["triggerAbove", "tariff"], "wo": ["cost", "estimate"],
                 "po": ["quantity"], "asset": ["condition", "replacement", "life"], "ppm": ["hours"], "cert": ["score"]}
DATE_FIELDS = {"asset": ["installed", "warranty"], "ppm": ["nextDue", "endsOn"], "wo": ["due", "scheduled"], "request": ["raised"], "cert": ["issued", "expires"]}
LINKS = {
    "asset": {"building": "building", "vendor": "vendor", "parent": "asset"},
    "part": {"asset": "asset", "vendor": "vendor"},
    "meter": {"building": "building", "asset": "asset"},
    "ppm": {"asset": "asset", "vendor": "vendor"},
    "wo": {"building": "building", "asset": "asset", "vendor": "vendor", "assignee": "person", "team": "team", "ppm": "ppm", "request": "request", "meter": "meter", "cert": "cert"},
    "request": {"building": "building", "asset": "asset"},
    "cert": {"building": "building", "asset": "asset", "vendor": "vendor", "wo": "wo"},
    "po": {"part": "part", "vendor": "vendor"},
    "person": {"team": "team"},
}

CHECKLISTS = {
    "HVAC": ["Isolate and lock off", "Inspect belts and bearings", "Change filters, record pressure drop", "Check for leaks, noise and vibration", "Return to service and log"],
    "Cooling": ["Isolate and lock off", "Check refrigerant pressures", "Leak test and record", "Clean condenser", "Return to service and log"],
    "Lifts": ["Check machine room and controller", "Door locks, edges and interlocks", "Safety gear and brake test", "Emergency communication", "Issue report of thorough examination"],
    "Fire safety": ["Operate one call point per zone", "Confirm sounders and panel indication", "Check standby battery", "Log the test and reset the panel"],
    "Heating": ["Visual inspection and flue", "Gas tightness test", "Combustion analysis", "Safety devices", "Issue gas safety record"],
    "Electrical": ["Isolate and prove dead", "Inspect and test", "Record results", "Restore supply"],
    "Plumbing": ["Isolate", "Inspect seals and valves", "Test and record"],
}
