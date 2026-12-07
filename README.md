# MetricBrief — Marketing Agency Reporting Automation

> **Delivery target:** production pilot in 30 calendar days from project kickoff  
> **Initial market:** global digital marketing agencies  
> **Primary buyer:** agency founder, account director or reporting lead managing 5–30 client accounts  
> **Release boundary:** GA4 + Google Ads API connectors, reliable CSV imports for other channels, branded PDF reports and scheduled delivery. Additional ad platforms follow after the first release is stable.

## 1. Product brief

MetricBrief automates the repetitive work of preparing client performance reports. It collects available metrics, validates the data, compares the selected period with a prior period, creates a consistent branded report, and drafts factual commentary that points back to the underlying metrics.

The product is not another generic analytics dashboard. Its purpose is to make client reporting repeatable and dependable, with less manual copying, formatting and explanation writing.

### Outcome promised to customers

An agency operator should be able to:

- Connect a client's GA4 property and Google Ads account, or import a supported CSV when a connector is unavailable.
- Choose a reporting window and comparison period.
- See data freshness, missing sources and validation warnings.
- Generate an agency-branded report using approved metrics and templates.
- Review factual commentary that explains measured changes without inventing causes.
- Export a PDF and deliver it by email or a secure, expiring report link.
- Re-run a report with a recorded version and delivery history.

## 2. Market research and why the product is needed

### 2.1 First-hand agency evidence

