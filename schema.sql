-- 蝦皮帳務工作台 PostgreSQL v1 資料庫結構（單帳套架構）
-- 適用 PostgreSQL 16+，支援百萬筆級明細索引與本地原件附件管理。
-- 註：保留 ledgers 表與既有資料表之 ledger_code 欄位／主鍵／索引以維持既有單庫零破壞升級相容，
--     不再預置硬編碼年度列，單一帳套識別由應用層動態解析與保護。

CREATE TABLE IF NOT EXISTS ledgers (
    code        TEXT PRIMARY KEY,
    year        TEXT NOT NULL UNIQUE,
    label       TEXT NOT NULL,
    is_active   BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 單帳套守衛：只允許存在一列，記錄目前唯一帳套代碼；由 _apply_schema 維護並供觸發器與即時寫入守衛使用。
CREATE TABLE IF NOT EXISTS t_single_ledger_guard (
    id          SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    ledger_code TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS attachments (
    token        TEXT PRIMARY KEY,
    ledger_code  TEXT NOT NULL,
    table_name   TEXT NOT NULL,
    record_id    TEXT NOT NULL,
    field_name   TEXT NOT NULL,
    filename     TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    size_bytes   BIGINT NOT NULL DEFAULT 0,
    storage_path TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_attachments_rec ON attachments (ledger_code, table_name, record_id);
CREATE INDEX IF NOT EXISTS idx_attachments_sha ON attachments (sha256);
CREATE INDEX IF NOT EXISTS idx_attachments_ledger_token ON attachments (ledger_code, token);
CREATE INDEX IF NOT EXISTS idx_attachments_storage_path ON attachments (storage_path);

-- ==================== 基礎維度主檔 ====================

CREATE TABLE IF NOT EXISTS t_01_company (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    name        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'名稱：公司／自然人', '')) STORED,
    tax_id      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'統一編號／身分證字號', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t01_ledger_taxid ON t_01_company (ledger_code, tax_id);
CREATE INDEX IF NOT EXISTS idx_t01_ledger_seq ON t_01_company (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_02_person (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    name        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'名稱', '')) STORED,
    role        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'角色', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t02_ledger_role ON t_02_person (ledger_code, role);

CREATE TABLE IF NOT EXISTS t_03_bank (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    bank_name   TEXT GENERATED ALWAYS AS (COALESCE(fields->>'銀行名稱', '')) STORED,
    bank_acct   TEXT GENERATED ALWAYS AS (COALESCE(fields->>'銀行帳號', '')) STORED,
    holder      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'銀行戶名', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t03_ledger ON t_03_bank (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_04_phone (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    phone_no    TEXT GENERATED ALWAYS AS (COALESCE(fields->>'電話號碼', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t04_ledger ON t_04_phone (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_05_shop (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣場帳號', '')) STORED,
    shop_no     TEXT GENERATED ALWAYS AS (COALESCE(fields->>'蝦皮賣場編號', '')) STORED,
    acct_type   TEXT GENERATED ALWAYS AS (COALESCE(fields->>'進帳彙總類型', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t05_ledger_acct ON t_05_shop (ledger_code, acct);

CREATE TABLE IF NOT EXISTS t_rate (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月KEY', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_trate_ledger_ym ON t_rate (ledger_code, ym_key);

-- 輔助主檔表（保留既有單庫結構相容性）
CREATE TABLE IF NOT EXISTS t_06_company_history (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t06_ledger ON t_06_company_history (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_07_shop_inspect (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t07_ledger ON t_07_shop_inspect (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_08_shop_owner (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t08_ledger ON t_08_shop_owner (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_09_shop_vendor (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t09_ledger ON t_09_shop_vendor (ledger_code, seq);

-- ==================== 對帳單與海關稅單 ====================

CREATE TABLE IF NOT EXISTS t_10_settlement (
    record_id    TEXT PRIMARY KEY,
    ledger_code  TEXT NOT NULL,
    seq          BIGSERIAL,
    fields       JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_key   TEXT GENERATED ALWAYS AS (COALESCE(fields->>'報表識別號', '')) STORED,
    serial_no    TEXT GENERATED ALWAYS AS (COALESCE(fields->>'銷帳序號', '')) STORED,
    check_result TEXT GENERATED ALWAYS AS (COALESCE(fields->>'檢核結果', '')) STORED,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t10_ledger_serial ON t_10_settlement (ledger_code, serial_no);
CREATE INDEX IF NOT EXISTS idx_t10_ledger_acct_serial ON t_10_settlement (ledger_code, (COALESCE(fields->>'賣場帳號', '')), serial_no);
CREATE INDEX IF NOT EXISTS idx_t10_ledger_seq ON t_10_settlement (ledger_code, seq);

CREATE TABLE IF NOT EXISTS t_11_settlement_detail (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    parent_rid  TEXT GENERATED ALWAYS AS (COALESCE(fields->'對帳單彙總'->>0, '')) STORED,
    serial_no   TEXT GENERATED ALWAYS AS (COALESCE(fields->>'銷帳序號', '')) STORED,
    order_no    TEXT GENERATED ALWAYS AS (COALESCE(fields->>'訂單編號', '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'蝦皮帳號', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE t_11_settlement_detail
    ADD COLUMN IF NOT EXISTS parent_rid TEXT GENERATED ALWAYS AS (COALESCE(fields->'對帳單彙總'->>0, '')) STORED;
CREATE INDEX IF NOT EXISTS idx_t11_ledger_parent ON t_11_settlement_detail (ledger_code, parent_rid);
CREATE INDEX IF NOT EXISTS idx_t11_ledger_serial ON t_11_settlement_detail (ledger_code, serial_no);
CREATE INDEX IF NOT EXISTS idx_t11_ledger_order ON t_11_settlement_detail (ledger_code, order_no);

CREATE TABLE IF NOT EXISTS t_12_tax (
    record_id    TEXT PRIMARY KEY,
    ledger_code  TEXT NOT NULL,
    seq          BIGSERIAL,
    fields       JSONB NOT NULL DEFAULT '{}'::jsonb,
    tax_no       TEXT GENERATED ALWAYS AS (COALESCE(fields->>'稅單號碼', '')) STORED,
    tax_id       TEXT GENERATED ALWAYS AS (COALESCE(fields->>'統一編號', '')) STORED,
    taxpayer     TEXT GENERATED ALWAYS AS (COALESCE(fields->>'納稅義務人', '')) STORED,
    carrier      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'快遞業者', '')) STORED,
    import_ym    TEXT GENERATED ALWAYS AS (COALESCE(fields->>'進口年月', '')) STORED,
    check_result TEXT GENERATED ALWAYS AS (COALESCE(fields->>'檢核結果', '')) STORED,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t12_ledger_taxno ON t_12_tax (ledger_code, tax_no);
CREATE INDEX IF NOT EXISTS idx_t12_ledger_fields_taxno ON t_12_tax (ledger_code, (fields->>'稅單號碼'));
CREATE INDEX IF NOT EXISTS idx_t12_ledger_taxid ON t_12_tax (ledger_code, tax_id);
CREATE INDEX IF NOT EXISTS idx_t12_ledger_ym ON t_12_tax (ledger_code, import_ym);
CREATE INDEX IF NOT EXISTS idx_t12_ledger_check ON t_12_tax (ledger_code, check_result);
CREATE INDEX IF NOT EXISTS idx_t12_ledger_seq ON t_12_tax (ledger_code, seq);

-- ==================== 進帳報表與百萬筆級明細 ====================

CREATE TABLE IF NOT EXISTS t_income_summary (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_key  TEXT GENERATED ALWAYS AS (COALESCE(fields->>'報表識別號', '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣場帳號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月KEY', '')) STORED,
    shop_rid    TEXT GENERATED ALWAYS AS (COALESCE(fields->'關聯：賣場'->>0, '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tincsum_ledger_key ON t_income_summary (ledger_code, report_key);
CREATE INDEX IF NOT EXISTS idx_tincsum_ledger_acct_ym ON t_income_summary (ledger_code, acct, ym_key);
CREATE INDEX IF NOT EXISTS idx_tincsum_ledger_acct_start ON t_income_summary (ledger_code, acct, (COALESCE(fields->>'期間起', '')));

CREATE TABLE IF NOT EXISTS t_income (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_rid  TEXT GENERATED ALWAYS AS (COALESCE(fields->'關聯：進帳報表'->>0, '')) STORED,
    report_key  TEXT GENERATED ALWAYS AS (COALESCE(fields->>'所屬報表識別號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'所屬結算年月KEY', '')) STORED,
    order_no    TEXT GENERATED ALWAYS AS (COALESCE(fields->>'訂單編號', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tincome_ledger_rid ON t_income (ledger_code, report_rid);
CREATE INDEX IF NOT EXISTS idx_tincome_ledger_key ON t_income (ledger_code, report_key);
CREATE INDEX IF NOT EXISTS idx_tincome_ledger_ym ON t_income (ledger_code, ym_key);
CREATE INDEX IF NOT EXISTS idx_tincome_ledger_order ON t_income (ledger_code, order_no);

CREATE TABLE IF NOT EXISTS t_service_fee (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_rid  TEXT GENERATED ALWAYS AS (COALESCE(fields->'關聯：進帳報表'->>0, '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'所屬結算年月KEY', '')) STORED,
    order_no    TEXT GENERATED ALWAYS AS (COALESCE(fields->>'訂單編號', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tfee_ledger_rid ON t_service_fee (ledger_code, report_rid);
CREATE INDEX IF NOT EXISTS idx_tfee_ledger_ym ON t_service_fee (ledger_code, ym_key);
CREATE INDEX IF NOT EXISTS idx_tfee_ledger_order ON t_service_fee (ledger_code, order_no);

CREATE TABLE IF NOT EXISTS t_adjustment (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_rid  TEXT GENERATED ALWAYS AS (COALESCE(fields->'關聯：進帳報表'->>0, '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'所屬結算年月KEY', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tadj_ledger_rid ON t_adjustment (ledger_code, report_rid);
CREATE INDEX IF NOT EXISTS idx_tadj_ledger_acct_start ON t_adjustment (ledger_code, (COALESCE(fields->>'賣家帳號', '')), (COALESCE(fields->>'期間起', '')));

CREATE TABLE IF NOT EXISTS t_adjustment_detail (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    adj_rid     TEXT GENERATED ALWAYS AS (COALESCE(fields->'關聯：Adjustment'->>0, '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣家帳號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'所屬結算年月KEY', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_tadjd_ledger_adjrid ON t_adjustment_detail (ledger_code, adj_rid);
CREATE INDEX IF NOT EXISTS idx_tadjd_ledger_acct_ym ON t_adjustment_detail (ledger_code, acct, ym_key);
CREATE INDEX IF NOT EXISTS idx_tadjd_ledger_ident ON t_adjustment_detail (ledger_code, (COALESCE(fields->>'識別', '')));

-- ==================== 錢包報表、提領與雜支 ====================

CREATE TABLE IF NOT EXISTS t_wallet_report (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_key  TEXT GENERATED ALWAYS AS (COALESCE(fields->>'報表識別號', '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣家帳號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月KEY', '')) STORED,
    batch       TEXT GENERATED ALWAYS AS (COALESCE(fields->>'批次', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_twr_ledger_acct_ym ON t_wallet_report (ledger_code, acct, ym_key);
CREATE INDEX IF NOT EXISTS idx_twr_ledger_acct_period ON t_wallet_report (ledger_code, acct, (COALESCE(fields->>'開始日期', '')), (COALESCE(fields->>'結束日期', '')));

CREATE TABLE IF NOT EXISTS t_wallet_detail (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    report_rid  TEXT GENERATED ALWAYS AS (COALESCE(fields->'關聯：Transaction Report'->>0, '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣家帳號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月KEY', '')) STORED,
    tx_id       TEXT GENERATED ALWAYS AS (COALESCE(fields->>'交易識別', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_twd_ledger_rid ON t_wallet_detail (ledger_code, report_rid);
CREATE INDEX IF NOT EXISTS idx_twd_ledger_acct_ym ON t_wallet_detail (ledger_code, acct, ym_key);
CREATE INDEX IF NOT EXISTS idx_twd_ledger_txid ON t_wallet_detail (ledger_code, tx_id);

CREATE TABLE IF NOT EXISTS t_15_batch_withdraw (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    batch_key   TEXT GENERATED ALWAYS AS (COALESCE(fields->>'識別號', '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣場帳號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月KEY', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t15_ledger_key ON t_15_batch_withdraw (ledger_code, batch_key);

CREATE TABLE IF NOT EXISTS t_16_withdraw (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    wd_id       TEXT GENERATED ALWAYS AS (COALESCE(fields->>'提領識別碼', '')) STORED,
    acct        TEXT GENERATED ALWAYS AS (COALESCE(fields->>'賣場帳號', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月KEY', '')) STORED,
    batch       TEXT GENERATED ALWAYS AS (COALESCE(fields->>'批次選擇', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t16_ledger_acct_ym ON t_16_withdraw (ledger_code, acct, ym_key);
CREATE INDEX IF NOT EXISTS idx_t16_ledger_wdid ON t_16_withdraw (ledger_code, wd_id);

CREATE TABLE IF NOT EXISTS t_17_expense (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    seq         BIGSERIAL,
    fields      JSONB NOT NULL DEFAULT '{}'::jsonb,
    exp_id      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'編號', fields->>'支出識別碼', '')) STORED,
    ym_key      TEXT GENERATED ALWAYS AS (COALESCE(fields->>'結算年月', fields->>'結算年月KEY', '')) STORED,
    op          TEXT GENERATED ALWAYS AS (COALESCE(fields->>'營運商', '')) STORED,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_t17_ledger_ym ON t_17_expense (ledger_code, ym_key);

-- ==================== 月度關帳鎖定與操作稽核紀錄 ====================

CREATE TABLE IF NOT EXISTS closed_months (
    ledger_code TEXT NOT NULL,
    ym_key      TEXT NOT NULL,
    locked_by   TEXT NOT NULL DEFAULT '管理者',
    note        TEXT NOT NULL DEFAULT '',
    locked_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ledger_code, ym_key)
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id          BIGSERIAL PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    table_name  TEXT NOT NULL,
    record_id   TEXT NOT NULL DEFAULT '',
    action      TEXT NOT NULL,
    ym_key      TEXT NOT NULL DEFAULT '',
    operator    TEXT NOT NULL DEFAULT '系統使用者',
    summary     TEXT NOT NULL DEFAULT '',
    before_data JSONB,
    after_data  JSONB,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_audit_ledger_time ON audit_logs (ledger_code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_ledger_tbl_ym ON audit_logs (ledger_code, table_name, ym_key);
CREATE INDEX IF NOT EXISTS idx_audit_ledger_action ON audit_logs (ledger_code, action);

-- ==================== 營運商匯差歷史規則 ====================

CREATE TABLE IF NOT EXISTS t_operator_rate_spread (
    record_id      TEXT PRIMARY KEY,
    ledger_code    TEXT NOT NULL,
    op_name        TEXT NOT NULL,
    effective_from DATE NOT NULL,
    effective_to   DATE,
    spread         NUMERIC(12,6) NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    updated_by     TEXT NOT NULL DEFAULT '管理者',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_op_spread_ledger_op ON t_operator_rate_spread (ledger_code, op_name, effective_from DESC);

-- ==================== 雜支帳本細項分類主檔 ====================

CREATE TABLE IF NOT EXISTS t_expense_subitem (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    name        TEXT NOT NULL,
    norm_name   TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 100,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    deleted_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_exp_subitem_ledger_active
    ON t_expense_subitem (ledger_code, is_active, sort_order, name);
CREATE UNIQUE INDEX IF NOT EXISTS uq_exp_subitem_ledger_norm_active
    ON t_expense_subitem (ledger_code, norm_name)
    WHERE is_active = TRUE;

-- ==================== 報表批次上傳歷史與每檔明細持久化 ====================

CREATE TABLE IF NOT EXISTS t_upload_batch (
    batch_id          TEXT PRIMARY KEY,
    ledger_code       TEXT NOT NULL,
    source_mode       TEXT NOT NULL DEFAULT 'remote_http',
    source_label      TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'running',
    expected_total    INTEGER NOT NULL DEFAULT 0,
    manifest_sealed   BOOLEAN NOT NULL DEFAULT FALSE,
    total_files       INTEGER NOT NULL DEFAULT 0,
    pending_count     INTEGER NOT NULL DEFAULT 0,
    running_count     INTEGER NOT NULL DEFAULT 0,
    success_count     INTEGER NOT NULL DEFAULT 0,
    duplicate_count   INTEGER NOT NULL DEFAULT 0,
    review_count      INTEGER NOT NULL DEFAULT 0,
    failed_count      INTEGER NOT NULL DEFAULT 0,
    interrupted_count INTEGER NOT NULL DEFAULT 0,
    segment_size      INTEGER NOT NULL DEFAULT 200,
    server_run_id     TEXT NOT NULL DEFAULT '',
    cancel_requested  BOOLEAN NOT NULL DEFAULT FALSE,
    note              TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ
);
ALTER TABLE t_upload_batch ADD COLUMN IF NOT EXISTS expected_total INTEGER NOT NULL DEFAULT 0;
ALTER TABLE t_upload_batch ADD COLUMN IF NOT EXISTS manifest_sealed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE t_upload_batch ADD COLUMN IF NOT EXISTS review_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE t_upload_batch ADD COLUMN IF NOT EXISTS cancel_requested BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS idx_upbatch_ledger_created
    ON t_upload_batch (ledger_code, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_upbatch_ledger_status
    ON t_upload_batch (ledger_code, status, created_at DESC);

CREATE TABLE IF NOT EXISTS t_upload_batch_item (
    item_id           TEXT PRIMARY KEY,
    batch_id          TEXT NOT NULL REFERENCES t_upload_batch(batch_id) ON DELETE CASCADE,
    ledger_code       TEXT NOT NULL,
    seq               BIGSERIAL,
    relative_path     TEXT NOT NULL,
    source_key        TEXT NOT NULL DEFAULT '',
    file_name         TEXT NOT NULL,
    file_size         BIGINT NOT NULL DEFAULT 0,
    file_mtime_ms     BIGINT NOT NULL DEFAULT 0,
    file_fingerprint  TEXT NOT NULL DEFAULT '',
    file_sha256       TEXT NOT NULL DEFAULT '',
    rebind_required   BOOLEAN NOT NULL DEFAULT FALSE,
    report_kind       TEXT NOT NULL DEFAULT 'unknown',
    stage             TEXT NOT NULL DEFAULT 'queued',
    status            TEXT NOT NULL DEFAULT 'pending',
    error_message     TEXT NOT NULL DEFAULT '',
    last_error        TEXT NOT NULL DEFAULT '',
    last_error_at     TIMESTAMPTZ,
    attempt_history   JSONB NOT NULL DEFAULT '[]'::jsonb,
    review_data       JSONB,
    target_table      TEXT NOT NULL DEFAULT '',
    target_record_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    business_keys     JSONB NOT NULL DEFAULT '[]'::jsonb,
    retry_count       INTEGER NOT NULL DEFAULT 0,
    claim_version     INTEGER NOT NULL DEFAULT 0,
    lease_expires_at  TIMESTAMPTZ,
    started_at        TIMESTAMPTZ,
    finished_at       TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (batch_id, relative_path)
);
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS source_key TEXT NOT NULL DEFAULT '';
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS file_sha256 TEXT NOT NULL DEFAULT '';
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS rebind_required BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS last_error TEXT NOT NULL DEFAULT '';
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS last_error_at TIMESTAMPTZ;
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS attempt_history JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS review_data JSONB;
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS claim_version INTEGER NOT NULL DEFAULT 0;
ALTER TABLE t_upload_batch_item ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_upitem_batch_seq
    ON t_upload_batch_item (ledger_code, batch_id, seq ASC);
CREATE INDEX IF NOT EXISTS idx_upitem_batch_status
    ON t_upload_batch_item (ledger_code, batch_id, status, seq ASC);
CREATE INDEX IF NOT EXISTS idx_upitem_batch_relpath
    ON t_upload_batch_item (ledger_code, batch_id, relative_path);
CREATE INDEX IF NOT EXISTS idx_upitem_ledger_running_lease
    ON t_upload_batch_item (ledger_code, status, lease_expires_at)
    WHERE status = 'running';

-- 提交結果不明（commit 例外／逾時）之待核對識別：保存本次專屬附件、created record ids 與版本，供後續有界重新核對
CREATE TABLE IF NOT EXISTS t_upload_commit_watch (
    batch_id      TEXT NOT NULL,
    item_id       TEXT NOT NULL,
    ledger_code   TEXT NOT NULL,
    claim_version INTEGER NOT NULL DEFAULT 0,
    info          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (batch_id, item_id)
);
CREATE INDEX IF NOT EXISTS idx_upwatch_ledger_batch
    ON t_upload_commit_watch (ledger_code, batch_id, item_id);

-- ==================== 系統主動通知設定與推播紀錄（門號到期提醒等） ====================

CREATE TABLE IF NOT EXISTS t_notify_config (
    ledger_code  TEXT NOT NULL,
    notify_type  TEXT NOT NULL,
    enabled      BOOLEAN NOT NULL DEFAULT FALSE,
    config       JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (ledger_code, notify_type)
);

CREATE TABLE IF NOT EXISTS t_notify_log (
    id           BIGSERIAL PRIMARY KEY,
    ledger_code  TEXT NOT NULL,
    notify_type  TEXT NOT NULL,
    send_date    TEXT NOT NULL DEFAULT '',
    trigger_mode TEXT NOT NULL DEFAULT 'schedule',
    status       TEXT NOT NULL DEFAULT 'sent',
    due_count    INTEGER NOT NULL DEFAULT 0,
    overdue_cnt  INTEGER NOT NULL DEFAULT 0,
    soon_cnt     INTEGER NOT NULL DEFAULT 0,
    summary      TEXT NOT NULL DEFAULT '',
    error_msg    TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_notify_log_ledger_time
    ON t_notify_log (ledger_code, notify_type, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_notify_log_ledger_date
    ON t_notify_log (ledger_code, notify_type, send_date, trigger_mode, status);

-- ==================== 收支管理（營業項目、會計科目與收支流水帳） ====================

CREATE TABLE IF NOT EXISTS t_cf_project (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    code        TEXT NOT NULL,
    norm_code   TEXT NOT NULL,
    name        TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 100,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    deleted_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cf_project_ledger_active
    ON t_cf_project (ledger_code, is_active, sort_order, code);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cf_project_ledger_norm_active
    ON t_cf_project (ledger_code, norm_code)
    WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS t_cf_subject (
    record_id    TEXT PRIMARY KEY,
    ledger_code  TEXT NOT NULL,
    code         TEXT NOT NULL,
    norm_code    TEXT NOT NULL,
    name         TEXT NOT NULL,
    project_code TEXT NOT NULL,
    txn_scope    TEXT NOT NULL DEFAULT 'both',
    sort_order   INTEGER NOT NULL DEFAULT 100,
    is_active    BOOLEAN NOT NULL DEFAULT TRUE,
    deleted_at   TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE t_cf_subject ADD COLUMN IF NOT EXISTS txn_scope TEXT NOT NULL DEFAULT 'both';
CREATE INDEX IF NOT EXISTS idx_cf_subject_ledger_active
    ON t_cf_subject (ledger_code, is_active, sort_order, code);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cf_subject_ledger_norm_active
    ON t_cf_subject (ledger_code, norm_code)
    WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS t_cf_entry (
    record_id         TEXT PRIMARY KEY,
    ledger_code       TEXT NOT NULL,
    seq               BIGSERIAL,
    ym_key            TEXT NOT NULL,
    entry_date        TEXT NOT NULL,
    project_code      TEXT NOT NULL,
    project_name      TEXT NOT NULL DEFAULT '',
    subject_record_id TEXT NOT NULL DEFAULT '',
    subject_code      TEXT NOT NULL,
    subject_name      TEXT NOT NULL,
    summary           TEXT NOT NULL DEFAULT '',
    voucher           TEXT NOT NULL DEFAULT '無',
    txn_type          TEXT NOT NULL DEFAULT '支出',
    amount            NUMERIC(14,2) NOT NULL DEFAULT 0,
    orig_cur          TEXT NOT NULL DEFAULT '',
    orig_amt          NUMERIC(14,2),
    fx_rate           NUMERIC(12,6),
    channel           TEXT NOT NULL DEFAULT '零用金',
    vendor            TEXT NOT NULL DEFAULT '',
    payer             TEXT NOT NULL DEFAULT '',
    note              TEXT NOT NULL DEFAULT '',
    client_request_id TEXT NOT NULL DEFAULT '',
    request_fingerprint TEXT NOT NULL DEFAULT '',
    attachments       JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE t_cf_entry ADD COLUMN IF NOT EXISTS project_name TEXT NOT NULL DEFAULT '';
ALTER TABLE t_cf_entry ADD COLUMN IF NOT EXISTS subject_record_id TEXT NOT NULL DEFAULT '';
ALTER TABLE t_cf_entry ADD COLUMN IF NOT EXISTS client_request_id TEXT NOT NULL DEFAULT '';
ALTER TABLE t_cf_entry ADD COLUMN IF NOT EXISTS request_fingerprint TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_cf_entry_ledger_ym
    ON t_cf_entry (ledger_code, ym_key, entry_date DESC, seq DESC);
CREATE INDEX IF NOT EXISTS idx_cf_entry_ledger_subj
    ON t_cf_entry (ledger_code, subject_code);
CREATE INDEX IF NOT EXISTS idx_cf_entry_ledger_proj
    ON t_cf_entry (ledger_code, project_code);
CREATE INDEX IF NOT EXISTS idx_cf_entry_ledger_subj_rid
    ON t_cf_entry (ledger_code, subject_record_id)
    WHERE subject_record_id <> '';
CREATE UNIQUE INDEX IF NOT EXISTS uq_cf_entry_ledger_client_req
    ON t_cf_entry (ledger_code, client_request_id)
    WHERE client_request_id <> '';

CREATE TABLE IF NOT EXISTS t_cf_option (
    record_id   TEXT PRIMARY KEY,
    ledger_code TEXT NOT NULL,
    opt_type    TEXT NOT NULL,
    name        TEXT NOT NULL,
    norm_name   TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 100,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    deleted_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cf_option_ledger_active
    ON t_cf_option (ledger_code, opt_type, is_active, sort_order, name);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cf_option_ledger_type_norm_active
    ON t_cf_option (ledger_code, opt_type, norm_name)
    WHERE is_active = TRUE;
