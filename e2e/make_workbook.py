"""An example workbook for the browser check, shaped like the exports other systems make."""
import sys
from datetime import date, timedelta

import openpyxl

wb = openpyxl.Workbook()
wb.remove(wb.active)
done = date.today() - timedelta(days=20)
for name, rows in {
    "README": [["Upload this file"]],
    "Work_Orders": [["wo_code", "asset_code", "title", "status", "priority", "wo_type", "reported_at", "completed_at"]]
    + [[f"LG-{i}", "WB-1", f"Legacy job {i}", "Closed", "P3", "Corrective", (done - timedelta(days=2)).isoformat(), done.isoformat()] for i in range(1000)],
    "Assets": [["Asset register"], ["asset_code", "asset_name", "building_code", "maintained_by", "warranty_expiry"], ["WB-1", "Workbook lift 1", "BG-X", "Workbook Lifts", "03/04/2029"], ["WB-2", "Workbook lift 2", "BG-X", "Workbook Lifts", "05/06/2029"]],
    "Vendors": [["vendor_code", "vendor_name", "trade"], ["WBL", "Workbook Lifts", "Lifts"]],
    "Meter_Readings": [["meter_ref", "consumption_kwh"], ["M-1", 12]],
}.items():
    ws = wb.create_sheet(name)
    for r in rows:
        ws.append(r)
wb.save(sys.argv[1])
