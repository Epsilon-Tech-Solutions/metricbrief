-- MetricBrief SQLite Schema
-- Enforces strict agency-level multi-tenancy, provenance, and append-only auditability.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS agencies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    brand_primary_color TEXT NOT NULL DEFAULT '#1D4ED8',
    brand_secondary_color TEXT NOT NULL DEFAULT '#0F172A',
    logo_initials TEXT NOT NULL DEFAULT 'MB',
    report_footer_text TEXT NOT NULL DEFAULT 'Prepared with MetricBrief • Verified Source Provenance',
    default_timezone TEXT NOT NULL DEFAULT 'UTC',
    default_currency TEXT NOT NULL DEFAULT 'USD',
    default_frequency TEXT NOT NULL DEFAULT 'monthly',
    retention_days INTEGER NOT NULL DEFAULT 90,
    plan_tier TEXT NOT NULL DEFAULT 'agency_growth',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    email_verified INTEGER NOT NULL DEFAULT 0,
    email_verification_token_hash TEXT,
    mfa_enabled INTEGER NOT NULL DEFAULT 0,
    mfa_secret_enc TEXT,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS agency_user_roles (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'account_director', 'account_manager', 'viewer')),
    invited_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE (agency_id, user_id)
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    csrf_token TEXT NOT NULL,
    mfa_verified INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    ip_address TEXT,
    user_agent TEXT
);

