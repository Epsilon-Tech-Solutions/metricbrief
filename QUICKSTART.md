# MetricBrief — Quickstart Guide

MetricBrief is a self-contained **Python 3.9+ standard library + SQLite3 + vanilla HTML/CSS/JS** application (zero external pip or npm dependencies) implementing the agency reporting specification in [README.md](README.md).

## Prerequisites

- Python `3.9+` (tested on Python `3.9.6`)
- SQLite `3.x` built into Python (tested with SQLite `3.43.2`)

## Quick Start

From inside `/Users/lycht/Documents/Epsilon/projects/metricbrief/`:

### 1. Start the application server

```bash
./bin/start
```

- Default listen address: `http://127.0.0.1:8101`
- Override port with `PORT`: `PORT=8200 ./bin/start`
- On first boot, `./bin/start` automatically creates an encryption key outside the database (`var/secrets/master.key`, `0600`), initializes the SQLite schema (`var/metricbrief.db`), and seeds two isolated agencies with realistic sample data.

### 2. Reset & re-seed the database

```bash
./bin/reset-db
```

Wipes `var/metricbrief.db` and private runtime storage (`var/storage/`), then re-seeds both agencies, clients, OAuth connectors, CSV imports, multi-version reports, PDFs, and share links.

### 3. Run the automated test suite

```bash
./bin/test
```

Executes all `unittest` suites under `tests/` covering security, RBAC, multi-agency tenant isolation, OAuth state/scope/atomic token refresh races, connector pagination/quota/partial/timeout handling, CSV validation, canonical metric zero/missing/N/A rules, DST & month boundaries, deterministic commentary, multi-page PDF generation, email retry idempotency, expiring share links, scheduled auto-send blocking, encrypted backup/restore, GDPR export/deletion, and live HTTP API integration.

---

## Seeded Demo Credentials

All seeded demo users share the password:

```text
MetricBrief!2026
```

### Agency 1 — Northstar Digital (`northstar`, Primary `#1D4ED8`, USD / GBP / KES clients)

| Role | Name | Email | Capabilities |
|---|---|---|---|
| **Owner** | Maya Lin | `owner@northstar.agency` | Full agency control: branding, user invites/roles, backups, client GDPR deletion, approvals, delivery |
| **Account Director** | Daniel Okafor | `director@northstar.agency` | Manage clients, approve & send reports, manage schedules, revoke share links, export client data |
| **Account Manager** | Sofia Morales | `manager@northstar.agency` | Sync connectors, import CSVs, generate drafts, edit executive summaries, acknowledge warnings, mark reviewed, create share links |
| **Viewer** | Liam Patel | `viewer@northstar.agency` | Read-only access to dashboard, clients, metrics, reports, and PDF downloads |

#### Seeded Clients in Northstar Digital
- **Kestrel Home Goods** (`America/New_York`, `USD`, `monthly`): Healthy GA4 + Google Ads + Meta Ads CSV (`USD`) + approved/sent report `v1` + active share link.
- **Verve Fitness Studio** (`Europe/London`, `GBP`, `monthly`): Healthy GA4 + Google Ads in `partial` mode (missing 2 of 30 days) with an unacknowledged-warnings report draft and recurring schedule that blocks unattended auto-send.
- **Solstice Roasters** (`Africa/Nairobi`, `KES`, `weekly`): Revoked GA4 connector alert + Google Ads CSV fallback imported in `KES`.
- **Harbor Legal Partners** (`America/Chicago`, `USD`, `monthly`): Active GA4 + Google Ads in `quota_error` (`429 RESOURCE_EXHAUSTED`) simulation mode.

### Agency 2 — Meridian Performance (`meridian`, Primary `#0F766E`, Tenant Isolation Target)

| Role | Name | Email |
|---|---|---|
| **Owner** | Elena Vance | `owner@meridian.agency` |
| **Account Manager** | Noah Brooks | `manager@meridian.agency` |

#### Seeded Clients in Meridian Performance
- **Cascade Outdoor Gear** (`America/Los_Angeles`, `USD`, `monthly`)
- **Lumen FinTech** (`Europe/Berlin`, `EUR`, `monthly`)

---

## Environment Variables (Optional)

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8101` | HTTP server port |
| `HOST` | `127.0.0.1` | Bind host |
| `METRICBRIEF_ENCRYPTION_KEY` | *(auto-generated key file)* | Optional key string for encrypting OAuth tokens, MFA secrets, and backups |
| `METRICBRIEF_KEY_PATH` | `var/secrets/master.key` | External key file path (outside DB and source code) |
| `METRICBRIEF_DB_PATH` | `var/metricbrief.db` | SQLite database file path |
| `METRICBRIEF_STORAGE_DIR` | `var/storage` | Private storage for raw CSVs, PDFs, outbox emails, and encrypted backups |
| `METRICBRIEF_SECURE_COOKIES` | `0` | Set to `1` behind TLS/HTTPS to add `Secure` cookie attribute |
| `METRICBRIEF_ENABLE_SCHEDULER` | `1` | Set to `0` to disable background scheduler loop |

## Architecture Layout

```text
metricbrief/
├── bin/
│   ├── start         # Boot server & auto-initialize/seed DB
│   ├── reset-db      # Wipe & re-seed database and runtime storage
│   └── test          # Run full unittest suite
├── db/
│   └── schema.sql    # Multi-tenant SQLite schema + append-only audit triggers
├── app/
│   ├── config.py, crypto.py, db.py, audit.py, auth.py
│   ├── agency_clients.py, connectors.py, csv_importer.py
│   ├── metrics.py, validation.py, narratives.py
│   ├── pdf_renderer.py, report_renderer.py, reports.py
│   ├── delivery.py, scheduler.py, backup.py, seed.py, server.py, cli.py
│   └── static/       # Zero-dependency vanilla HTML/CSS/JS frontend
└── tests/            # Unit & live HTTP integration tests
```
