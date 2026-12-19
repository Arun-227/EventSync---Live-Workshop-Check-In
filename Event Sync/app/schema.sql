-- EventSync - Live Workshop Check-In
-- Normalized Relational Schema (SQLite 3 with WAL + Strict Foreign Keys)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('organizer', 'volunteer', 'participant')),
    department TEXT NOT NULL,
    batch TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    venue TEXT NOT NULL,
    organizer_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    FOREIGN KEY (organizer_id) REFERENCES users(id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS workshop_sessions (
    id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    title TEXT NOT NULL,
    room TEXT NOT NULL,
    instructor TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'live', 'closed')),
    token_ttl_seconds INTEGER NOT NULL DEFAULT 120 CHECK (token_ttl_seconds BETWEEN 15 AND 3600),
    created_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES events(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS capacities (
    session_id TEXT PRIMARY KEY,
    max_seats INTEGER NOT NULL CHECK (max_seats > 0),
    checked_in_count INTEGER NOT NULL DEFAULT 0 CHECK (checked_in_count >= 0),
    updated_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES workshop_sessions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS participant_codes (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    participant_user_id TEXT,
    student_ref TEXT NOT NULL,
    display_alias TEXT NOT NULL,
    batch TEXT NOT NULL,
    token_code TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('active', 'checked_in', 'revoked', 'expired')),
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    FOREIGN KEY (session_id) REFERENCES workshop_sessions(id) ON DELETE CASCADE,
    FOREIGN KEY (participant_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS checkins (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    participant_code_id TEXT NOT NULL,
    student_ref TEXT NOT NULL,
    checked_in_by TEXT NOT NULL,
    kiosk_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    checked_in_at TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES workshop_sessions(id) ON DELETE CASCADE,
    FOREIGN KEY (participant_code_id) REFERENCES participant_codes(id) ON DELETE RESTRICT,
    FOREIGN KEY (checked_in_by) REFERENCES users(id) ON DELETE RESTRICT,
    UNIQUE (session_id, participant_code_id),
    UNIQUE (session_id, student_ref)
);

CREATE TABLE IF NOT EXISTS audit_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id TEXT,
    actor_name TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    old_state TEXT NOT NULL,
    new_state TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('SUCCESS', 'REJECTED', 'CONFLICT', 'DENIED')),
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_event ON workshop_sessions(event_id);
CREATE INDEX IF NOT EXISTS idx_codes_token ON participant_codes(token_code);
CREATE INDEX IF NOT EXISTS idx_codes_session_student ON participant_codes(session_id, student_ref);
CREATE INDEX IF NOT EXISTS idx_checkins_session_time ON checkins(session_id, checked_in_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_entries(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_entries(action, result);