CREATE TABLE IF NOT EXISTS clients (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT 'E-commerce',
    website TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS client_contacts (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0,
    receives_reports INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS client_reporting_settings (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL UNIQUE REFERENCES clients(id) ON DELETE CASCADE,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    currency TEXT NOT NULL DEFAULT 'USD',
    frequency TEXT NOT NULL DEFAULT 'monthly' CHECK (frequency IN ('weekly', 'monthly')),
    comparison_mode TEXT NOT NULL DEFAULT 'previous_equivalent' CHECK (comparison_mode IN ('previous_equivalent', 'previous_month')),
    mandatory_sources_json TEXT NOT NULL DEFAULT '["ga4"]',
    default_recipients_json TEXT NOT NULL DEFAULT '[]',
    schedule_enabled INTEGER NOT NULL DEFAULT 0,
    schedule_day_of_week INTEGER NOT NULL DEFAULT 1,
    schedule_day_of_month INTEGER NOT NULL DEFAULT 1,
    schedule_hour_local INTEGER NOT NULL DEFAULT 9,
    next_run_at TEXT,
    require_approval INTEGER NOT NULL DEFAULT 1,
    freshness_sla_hours INTEGER NOT NULL DEFAULT 48,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_connections (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('ga4', 'google_ads')),
    external_account_id TEXT NOT NULL,
    external_account_name TEXT NOT NULL,
    scope TEXT NOT NULL,
    encrypted_access_token TEXT NOT NULL,
    encrypted_refresh_token TEXT NOT NULL,
    token_expires_at TEXT NOT NULL,
    token_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'connected' CHECK (status IN ('connected', 'stale', 'revoked', 'quota_error', 'disconnected')),
    health_message TEXT NOT NULL DEFAULT 'Healthy',
    simulate_mode TEXT NOT NULL DEFAULT 'normal' CHECK (simulate_mode IN ('normal', 'stale', 'quota_error', 'revoked', 'partial')),
    last_synced_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (agency_id, client_id, provider)
);

CREATE TABLE IF NOT EXISTS oauth_states (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK (provider IN ('ga4', 'google_ads')),
    state_token_hash TEXT NOT NULL UNIQUE,
    scope TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    connection_id TEXT NOT NULL REFERENCES data_connections(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed', 'rate_limited')),
    rows_fetched INTEGER NOT NULL DEFAULT 0,
    pages_fetched INTEGER NOT NULL DEFAULT 0,
    cursor_token TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error_code TEXT,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS sync_cursors (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    connection_id TEXT NOT NULL REFERENCES data_connections(id) ON DELETE CASCADE,
    stream_name TEXT NOT NULL,
    cursor_value TEXT,
    last_window_end TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (connection_id, stream_name)
);

CREATE TABLE IF NOT EXISTS connector_errors (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    connection_id TEXT NOT NULL REFERENCES data_connections(id) ON DELETE CASCADE,
    sync_run_id TEXT REFERENCES sync_runs(id) ON DELETE SET NULL,
    error_code TEXT NOT NULL,
    message TEXT NOT NULL,
    retryable INTEGER NOT NULL DEFAULT 1,
    occurred_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS metric_definitions (
    metric_key TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    category TEXT NOT NULL,
    source_providers_json TEXT NOT NULL,
    unit_type TEXT NOT NULL CHECK (unit_type IN ('count', 'currency', 'percent', 'ratio')),
    formula_description TEXT NOT NULL,
    numerator_metric TEXT,
    denominator_metric TEXT,
    decimals INTEGER NOT NULL DEFAULT 0,
    higher_is_better INTEGER NOT NULL DEFAULT 1,
    attribution_window TEXT NOT NULL DEFAULT 'Same-day / platform default'
);

CREATE TABLE IF NOT EXISTS csv_imports (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    uploaded_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    source_label TEXT NOT NULL DEFAULT 'meta_ads_csv',
    original_filename TEXT NOT NULL,
    storage_rel_path TEXT,
    sha256_checksum TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    header_mapping_json TEXT NOT NULL,
    detected_currency TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    valid_row_count INTEGER NOT NULL DEFAULT 0,
    rejected_row_count INTEGER NOT NULL DEFAULT 0,
    duplicate_row_count INTEGER NOT NULL DEFAULT 0,
    validation_summary_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL CHECK (status IN ('staged', 'validated', 'imported', 'rejected', 'raw_purged')),
    retention_until TEXT NOT NULL,
    created_at TEXT NOT NULL,
    imported_at TEXT,
    raw_deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS csv_import_rows (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    csv_import_id TEXT NOT NULL REFERENCES csv_imports(id) ON DELETE CASCADE,
    row_number INTEGER NOT NULL,
    raw_json TEXT NOT NULL,
    normalized_json TEXT,
    obs_date TEXT,
    dimension_value TEXT,
    currency TEXT,
    validation_status TEXT NOT NULL CHECK (validation_status IN ('valid', 'duplicate', 'invalid')),
    validation_errors_json TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS metric_observations (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    source_provider TEXT NOT NULL,
    connection_id TEXT REFERENCES data_connections(id) ON DELETE SET NULL,
    csv_import_id TEXT REFERENCES csv_imports(id) ON DELETE SET NULL,
    obs_date TEXT NOT NULL,
    dimension_type TEXT NOT NULL DEFAULT 'channel',
    dimension_value TEXT NOT NULL DEFAULT 'all',
    metric_key TEXT NOT NULL REFERENCES metric_definitions(metric_key),
    value_num REAL NOT NULL,
    currency TEXT,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    provenance_ref TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (agency_id, client_id, source_provider, obs_date, dimension_type, dimension_value, metric_key)
);

CREATE INDEX IF NOT EXISTS idx_metric_obs_lookup
    ON metric_observations (agency_id, client_id, obs_date, source_provider, metric_key);

CREATE TABLE IF NOT EXISTS report_templates (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    layout_json TEXT NOT NULL DEFAULT '{}',
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    client_id TEXT NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    template_id TEXT REFERENCES report_templates(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    prev_period_start TEXT NOT NULL,
    prev_period_end TEXT NOT NULL,
    comparison_mode TEXT NOT NULL DEFAULT 'previous_equivalent',
    timezone TEXT NOT NULL,
    currency TEXT NOT NULL,
    current_version_id TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'reviewed', 'approved', 'sent', 'failed')),
    created_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS report_versions (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'reviewed', 'approved', 'sent', 'failed')),
    executive_summary TEXT NOT NULL DEFAULT '',
    executive_summary_edited INTEGER NOT NULL DEFAULT 0,
    validation_status TEXT NOT NULL CHECK (validation_status IN ('clean', 'warnings', 'blocked')),
    validation_issues_json TEXT NOT NULL DEFAULT '[]',
    warnings_acknowledged INTEGER NOT NULL DEFAULT 0,
    acknowledged_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    acknowledged_at TEXT,
    ack_note TEXT,
    data_freshness_json TEXT NOT NULL DEFAULT '{}',
    sources_used_json TEXT NOT NULL DEFAULT '[]',
    html_rel_path TEXT,
    pdf_rel_path TEXT,
    pdf_size_bytes INTEGER NOT NULL DEFAULT 0,
    generated_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    UNIQUE (report_id, version_number)
);

CREATE TABLE IF NOT EXISTS report_sections (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    section_order INTEGER NOT NULL,
    section_key TEXT NOT NULL,
    title TEXT NOT NULL,
    source_provider TEXT NOT NULL,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS report_metrics (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    metric_key TEXT NOT NULL REFERENCES metric_definitions(metric_key),
    source_provider TEXT NOT NULL DEFAULT 'combined',
    current_value REAL,
    previous_value REAL,
    current_state TEXT NOT NULL CHECK (current_state IN ('ok', 'zero', 'missing', 'na')),
    previous_state TEXT NOT NULL CHECK (previous_state IN ('ok', 'zero', 'missing', 'na')),
    abs_change REAL,
    pct_change REAL,
    change_state TEXT NOT NULL CHECK (change_state IN ('ok', 'zero_denominator', 'missing', 'na')),
    unit_type TEXT NOT NULL,
    currency TEXT,
    provenance_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS report_narratives (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    rule_id TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'positive', 'negative', 'warning')),
    metric_ids_json TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    window_label TEXT NOT NULL,
    text TEXT NOT NULL,
    sort_order INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS report_approvals (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('reviewed', 'approved', 'rejected', 'warning_ack', 'sent', 'failed')),
    actor_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_jobs (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('manual', 'scheduled', 'retry')),
    recipients_json TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'blocked', 'sent', 'failed')),
    failure_reason TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    idempotency_key TEXT UNIQUE,
    scheduled_for TEXT,
    executed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_events (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    delivery_job_id TEXT REFERENCES delivery_jobs(id) ON DELETE SET NULL,
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'queued', 'blocked', 'email_sent', 'email_failed', 'retry_succeeded',
        'share_link_created', 'share_link_accessed', 'share_link_revoked'
    )),
    recipient TEXT,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS share_links (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL REFERENCES agencies(id) ON DELETE CASCADE,
    report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    report_version_id TEXT NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    revoked_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_by_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id TEXT PRIMARY KEY,
    agency_id TEXT NOT NULL,
    actor_user_id TEXT,
    actor_email TEXT,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    ip_address TEXT,
    created_at TEXT NOT NULL
);

-- Enforce append-only semantics on audit_events
CREATE TRIGGER IF NOT EXISTS prevent_audit_events_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER IF NOT EXISTS prevent_audit_events_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
