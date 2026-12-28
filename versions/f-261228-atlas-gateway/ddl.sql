-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE gw_policy (
    shop_id VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    config JSON NOT NULL,
    health JSON NOT NULL,
    PRIMARY KEY (shop_id)
);

CREATE TABLE gw_snapshot (
    shop_id VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    reason VARCHAR NOT NULL,
    policy JSON NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (shop_id, version)
);

CREATE TABLE gw_key (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    digest VARCHAR(64) NOT NULL,
    model VARCHAR NOT NULL,
    active BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (digest)
);

CREATE INDEX gw_key_shop ON gw_key (shop_id, active);

CREATE TABLE gw_counter (
    shop_id VARCHAR(100) NOT NULL,
    subject VARCHAR(180) NOT NULL,
    minute INTEGER NOT NULL,
    month INTEGER NOT NULL,
    rpm_used INTEGER NOT NULL,
    monthly_used INTEGER NOT NULL,
    PRIMARY KEY (shop_id, subject)
);

CREATE TABLE gw_call (
    id VARCHAR(48) NOT NULL,
    shop_id VARCHAR NOT NULL,
    principal VARCHAR NOT NULL,
    request_key VARCHAR,
    version INTEGER NOT NULL,
    scene VARCHAR NOT NULL,
    requested VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    cost_cents INTEGER NOT NULL,
    price_version VARCHAR NOT NULL,
    tokens INTEGER NOT NULL,
    fallback BOOLEAN NOT NULL,
    attempts JSON NOT NULL,
    created_at FLOAT NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, principal, request_key)
);

CREATE INDEX gw_pending_calls ON gw_call (shop_id, status, created_at);

CREATE INDEX gw_shop_calls ON gw_call (shop_id, created_at);

CREATE TABLE gw_event (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    kind VARCHAR NOT NULL,
    provider VARCHAR NOT NULL,
    detail VARCHAR NOT NULL,
    call_id VARCHAR,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX gw_shop_events ON gw_event (shop_id, created_at);

CREATE TABLE gw_memory (
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    slots JSON NOT NULL,
    history JSON NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (shop_id, user_id)
);

CREATE TABLE gw_memory_clock (
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (shop_id, user_id)
);

CREATE TABLE gw_projection (
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    values_json JSON NOT NULL,
    PRIMARY KEY (shop_id, user_id)
);

CREATE TABLE gw_erasure (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    user_id VARCHAR NOT NULL,
    deleted INTEGER NOT NULL,
    cached INTEGER NOT NULL,
    retained JSON NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE gw_product (
    shop_id VARCHAR(100) NOT NULL,
    product_id VARCHAR(64) NOT NULL,
    title VARCHAR NOT NULL,
    service VARCHAR NOT NULL,
    PRIMARY KEY (shop_id, product_id)
);

CREATE TABLE gw_comparison (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    result JSON NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (id)
);

CREATE TABLE gw_candidate (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    version INTEGER NOT NULL,
    secret_ref VARCHAR(64) NOT NULL,
    source VARCHAR(16) NOT NULL,
    models JSON NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    remaining INTEGER NOT NULL,
    status VARCHAR(16) NOT NULL,
    gate_run VARCHAR(96),
    created_at FLOAT NOT NULL,
    expires_at FLOAT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX gw_candidate_shop_time ON gw_candidate (shop_id, created_at);

CREATE TABLE gw_handoff (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    initiator VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    submission VARCHAR NOT NULL,
    decision VARCHAR,
    reviewer VARCHAR,
    status VARCHAR NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, submission),
    UNIQUE (shop_id, decision)
);

CREATE INDEX gw_tasks_shop_time ON gw_handoff (shop_id, created_at);

CREATE TABLE gw_assignment (
    task_id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    queue VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (task_id)
);

CREATE TABLE gw_protocol_event (
    shop_id VARCHAR(100) NOT NULL,
    task_id VARCHAR(36) NOT NULL,
    seq INTEGER NOT NULL,
    data JSON NOT NULL,
    PRIMARY KEY (shop_id, task_id, seq)
);

CREATE TABLE gw_exchange (
    id VARCHAR(36) NOT NULL,
    shop_id VARCHAR NOT NULL,
    actor_id VARCHAR NOT NULL,
    role VARCHAR NOT NULL,
    protocol VARCHAR NOT NULL,
    request_json JSON NOT NULL,
    result JSON NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX gw_exchange_shop_time ON gw_exchange (shop_id, created_at);

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

COMMIT;
