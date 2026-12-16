# The CMMS and Hoistra's database

The CMMS has no database of its own. It reads and writes the same `plenum_cafm` tables as Hoistra AI.
A work order raised in the CMMS is a row in `plenum_cafm.work_orders`, and Hoistra sees it straight away.
The same is true the other way round, and for every other record type.

## What the CMMS touches

Only existing tables and columns. It creates no table and adds no column.
The one exception is the optional team table at the end of this page.

| What the CMMS calls it | Where it lives | Notes |
|---|---|---|
| Building | `buildings` | Scoped by `buildings.organization_id`. Adding one, signed in through Hoistra, calls Hoistra's own `POST /api/energy/buildings` with the user's token: Hoistra picks the code, makes the location, converts square metres to `gross_area_sqft` and writes its own audit row. CMMS Undo cannot remove a building made this way. Signed in locally (test database only), the CMMS applies the same rules itself and the add can be undone. The form is Hoistra's Hoist a building form: the use mix (uses and shares that add up to 100) is always asked for; the portfolio starts as the one chosen in the scope bar; the building code is Hoistra's next one (always sent, because Hoistra fails when it has to make one up on a database whose `organizations` has no `code`) unless a person types their own, which is refused if another building has it; the site is one this company's buildings already stand on (`sites` rows carry no company, so no others are offered). Editing uses the same form, floor area in square metres, and goes through Hoistra's `PATCH /api/energy/buildings/{id}`: only changed fields are sent, country and region always together, with the `updated_at` the form was opened on, so a change made meanwhile is refused and not overwritten. CMMS Undo cannot take back an edit Hoistra made. A building's documents are the `documents` rows with its `building_id`, whoever filed them. One added here takes a type from Hoistra's document register (`doc_type`: `contract`, `compliance_certificate`, `drawing` and so on; identity papers are left to a person's profile) and its note as `title`, the register having no column for a note. |
| Asset | `assets` | `category_id` → `asset_categories`. `space_id` → `spaces` (created by name if new). The vendor that maintains it is `vendor_id`, plus `vendor_name` and `maintained_by`. Its documents are `asset_documents` rows (`document_type` = Certificate, Warranty document, Spec sheet, Manual, Photo or Other; `document_id` → `documents`, whose `doc_type` becomes `asset:<kind>`). A certificate with an expiry is also a `compliance_certificates` row for the asset; a warranty document's expiry is `assets.warranty_expiry`. The note written on a document is the `documents.title`, and the document is filed on the asset's building (`documents.building_id`). Documents picked in the Add asset form are saved in the same change as the asset. |
| Floor, space, unit | `floors`, `spaces`, `units` | Picked in the asset and work order forms from the building's own lists. An asset points at a space (`assets.space_id`); the space carries its floor (`spaces.floor_id`). A work order keeps the floor in `floor_id`, the unit's code in `unit` and the space's name in `location`, the columns Hoistra has. The CMMS can add a floor or a space; it never adds a unit, because a unit needs rent, area and type that only the property team has. |
| Part | `spare_parts` | "Fits asset" uses the asset's bill of materials: one `bom_groups` row per asset (`description = 'cmms:asset:<asset id>'`), plus `bom_group_parts` and `spare_parts.bom_group_id`. Stock moves are `inventory_transactions`. |
| Meter | `energy_meters` | The table Hoistra's energy pages and `meter_readings` use. The name, unit and alert level are in `raw_metadata`. Readings are `meter_readings`. |
| Planned task | `maintenance_plans` | `vendor_id` and `statutory` are set. The certificate it renews is in `standard_reference`. Its one file is `document_id`. Its end date is a `schedule_triggers` row with `trigger_type = 'cmms_ends_on'` and the date in `next_due_date`; after that date it raises no more work orders. |
| SOP | `task_groups`, `scheduled_tasks` | One SOP is a `task_groups` row. Its steps are `scheduled_tasks` rows with `task_group_id` set and `maintenance_plan_id` empty. Steps a Hoistra maintenance plan owns are never touched. Applying an SOP to a work order copies its steps into `work_order_tasks` with `task_group_id` set, and sets `work_orders.task_group_id`. A planned task carries an SOP in `maintenance_plans.task_group_id`, and each work order it raises starts with that SOP's steps instead of the asset's checklist. An SOP that a planned task or work order still uses cannot be deleted. A work order's steps come from an SOP: one chosen from the library, or a new one written from inside the work order, which is saved to the library and then used. Whoever does the work may write a new SOP; editing and deleting one stay with staff. A vendor does the same through a link staff make on the work order (`/job.html`): signed, good for 14 days, one job only, and closed once the job is done or given to someone else. A work order is edited until it is completed or rejected; once approved, its vendor, technician and team change only through Reassign. |
| Work order | `work_orders` | New rows take Hoistra's `WO-000123` code from `work_order_code_seq`. Status is one of `pending_approval` (Awaiting approval, every new order), `open` (Approved), `in_progress`, `completed`, `cancelled` (Rejected: `approval_type = 'rejected'`, the reason in `solution`). Older values are read into those five words. `approved_at` is set on approval. Priority is one of `critical`, `high`, `medium`, `low`, which Hoistra shows as P1 to P4. The vendor is in both `assigned_vendor` and `vendor_id`. What raised the order is in `source` and `source_reference` (`cmms:request`, `cmms:meter` or `cmms:certificate`). Each status change is a `work_order_history` row. Files on the order are `work_order_attachments` rows whose `documents.doc_type` says what they are: `wo:<kind>` (site_clearance, police_clearance, vendor_prequalification, permit, other), `completion:<kind>` (proof of the work: inspection_report, photo, other; `documents.title` names who reviewed it) or `update` (a file on an update, named in the comment as `[attachment:<document_id>]`). Tasks, parts, comments, attachments and history go in `work_order_tasks`, `work_order_parts`, `work_order_comments`, `work_order_attachments` and `work_order_history`. The assignee is saved through `technicians`, because `assigned_technician` links there. A technician row is added for a Hoistra user who has none. The team, and time logged, go in `work_order_users`: one row per person per job, and further time adds to it. A blocked vendor used anyway sets `approval_type = 'blocked_vendor_override'`, with the reason in `special_requirements`. |
| Request (ticket) | `work_orders` with `wo_type = 'request'` | The decision uses words Hoistra already reads: `pending_approval` while waiting, `closed` once approved, `cancelled` when rejected. `approved_at` is set on approval. `solution` holds the work order it became, or the reason it was rejected. `closed_at` is set when it is rejected, or when the work order made from it is completed or rejected. |
| Vendor | `vendors`, `vendor_contacts`, `vendor_contracts`, `contract_documents` | `block_state`, `block_reason`, `block_date` and `blocked_accreditation_type` are kept in step with the vendor's own certificates. Contracts are `vendor_contracts` rows (`contract_document` = `/api/files/<id>`, `status = 'active'`). Other vendor documents are `contract_documents` rows with `relationship = 'vendor_document'` and `document_kind = 'other'`. |
| Certificate | `compliance_certificates` | `cert_scope` is `Building` or `Vendor`. `status` uses Hoistra's ladder: Current, Expiring Soon, Due for Renewal, Overdue, Critical, Lapsed. A person's check against the register goes in `raw_metadata.verification`, in exactly the shape Hoistra's own check writes (`human_verified`, `human_not_found` or `human_mismatch`, plus `checked_by` and `human_note`). A replaced certificate gets `raw_metadata.superseded_by`, and the work order that produced a certificate is `raw_metadata.work_order_id`. |
| Purchase order | `purchase_orders`, `purchase_order_line_items`, `approvals_queue_items` | Status moves only through Approve and Reject. Above `CMMS_PO_APPROVAL_LIMIT` (the order's `total_amount`), only an administrator decides. Such an order waits as an `approvals_queue_items` row: `source_feature = 'M'`, `item_type = 'cmms_purchase_order'`, `related_entity_id` = the order. The decision sets `status` (approved or rejected), `decided_by`, `decided_at` and `pm_notes`. Hoistra's own queues read only their letters (A compliance, B vendors, C energy), so these rows do not appear in Hoistra's Pending drawer. |
| PDF, photo, Word or Excel file | `documents` | The file itself is stored on the CMMS server (`CMMS_FILES_DIR`). `blob_url` points to `/api/files/<id>`, so Hoistra lists the document but cannot open the file. Set `CMMS_BLOB_CONNECTION` (or start with `CMMS_SHARE_FILES=true scripts/serve.sh live`) and each new file is also put in Hoistra's Azure storage account, in a private container of its own (`CMMS_BLOB_CONTAINER`, default `cmms-files`): it then opens in Hoistra, and files Hoistra stored open here. The text of a PDF, Word, Excel or CSV file is read by the CMMS and written to `ingestion_documents` and `document_chunks`, where Hoistra's document search reads it, so Ask Hoistra can quote it; a scan or photo has no text to quote. Hoistra matches text to a document by file name alone, so a name already in use gets a number. A person's private papers are neither shared nor read. |
| Person's profile | `technicians`, `user_certifications`, `documents` | Trade, base location and availability (`available`, `busy`, `on_leave`) are on the person's `technicians` row, added if they have none. Their documents are `user_certifications` rows (name, issuer, issue and expiry dates, `document_url` = `/api/files/<id>`); the file's `documents.doc_type` is `person:<kind>`. Passport, ID card, visa and right-to-work papers are `documents.sensitivity = 'personal'`: only the person and an administrator can list or open them, and the files stay on the CMMS server. The photo is the newest `documents` row with `doc_type = 'person:photo:<user id>'`. |
| Who is in today | `staff_shifts`, `employees`, `ops_audit_log` | Shifts are read from Hoistra. Present or absent is marked here, a day at a time, as an `ops_audit_log` row with action_type `cmms.presence`; the last mark of the day counts. |
| Who is in today (Home) | `technicians`, `staff_shifts`, `employees` | Read only. Technicians by `availability_status`; the site team's shifts today from `staff_shifts` joined to `employees`, split into on now, later and finished; active employees with no shift are off today. |
| Person, team | `users` | People are Hoistra users and are added in Hoistra. The CMMS never changes their email, role, access or sign-in. A team is a group user (`is_group = true`) that cannot sign in. |
| Deleting | none of the above unless nothing else links to it |  The CMMS reads the database's own foreign keys, plus links that have none, and refuses a delete while any row still points at the record. Rows the CMMS owns go with the record and come back with Undo: a work order's tasks, parts, comments, attachments and history; a vendor's contacts and the documents the CMMS linked; an asset's `asset_documents`; a planned task's `cmms_ends_on` trigger. A vendor with contracts is not deleted. That includes Hoistra-only tables such as maintenance history and readings, which would otherwise be deleted along with it or left orphaned. |
| Every change | `ops_audit_log` | One row per change, `action_type = 'cmms.change'`, with a before and after copy of each row. Undo restores those copies, and refuses if the row changed since. |

The company comes from the signed-in user, exactly as in Hoistra. Each query compares `organization_id` as text, so integer keys on production also work. A user limited to some buildings (`user_buildings`) only sees and changes records in those buildings.

## Fields that make a record read the same in Hoistra

Hoistra has its own form only for adding a vendor and a building. Everything else on its pages comes from imports, so the
CMMS forms follow the columns those pages read. An edit writes only the columns whose fields were changed on the form.

| Record | What Hoistra reads, and what the CMMS writes |
|---|---|
| Asset | `section_id` (the part of the building), `condition_score` (1 as new, 5 end of life), `replacement_value` with `replacement_currency` (from the building's country), `design_life_years`, `installation_date`, `criticality`. Hoistra works out value at risk from these. |
| Vendor | `trade`: Hoistra offers a vendor for an asset only when the trades match. The buildings a vendor serves are open rows in `vendor_buildings`; taking one away sets `removed_at`, it is never deleted. Also the country, the address, `accreditation` and the main contact. |
| Certificate | The type is a code from `country_certificate_packs` (UK, US and UAE lists), in both `cert_type` and `certificate_type_code`. The form offers only types for the right holder and the building's country. When the table is missing, the packaged copy in `backend/app/cert_types.json` is used. Older names and codes are read into the same list (`backend/app/catalog.py`). A replaced certificate also gets `raw_metadata.superseded_duplicate = true`, which is how Hoistra leaves it out of its counts. |
| Meter | `meter_type` in lower case, `tariff_gbp_per_kwh` and the serial number. Readings are always stored in kWh. Gas read in cubic metres is converted (m³ × 1.02264 × 39.5 ÷ 3.6) and needs its own price, because the column's default is an electricity price. Water meters are refused: Hoistra would count them as energy. |
| PPM | `maintenance_type = 'preventive'` and the frequency in months (`frequency_type`, `frequency_value`). Hoistra's PPM page is built from `ppm_visits`, so each plan keeps one open visit for its next due date (`source = 'cmms'`). Completing the work order completes the visit, with its date and how late it was. |
| Work order | `wo_type` (`Reactive`, `PPM`, `Statutory PPM`, `Inspection`), `scheduled_date`, `attended_at` when it starts, `closed_at` and the first-fix answer when it completes, `estimated_cost`, and who asked for it. |
| Part | `reorder_level`, `max_quantity`, `warranty_months` and the supplier by link and by name. |

## Import

`backend/app/sheets.py` reads the file and stores nothing. `backend/app/imports.py` works out the rows, then saves them 200 at
a time, each batch in its own transaction, so a long import never holds a lock on the shared database for more than a few
seconds. Every batch is one `cmms.change` row in `ops_audit_log` with the same `detail.import.id`: the list of imports shows
them as one line, and Undo takes them back together or not at all.

- A record already on file is found by its number, then its name. A row that says what is already there is not written.
- Work order numbers (`wo_code`) are unique across every company, and Hoistra gives out `WO-000123` itself. A number in that
  style, or one another company uses, is kept in `workorder_ref` and the job gets a new number.
- A finished job is saved as finished, with its own dates. A date the file does not give is left empty.
- A building is never inserted by an import. It is finished on the Add building form, so Hoistra gives it its code and place.

## Ask Hoistra

The CMMS opens Hoistra's chat socket (`/api/workflow/ws/<conversation>`) on the server side with the caller's own token, names
the company only for a superadmin, and passes the scope bar on. It writes nothing itself. Hoistra keeps the conversation in its
own chat tables and counts the question as usage, as it does for its own chat. With `CMMS_READ_ONLY=true` no question is sent.

`scripts/hoistra.sh` starts the Hoistra services this needs. Starting them changes no table as long as the database is up to
date with Hoistra's code: each looks first and takes no lock when nothing is missing. Questions about what a document says are
answered from the text already indexed in the database, for the company and buildings of the person asking; a document that is
on file but not indexed cannot be quoted.

## Roles

The CMMS works out each person's role from what Hoistra holds and never changes it: platform role admin or superadmin is **Administrator**; access role `property_manager`, `portfolio_management` or `facility_manager` is **Facility manager**; `consultant`, `viewer` or `vendor` is **Viewer**; access role `technician`, or no access role and a job title naming a trade, is **Technician**; anyone else is **Staff**. Administrators do everything. Facility managers approve and reject work orders, tickets and purchase orders over the limit, but do not delete. Staff add and edit on their pages. Technicians raise tickets, add meter readings and work only the jobs assigned to them or their team. Viewers read. Page access (`allowed_pages`) still applies on top: records that belong to a page a person may not open are left out of every read and refused on every save. A Hoistra superadmin chooses the company in view at the top (`X-Acting-Organization-Id`); Hoistra decides whether that is allowed and answers `scope_organization_id`, which is the company the CMMS reads and writes. A limit missing from Hoistra's answer is read as no access. `technician`, `facility_manager`, `viewer` and `vendor` are not Hoistra access roles yet; Hoistra can add them without a CMMS change.

## The scope bar

The screens send Hoistra's scope headers (`X-Scope-Country`, `X-Scope-Portfolio`, `X-Scope-Building`). Signed in through Hoistra, the CMMS forwards them to `/api/auth/me` and reads `scope_building_ids`, so both apps hold a read to the same buildings. Signed in locally, the CMMS applies the same rules: a building's country is `country_code`, then `country`; its portfolio is `portfolio_id`; the three narrow together; a choice with no buildings narrows to none. Writes are still checked against the user's own buildings.

## Connecting it

Do these steps in order.

1. **Start read-only.** In `.env`, set the DSN Hoistra uses (`PLENUM_DB_DSN` from Hoistra's `.env`), with `CMMS_READ_ONLY=true` and `CMMS_AUTH_MODE=hoistra`. Set `OPERATIONS_INTELLIGENCE_BASE_URL` to Hoistra's ops-intelligence service.
   - Every request now runs in a READ ONLY transaction, and every write is refused.
   - Sign in with a Hoistra account. Check that the CMMS shows the same buildings, work orders and certificates as Hoistra.
   - Done on hoistra_test on 15 Dec 2026: every CMMS read loaded without error. Writes are refused before any database call.
2. **Check the table rules.** Done on hoistra_test on 15 Dec 2026, read-only. The CMMS now follows them, and the test database carries the same 73 rules: company-wide unique codes, one `work_order_users` row per person per job, and `assigned_technician` linking to `technicians`. Re-run this read after Hoistra adds tables:
   ```sql
   BEGIN READ ONLY;
   SELECT conrelid::regclass, conname, pg_get_constraintdef(oid)
     FROM pg_constraint
    WHERE connamespace = 'plenum_cafm'::regnamespace AND contype IN ('c','f','u')
      AND conrelid::regclass::text ~ '(work_orders|assets|vendors|compliance_certificates|energy_meters|meter_readings|spare_parts|maintenance_plans|purchase_orders|users|documents|bom_group|work_order_)';
   COMMIT;
   ```
3. **Allow writes.** Set `CMMS_READ_ONLY=false` only once someone responsible for the database has agreed. Do it on `hoistra_test` first, never straight on production.
   - Done on hoistra_test on 15 Dec 2026. Checked first, read-only: `ops_audit_log` is append-only on hoistra_test (triggers `trg_ops_audit_no_update` and `trg_ops_audit_no_delete`), so Undo writes its own `cmms.undo` row and never edits the change's row; the test database has the same triggers. `work_order_code_seq` exists. No other triggers sit on the tables the CMMS writes. Hoistra compares work order statuses in lower case, so `completed`, `cancelled` and the other words the CMMS writes count the same in both apps.
4. **Optional: team membership.** Run `backend/migrations/optional_team_members.sql` by hand. It only adds one table.
5. **Before anyone files personal papers on the shared database.** A passport or ID scan is a `documents` row with `sensitivity = 'personal'` and no building. The CMMS hides it from everyone but the person and administrators, but Hoistra's own document pages have not been checked: confirm that they skip `sensitivity = 'personal'` rows. The files themselves stay on the CMMS server either way (decisions 3 and 4).
6. **Set the purchase order limit.** `CMMS_PO_APPROVAL_LIMIT` in `.env`. Empty means no limit; `scripts/serve.sh live` uses 2000 unless it is set.

## Running locally without the shared database

`docker compose up -d db`, then `scripts/reset_local_db.sh`, gives you a throwaway Postgres on port 55432. It has the same table structure, built from `backend/tests/fixtures/udr_schema.sql` with no data, plus an example company. The test suite uses its own copy in the same server.