1. In r/agency on **3 February 2023**, a paid-traffic agency described reporting for **10–20 clients**, with an account manager meeting each client weekly and a marketing manager spending about **20 minutes per client** preparing a report. The report combined screenshots, manually entered figures and written statements about what had been done and what should happen next. The author explicitly said, “We're more than happy to pay for tools,” but could not find a way to automate the written statements. [Forum thread: How can agencies report to clients efficiently?](https://www.reddit.com/r/agency/comments/10s8y92/how_can_agencies_report_to_clients_efficiently/).
2. In r/DigitalMarketing on **4 May 2026**, a participant said manually building client reports had taken **2–3 hours per client per month**. Other replies suggested templates and automation, illustrating both the time cost and the availability of alternatives. [Forum thread: How long does it take you to build client reports each month?](https://www.reddit.com/r/DigitalMarketing/comments/1t3s37n/how_long_does_it_take_you_to_build_client_reports/).
3. In r/AgencyGrowthHacks on **18 November 2025**, an agency managing **80+ clients** described a stack involving GA4, advertising managers, Supermetrics/Sheets and Looker Studio/slides, and reported recurring connector failures, authentication-token problems, API changes, slow dashboards and manual screenshots. [Forum thread: Agency owners — how much time do you waste on client reporting every month?](https://www.reddit.com/r/AgencyGrowthHacks/comments/1p0qlb7/agency_owners_how_much_time_do_you_waste_on/).
4. A June 2026 r/ShowMeYourSaaS post described a reporting workflow taking **4–8 hours per client** using GA4, Word templates, narrative writing, PDF formatting and email. The author reported that the hardest part of their own build was GA4 OAuth and token refresh. This is a builder's self-report, not a neutral market survey. [Forum thread: I automated my agency's monthly reports](https://www.reddit.com/r/ShowMeYourSaaS/comments/1uh6vpy/i_automated_my_agencys_monthly_reports_heres_the/).

### 2.2 What the evidence does and does not prove

The forum evidence supports three recurring costs: manual report assembly, repeated written commentary, and the maintenance burden of connectors and report templates. The 2023 post gives an explicit willingness-to-pay statement, while later posts show that the workflow remains time-consuming for some teams. Other agencies report using AI, templates or reporting products successfully, so the market is not universally underserved. MetricBrief must validate that a narrower buyer segment still has an unsolved pain.

### 2.3 Why the product is needed

Agencies sell marketing outcomes but can lose billable time to pulling, reconciling and formatting data. A report that is late, inconsistent or hard to understand can also weaken client trust. The product should therefore prioritize dependable data provenance and fast production of a readable client deliverable—not merely attractive charts.

## 3. Target customer and buyer

### Ideal customer profile

- Digital marketing agency or performance-marketing consultancy with 5–30 active client accounts.
- Reports monthly or weekly on paid campaigns and website outcomes.
- Uses GA4 and Google Ads for at least some clients; other channels can provide CSV exports.
- Currently uses spreadsheets, screenshots, Looker Studio, slide/PDF templates or manual copy/paste.
- Has an owner/account manager who spends repeatable time producing reports.

### Buying committee

| Role | Need | Influence |
|---|---|---|
| Agency founder / managing director | More delivery capacity without another reporting hire | Economic buyer |
| Account director | Consistent reporting and fewer client escalations | Champion |
| Performance marketer | Accurate channel metrics and data freshness | Technical/functional approver |
| Account manager | Generate, review and send reports quickly | Daily user |

### Not for the first release

- Large agencies requiring enterprise data warehouses, custom attribution or dozens of native connectors.
- Agencies requiring automated Meta, TikTok, LinkedIn, Search Console, CRM and e-commerce integrations on day one.
- Customers expecting the tool to determine causal attribution from incomplete data.
- Agencies needing a fully white-labelled client portal with custom permissions and live dashboards before PDF workflow is proven.

## 4. Product scope for the 30-day delivery

### Included in production pilot

1. **Agency workspace:** create an agency, invite users, set logo/brand colours and define report defaults.
2. **Client accounts:** manage clients, timezones, currencies, reporting frequency and connected data sources.
3. **GA4 connector:** OAuth connection and selected property metrics for the supported reporting window.
4. **Google Ads connector:** OAuth/developer access setup and a defined set of campaign/account metrics. Connector use is subject to Google Ads API access and developer-token requirements.
5. **CSV import:** map supported columns from Meta Ads and other providers through a documented CSV template. Include validation feedback and import history.
6. **Metric catalogue:** sessions, users, key events/conversions where configured, ad spend, clicks, impressions, CTR, CPC, conversions and cost per conversion where the source supports them.
7. **Period comparison:** compare current period with previous equivalent period; label date ranges and timezones clearly.
8. **Data validation:** identify missing days, empty datasets, duplicate rows, currency inconsistencies and stale connections.
9. **Report templates:** agency-level branded PDF template with logo, client details, period, executive summary, channel sections, metric tables/charts and notes.
10. **Deterministic commentary:** produce rule-based factual statements for significant metric changes, with metric/source references. Allow an operator to edit before delivery.
11. **Report review and versioning:** draft, reviewed, approved, sent and failed states; preserve generated versions.
12. **Delivery:** send PDF or expiring secure report link by email; capture delivery event and timestamp.
13. **Scheduling:** recurring report schedule by client and timezone, with preview/approval controls.
14. **Usage dashboard:** show connected clients, next scheduled reports, connector health and report history.

### Explicitly out of scope for the first release

- Full real-time client analytics portal.
- Native Meta, TikTok, LinkedIn, Search Console, CRM, Shopify and every other platform connector.
- Marketing attribution modelling, budget recommendations or autonomous campaign changes.
- Unreviewed generative-AI narratives or claims about why performance changed.
- Presentation-deck editing and custom drag-and-drop report designers.
- Agency project management, invoicing, timesheets and CRM functionality.

## 5. Core user workflows and acceptance criteria

### Workflow A — onboard agency and client

1. Agency owner registers, verifies email and configures branding.
2. Owner invites users and assigns roles.
3. Owner creates a client with reporting timezone, currency, period and email recipients.
4. Owner connects a GA4 property and Google Ads account where access is available, or selects CSV import for unsupported sources.

**Acceptance:** a user cannot view another agency's client data; connector status and granted account/property are visible; invalid/revoked authorization is clearly reported.

### Workflow B — validate and generate report

1. Operator selects client and reporting period.
2. System retrieves metrics or uses the latest validated CSV import.
3. Data checks identify missing dates, stale sources, duplicates and inconsistent currencies.
4. Operator resolves or acknowledges warnings.
5. System calculates period-over-period changes and generates charts/tables plus factual commentary.
6. Operator previews the full PDF and edits the executive summary if needed.
7. Operator approves and sends or schedules delivery.

**Acceptance:** every displayed value traces to a connector query or imported file; all percentages use consistent denominator rules; the report states the actual date range, timezone, currency and data sources.

### Workflow C — recurring delivery

1. Owner configures a schedule and recipient list.
2. Scheduler starts collection before the report deadline.
3. Failed/stale connectors create an alert and prevent a misleading report from being sent automatically.
4. Operator reviews the prepared report and approves it.
5. Delivery is recorded; failed email delivery can be retried without generating duplicate report versions.

**Acceptance:** reports cannot silently send with missing mandatory data; each report has a version, approval state and delivery record.

## 6. Technical architecture

### Recommended implementation stack

- **Backend:** Laravel on the current supported stable PHP/Laravel release at kickoff.
- **Frontend:** React + TypeScript.
- **Database:** PostgreSQL.
- **Queue/cache:** Redis-backed queues for connector syncs, imports, PDFs and email.
- **Object storage:** private S3-compatible storage for CSV files and PDFs.
- **Charts/PDF:** server-rendered report templates and a maintained PDF renderer; charts must remain readable in print/PDF form.
- **Deployment:** managed application runtime or hardened Linux VPS with separate web, queue-worker and scheduler processes.
- **Observability:** structured logs, queue lag, connector success/failure metrics, API quota errors and email delivery monitoring.

Pin dependencies and API versions. Do not use a floating Google API endpoint or unpinned package versions in production.

### Main components

- **Agency application:** organizations, users, clients, roles, branding and report history.
- **OAuth service:** Google authorization, token refresh, revocation and encrypted token storage.
- **Connector adapters:** GA4 Data API, Google Ads API and CSV import adapter.
- **Collection workers:** pull metrics in bounded time windows; apply pagination and quota-aware backoff.
- **Normalization layer:** map source-specific fields into a canonical metric model without losing the raw source definition.
- **Validation engine:** detect missing, stale, duplicate or inconsistent data.
- **Calculation engine:** calculate period totals and change percentages with tested denominator/zero-value handling.
- **Narrative engine:** deterministic rule-based explanations linked to the metrics that triggered them.
- **Report renderer:** generate branded HTML and PDF from a versioned template.
- **Delivery service:** email reports and manage expiring share links.

### Data model requirements

At minimum, persist:

- `agencies`, `users`, `agency_user_roles`
- `clients`, `client_contacts`, `client_reporting_settings`
- `data_connections` (provider, scope, external account/property, encrypted token, status)
- `sync_runs`, `sync_cursors`, `connector_errors`
- `metric_definitions`, `metric_observations` (client, source, date/time, dimension, metric, value, currency, provenance)
- `csv_imports`, `csv_import_rows` or staged normalized imports, validation results and checksums
- `report_templates`, `reports`, `report_versions`, `report_sections`
- `report_metrics`, `report_narratives`, `report_approvals`
- `delivery_jobs`, `delivery_events`, `share_links`, `audit_events`

Every agency-owned record must have an agency key. Every client-owned metric and report must also reference a client. Enforce isolation in all queries, exports, background tasks and file downloads.

### Connector and metric rules

- Use OAuth 2.0 and minimum scopes for Google integrations.
- Encrypt refresh/access tokens; handle token refresh atomically to avoid concurrent refresh races.
- Handle API quotas with backoff and bounded concurrency.
- Store source timezone and currency. Convert dates consistently; never combine different currencies without explicit conversion and exchange-rate metadata.
- Define each metric clearly, including numerator, denominator, attribution window (where provided) and source.
- Do not silently substitute zero for missing data. Missing, zero and not-applicable are separate states.
- For CSV, validate headers, date formats, numeric fields, currency and duplicates; show a preview before import.
- Keep raw import files privately with checksum and retention date; allow deletion after successful normalization according to the retention policy.

### Google Ads access dependency

Google Ads API use requires Google OAuth configuration and an appropriate developer token/access level. Secure the developer token and verify production access during the first three days. If the agency/customer cannot provide access in time, retain Google Ads CSV import as the fallback for that account; do not block every report on an external API approval.

Official technical references:

- [Google Ads API — introduction and access setup](https://developers.google.com/google-ads/api/docs/get-started/introduction)
- [Google Analytics Data API](https://developers.google.com/analytics/devguides/reporting/data/v1)
- [Google OAuth 2.0 documentation](https://developers.google.com/identity/protocols/oauth2)

## 7. Reporting logic and narrative quality

The first release should use deterministic, testable narrative rules rather than sending customer analytics data to an LLM. Examples:

- “Sessions increased 12% compared with the previous period.”
- “Spend increased 8% while conversions decreased 4%; cost per conversion therefore increased.”
- “No comparison is available because the previous period has no recorded conversions.”
- “Google Ads data is incomplete for 2 of the selected 30 days; this report is not approved for automatic sending.”

Rules:

- Every statement must reference the relevant metric IDs and reporting window.
- Do not state that a campaign change caused a metric change unless a verified annotation or experiment supports that conclusion.
- Never create performance values; render unavailable as unavailable.
- Use appropriate rounding and clearly distinguish absolute change from percentage change.
- If an AI assistant is introduced after the pilot, it may only draft from a structured metric payload, must cite the metrics used and must remain subject to human review. No external model receives client data without explicit contractual and privacy approval.

## 8. Security, privacy and retention

Production launch is blocked until:

- TLS, secure cookies, CSRF protection and security headers are enabled.
- Email verification, secure password hashing, role-based access and optional MFA are implemented.
- OAuth tokens and secrets are encrypted at rest; keys are stored outside the database and source control.
- Token refresh, revocation and client disconnect flows are tested.
- Agency/tenant isolation is verified across reports, metrics, PDF storage, CSV uploads and scheduled jobs.
- Report links are random, revocable, expiry-limited and scoped to one report; do not expose sequential IDs.
- Uploaded CSV files are validated, stored privately and not rendered as active HTML.
- Logs exclude tokens, client personal data and full uploaded source rows where unnecessary.
- Client data retention, export and deletion are documented contractually.
- Backups are encrypted and restoration is tested.
- Applicable privacy obligations (GDPR/UK GDPR where relevant and Kenya's Data Protection Act if processing Kenyan data) are reviewed before onboarding live clients.

Do not use agency/client data to train models. Do not make reports public by default.

## 9. Operational requirements

### Reliability targets for the pilot

- 99.5% monthly application availability target, excluding Google API outages and announced maintenance.
- 99% of scheduled collection jobs start within 5 minutes of their schedule under normal load.
- Connector failure is visible within one sync cycle and cannot silently produce a false “complete” report.
- PDF generation completes within 60 seconds for a typical 10–20 page report under normal load.
- No cross-agency or cross-client data access.
- Every report version records data freshness, source list, reporting dates, timezone and approval/delivery state.

These are initial engineering targets and should be adjusted with measured pilot traffic.

## 10. Testing and release gates

### Required automated tests

- Agency isolation and role permissions.
- OAuth state validation, token refresh race, revoked token and minimum scopes.
- GA4/Google Ads adapter contract tests using sanitized fixtures.
- Quota/rate-limit handling, pagination, partial data and timeout behavior.
- CSV header mapping, malformed rows, duplicate rows, invalid dates, currency and decimal handling.
- Metric calculations, zero denominator, missing data and comparison-window logic.
- Timezone boundaries, month lengths and daylight-saving transitions.
- Report rendering, PDF text extraction/content checks, branding and page breaks.
- Narrative rule correctness and source linkage.
- Scheduled send, duplicate-send prevention, email failure and expiring-link authorization.
- Tenant isolation for queued jobs and exports.
- Backup restoration and data deletion.

### Manual pilot acceptance

On at least three client accounts, generate a report using GA4 + Google Ads where available and CSV for one additional channel. Compare a sample of reported metrics to the source platforms. Agency staff must approve the final PDF and confirm delivery to a test recipient. Verify that stale or incomplete data blocks unattended sending.

### Go-live checklist

- Google OAuth consent screen and API access configured for the chosen distribution model.
- Google Ads developer token/access confirmed for production, or CSV fallback documented per customer.
- GA4 property access confirmed.
- Client data-processing agreements and privacy policy available.
- Email SPF, DKIM and DMARC configured for the sending domain.
- Private object storage, backups, monitoring and report-link expiry configured.
- Agency branding and at least one approved report template configured.
- Support and incident contacts documented.

## 11. 30-day delivery plan

| Days | Deliverable | Exit condition |
|---|---|---|
| 1–3 | Confirm one design-partner agency, report template, metric definitions, Google API access and CSV examples | Written metric/report acceptance and working test credentials or agreed CSV fallback. |
| 4–8 | Agency/client tenancy, users/roles, branding, OAuth and connector health | Agency can securely connect a test GA4 property. |
| 9–14 | GA4 + Google Ads collection, CSV import, normalized metrics, validation | At least one client dataset reconciles to source platform totals. |
| 15–19 | Comparison calculations, report templates, charts, deterministic narratives and PDF | Agency can generate an accurate branded report. |
| 20–23 | Review/approval, scheduled email, expiring report links and delivery history | Report reaches test recipient once and is fully auditable. |
| 24–27 | Security, tenant isolation, performance, backup/restore, UAT and fixes | No critical/high defect; agency signs UAT. |
| 28–30 | Production deployment, onboard first client accounts and handover | First reporting cycle produced and accepted in production. |

### Critical schedule risk

Google API access, OAuth verification and Google Ads developer-token access are external dependencies. Confirm them in the first three days. If a required approval is not available, use the documented CSV ingestion path for that source and deliver the report workflow without falsely claiming a live connector. Do not add more native connectors at the expense of security, data correctness or the promised delivery date.

## 12. Pricing hypothesis

These are suggested prices to validate, not competitor quotes:

| Plan | Suggested price | Intended account |
|---|---:|---|
| Freelancer | $29/month | 1–3 active clients |
| Agency Starter | $79/month | Up to 10 active clients |
| Agency Growth | $149/month | Up to 25 active clients |
| Agency Pro | $299/month | Up to 50 active clients |
| Additional clients | Usage band | Larger agencies |

Use active reportable clients as the main pricing unit. Offer annual pricing only after at least one successful recurring reporting cycle. Be transparent about API/connector limits and any separately billed third-party connector services.

## 13. Marketing and sales plan

### Positioning

**“Client-ready marketing reports without the monthly copy-paste routine.”**

Lead with hours saved, consistent client deliverables, data freshness and source traceability. Do not compete as a generic “all-in-one analytics dashboard”.

### First acquisition channels

1. Direct outreach to performance marketing and digital agencies with 5–30 accounts.
2. Partnerships with freelance media buyers, Google Ads consultants and agency operations specialists.
3. Publish practical report templates and comparisons of manual reporting versus a validated workflow.
4. Demonstrate a report built from a prospect's own exported data; show every metric's source.
5. Participate in agency and digital-marketing communities by answering reporting questions and offering opt-in pilots.

### Sales motion

- Ask for one redacted monthly report and a timed description of the current process.
- Identify data sources, reporting frequency, manual steps and known connector failures.
- Recreate one recent report from source data and compare accuracy.
- Offer a paid 30-day pilot for 3–5 client accounts.
- Convert only after the agency confirms accuracy, time saved and report approval rate.

### Validation measures

- Five qualified agency interviews.
- Two paid pilot agencies.
- At least 50% reduction in median preparation time for the report scope measured in the pilot.
- 100% of key report metrics trace to an API response or imported source file.
- No report marked complete when a mandatory source is stale or incomplete.
- At least 80% of pilot reports accepted with only minor edits after the first two reporting cycles.

## 14. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Google Ads developer token/access delay | Day-3 access check; use a documented CSV fallback for the affected account. |
| API quota changes or OAuth failures | Isolated adapters, token-refresh handling, quota-aware queueing and clear connector health. |
| Incorrect metrics undermine trust | Canonical definitions, source provenance, reconciliation tests and human review. |
| AI commentary invents causes | Use deterministic statements in v1; any later AI output must be source-grounded and reviewed. |
| Connector scope expands | Limit first release to GA4, Google Ads and CSV; add integrations only from paid demand. |
| Report links expose client data | Expiring/revocable links, private storage and tenant-scoped authorization. |

## 15. Definition of done

The first production agency can create clients, connect GA4 and Google Ads where authorized, import other channel data by CSV, validate data, compare reporting periods, produce a branded and source-traceable PDF, approve and deliver it, schedule future reports and audit prior versions. Security, privacy, backup, monitoring and support procedures must be active.

## 16. Research and technical references

- [Reddit — How can agencies report to clients efficiently? (3 February 2023; 10–20 clients, 20 minutes/client and explicit willingness to pay)](https://www.reddit.com/r/agency/comments/10s8y92/how_can_agencies_report_to_clients_efficiently/)
- [Reddit — How long does it take to build client reports each month? (4 May 2026)](https://www.reddit.com/r/DigitalMarketing/comments/1t3s37n/how_long_does_it_take_you_to_build_client_reports/)
- [Reddit — Agency owners: reporting for 80+ clients and connector issues (18 November 2025)](https://www.reddit.com/r/AgencyGrowthHacks/comments/1p0qlb7/agency_owners_how_much_time_do_you_waste_on/)
- [Reddit — I automated my agency's monthly reports (27 June 2026)](https://www.reddit.com/r/ShowMeYourSaaS/comments/1uh6vpy/i_automated_my_agencys_monthly_reports_heres_the/)
- [Google Ads API — introduction and access setup](https://developers.google.com/google-ads/api/docs/get-started/introduction)
- [Google Analytics Data API](https://developers.google.com/analytics/devguides/reporting/data/v1)
- [Google OAuth 2.0](https://developers.google.com/identity/protocols/oauth2)

---

**Document owner:** Engineering / Product  
**Status:** Implementation specification for a 30-day production pilot  
**Important:** This README is a delivery specification; it is not evidence that Google API access has been granted, a product has been built or all possible marketing channels are supported.
