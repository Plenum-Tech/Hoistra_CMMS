# Hoistra CMMS

The CMMS for Hoistra: assets, energy, work orders, planned maintenance, requests, parts, vendors and compliance, all on one set of linked records.

It runs on **Hoistra's own database and sign-in**:
- A record made in the CMMS is a row in Hoistra's `plenum_cafm` tables.
- People sign in with their Hoistra account.
- Each person sees only their company's records and the buildings they are allowed.

See [docs/DATABASE.md](docs/DATABASE.md) for which tables the CMMS reads and writes, and how to connect it safely.

## What it does

- **Documents.** A building, an asset, a vendor, a work order and a person each keep their files. A building's and an asset's document carries a note.
- **Linked records.** A building holds assets. Parts, meters, planned tasks, work orders and certificates hang off an asset. Vendors are assigned to them. Opening any record shows everything it links to.
- **Rules that connect modules**, enforced on the server:
  - A vendor whose own certificate has lapsed, or failed a check, is blocked. New jobs go to an approved vendor of the same trade instead. Using a blocked vendor needs a written reason, which is kept on the job.
  - Approving a request asks who does the job, then creates the work order already assigned and linked back.
  - A meter above its alert level raises one work order on its asset, never two.
  - A planned task raises its work order. Completing a statutory one files the new certificate and replaces the old one.
  - A building certificate is renewed by a work order. A vendor's own certificate is renewed by recording the new one, which approves the vendor again.
  - Parts are issued from stock to work orders. A part below its reorder level becomes a purchase order, and receiving it adds the stock.
- **Certificates with their PDF**, checked by a person against the right register (Gas Safe, NICEIC, SSIP/CHAS, FCA and others). The result is recorded the same way Hoistra records it.
- **Import** from CSV:
  - Columns are matched to fields.
  - Existing records are updated, not duplicated.
  - Unknown links are created or chosen.
  - Dates are read UK-first.
  - The whole import can be undone.
- **Undo** on every change, through Hoistra's audit log.
- **Ask Hoistra**. Questions go to Hoistra's own orchestrator, as the person signed in, with their company and scope; the conversation is kept in Hoistra. Instructions that change a record are prepared by the CMMS and saved only after Confirm. When Hoistra cannot be reached it answers from the CMMS's own records and says so.
- **Import** from Excel (.xlsx) or CSV, a sheet at a time: buildings, vendors, assets, parts, meters, PPM, work orders, tickets and certificates. Columns are matched by name, records already on file are updated instead of duplicated, finished jobs keep their status and dates, and one Undo takes an import back.

## Run it locally

You need Docker, [uv](https://docs.astral.sh/uv/) and Python 3.12.

```sh
cp .env.example .env              # set CMMS_JWT_SECRET and CMMS_SEED_ADMIN_PASSWORD
docker compose up -d db           # a throwaway Postgres on 127.0.0.1:55432
scripts/reset_local_db.sh         # the UDR table structure, then an example company
scripts/serve.sh local            # http://127.0.0.1:8710
```

Open http://127.0.0.1:8710 and sign in as `asha.patel@example.com` with the password you set. The API docs are at `/api/docs`.

To run the CMMS in Docker as well: `docker compose --profile app up -d --build`.

## Run it on Hoistra's shared database

```sh
scripts/hoistra.sh               # Hoistra's sign-in, orchestrator, records and work order services, from ../Hoistra_Plenum
scripts/serve.sh live            # http://127.0.0.1:8720, saves to the shared database (read docs/DATABASE.md first)
```

## Tests

```sh
cd backend && uv run --python 3.12 pytest        # API and rules, against a local copy of the UDR tables
node e2e/cmms.e2e.js                             # the screens, in headless Chrome, against the running local app
```

## Layout

| Path | What |
|---|---|
| `backend/app/main.py` | HTTP API, and serves the screens |
| `backend/app/store.py` | Reads the UDR tables into records |
| `backend/app/rules.py` | The rules, and every write |
| `backend/app/changes.py` | Change log and Undo, kept in `ops_audit_log` |
| `backend/app/imports.py` | Excel and CSV import: preview and save |
| `backend/app/auth.py` | Sign-in through Hoistra (or locally for development) |
| `frontend/` | The screens (plain HTML, CSS and JavaScript, no build step) |
| `backend/tests/` | API tests; `fixtures/udr_schema.sql` is the UDR table structure, with no data |
| `e2e/` | Browser tests |
