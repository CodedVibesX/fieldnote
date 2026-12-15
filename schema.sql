PRAGMA foreign_keys = ON;
PRAGMA temp_store = MEMORY;

CREATE TABLE accounts (
    domain  TEXT NOT NULL COLLATE NOCASE,
    account_domain TEXT NOT NULL UNIQUE,
    company TEXT NOT NULL,
    owner   TEXT NOT NULL
);

CREATE TABLE studies (
    id    TEXT PRIMARY KEY,
    value INTEGER NOT NULL CHECK (value >= 0)
);

CREATE TABLE requests (
    id     INTEGER PRIMARY KEY,
    key    TEXT NOT NULL UNIQUE,
    study  TEXT NOT NULL REFERENCES studies(id),
    focus  TEXT,
    buyer  TEXT NOT NULL,
    source TEXT NOT NULL,
    email  TEXT NOT NULL COLLATE NOCASE,
    owner  TEXT,
    status TEXT NOT NULL CHECK (status IN
           ('assigned', 'review', 'interested', 'meeting', 'suppressed')),
    reason TEXT NOT NULL,
    CHECK (owner IS NOT NULL OR status IN ('review', 'suppressed'))
);

CREATE INDEX requests_by_contact ON requests(email, status);

-- The simulated CRM owns its keys independently of delivery and confirmation.
CREATE TABLE crm_writes (
    write_key  TEXT PRIMARY KEY NOT NULL,
    request_id INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    UNIQUE (request_id, kind)
);

CREATE TABLE outbox (
    write_key  TEXT PRIMARY KEY NOT NULL,
    request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    accepted_tick INTEGER NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'confirmed')),
    UNIQUE (request_id, kind)
);

-- Decimal text preserves provider times beyond SQLite's signed integer range.
CREATE TABLE deliveries (
    event TEXT PRIMARY KEY NOT NULL,
    request TEXT NOT NULL,
    kind TEXT NOT NULL,
    sent TEXT NOT NULL
);

CREATE TABLE resolutions (
    request_id INTEGER PRIMARY KEY REFERENCES requests(id) ON DELETE CASCADE,
    account TEXT NOT NULL REFERENCES accounts(account_domain),
    tick INTEGER NOT NULL
);

CREATE TABLE decisions (
    request_id INTEGER PRIMARY KEY REFERENCES requests(id) ON DELETE CASCADE,
    decision TEXT NOT NULL CHECK (decision IN ('interested', 'not_now')),
    tick INTEGER NOT NULL
);

CREATE TABLE ledger (
    seq INTEGER PRIMARY KEY,
    tick INTEGER NOT NULL,
    request TEXT,
    type TEXT NOT NULL CHECK (type IN
        ('request', 'reply', 'meeting', 'suppress', 'review', 'resolve', 'decide',
         'duplicate', 'stale', 'ignored', 'crash', 'recovered', 'restart')),
    label TEXT NOT NULL,
    detail TEXT NOT NULL,
    writes INTEGER NOT NULL CHECK (writes IN (0, 1)),
    via TEXT NOT NULL CHECK (via IN ('browser', 'webhook', 'recovery', 'reviewer'))
);

-- A contact stop creates one action and a history entry on each related request.
CREATE TABLE events (
    seq        INTEGER PRIMARY KEY,
    request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN
               ('submit', 'interested', 'uncertain', 'stop', 'meeting', 'suppression', 'resolve', 'decide')),
    tick       INTEGER NOT NULL,
    source_time TEXT NOT NULL,
    label      TEXT NOT NULL,
    detail     TEXT NOT NULL,
    ms         REAL NOT NULL CHECK (ms >= 0),
    UNIQUE (request_id, kind)
);

-- A later opt out changes the current route but preserves a recorded meeting.
CREATE VIEW pipeline AS
SELECT r.*,
       m.seq IS NOT NULL AS meeting,
       CASE WHEN r.status = 'meeting' THEN s.value ELSE 0 END AS projected
FROM requests AS r
JOIN studies AS s ON s.id = r.study
LEFT JOIN events AS m ON m.request_id = r.id AND m.kind = 'meeting';

CREATE VIEW metrics AS
SELECT COUNT(*) AS leads,
       COUNT(*) FILTER (WHERE status = 'review') AS review,
       COUNT(*) FILTER (WHERE status = 'suppressed') AS suppressed,
       COALESCE(SUM(meeting), 0) AS meetings,
       COALESCE(SUM(projected), 0) AS projected,
       0 AS won,
       (SELECT COUNT(*) FROM crm_writes) AS writes,
       (SELECT COUNT(*) FROM ledger WHERE type = 'recovered') AS recovered,
       (SELECT COUNT(*) FROM ledger
        WHERE via = 'webhook' AND type IN ('ignored', 'duplicate', 'stale')) AS ignored
FROM pipeline;
