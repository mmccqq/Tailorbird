"""SQLite storage. Rows come back as plain dicts."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per thing the library reads: a Lark page, a project folder,
-- the base resume, or text pasted by hand.
CREATE TABLE IF NOT EXISTS source_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    processed_hash TEXT NOT NULL DEFAULT '',
    files_read TEXT NOT NULL DEFAULT '[]',
    files_skipped TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'new',
    error TEXT NOT NULL DEFAULT '',
    last_read TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS library_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_doc_id INTEGER REFERENCES source_docs(id) ON DELETE SET NULL,
    type TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    organization TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    dates TEXT NOT NULL DEFAULT '',
    what_i_did TEXT NOT NULL DEFAULT '',
    results TEXT NOT NULL DEFAULT '[]',
    skills TEXT NOT NULL DEFAULT '[]',
    stories TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL DEFAULT '',
    gaps TEXT NOT NULL DEFAULT '[]',
    confirmed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage TEXT NOT NULL DEFAULT 'extracting',
    company TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    job_type TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL,
    posting_date TEXT,
    posting_date_evidence TEXT NOT NULL DEFAULT '',
    deadline TEXT,
    no_deadline INTEGER NOT NULL DEFAULT 0,
    deadline_evidence TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '[]',
    match TEXT,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'Saved',
    applied_date TEXT,
    folder TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    warnings TEXT NOT NULL DEFAULT '[]',
    docx_path TEXT NOT NULL DEFAULT '',
    pdf_path TEXT NOT NULL DEFAULT '',
    page_count INTEGER,
    pdf_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (application_id, kind)
);

CREATE TABLE IF NOT EXISTS interview_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interview_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'behavioral',
    answer TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS interview_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    date TEXT,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

-- Prompts the user edited on the Guide page. Defaults live in jobdesk/prompts/*.txt;
-- restoring a default deletes the row. default_hash notices when a newer default ships.
CREATE TABLE IF NOT EXISTS prompts (
    key TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    default_hash TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    ref_type TEXT NOT NULL DEFAULT '',
    ref_id INTEGER,
    status TEXT NOT NULL DEFAULT 'queued',
    progress TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    retry_at TEXT,
    cost_usd REAL NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL REFERENCES source_docs(id) ON DELETE CASCADE,
    entry_id INTEGER REFERENCES library_entries(id) ON DELETE CASCADE,
    proposed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS personal_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    body TEXT NOT NULL,
    sharing TEXT NOT NULL CHECK(sharing IN ('private', 'context', 'include'))
);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    content TEXT NOT NULL,
    notes TEXT NOT NULL,
    warnings TEXT NOT NULL,
    docx BLOB NOT NULL,
    pdf BLOB,
    fingerprint TEXT NOT NULL,
    resume_id INTEGER,
    approved_at TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS version_history ON versions(application_id,kind,id);
CREATE TABLE IF NOT EXISTS baseline_reviews (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    cache_key TEXT NOT NULL,
    report TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
    report TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

# Existing installations keep their rows; these columns are added when missing.
ADDITIONS = {
    # folder: the subfolder an entry was read from, relative to its source folder ("" for the folder itself).
    # properties: the user's own fields on an entry, a JSON list of {id, name, value, seen_by}.
    "library_entries": {"achievements": "[]", "links": "{}", "folder": "", "properties": "[]"},
    # setup: a course folder's setup as JSON ("" for a plain project folder or a document).
    "source_docs": {"excerpt": "", "setup": ""},
    "jobs": {"requirements": "null", "requirement_warnings": "[]"},
    "versions": {"publication": "published"},
    "applications": {"preferences": "{}"},
    "tasks": {"options": "{}"},
}


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today() -> str:
    return date.today().isoformat()


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.db_path(), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with tx() as conn:
        conn.executescript(SCHEMA)
        for table, columns in ADDITIONS.items():
            present = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, default in columns.items():
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")
        # The separate writing rules were folded into the prompt files (see jobdesk/prompts).
        conn.execute("DROP TABLE IF EXISTS guide")
        for key, value in config.default_settings().items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))
    _let_entries_live_without_a_source()


def _let_entries_live_without_a_source() -> None:
    """In an older database, removing a source deletes its entries. Change that once: an entry's source becomes
    optional, and removing the source only empties it. All or nothing: any problem leaves the table as it was."""
    with tx() as conn:
        rules = {r["from"]: r["on_delete"] for r in conn.execute("PRAGMA foreign_key_list(library_entries)").fetchall()}
        if rules["source_doc_id"] == "SET NULL":
            return
        if sqlite3.sqlite_version_info < (3, 35):
            raise RuntimeError(f"Tailorbird needs SQLite 3.35 or newer, and this Python has {sqlite3.sqlite_version}. "
                               "Nothing in your library was changed. Install a newer Python, delete the .venv folder "
                               "and start again.")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ALTER TABLE library_entries RENAME COLUMN source_doc_id TO old_source_doc_id")
            conn.execute("ALTER TABLE library_entries ADD COLUMN source_doc_id INTEGER "
                         "REFERENCES source_docs(id) ON DELETE SET NULL")
            conn.execute("UPDATE library_entries SET source_doc_id = old_source_doc_id")
            _check_sources_copied(conn)
            conn.execute("ALTER TABLE library_entries DROP COLUMN old_source_doc_id")
        except Exception as exc:
            raise RuntimeError("Tailorbird couldn't prepare your library for entries without a source. The change was "
                               f"undone, and your entries are as they were. Reason: {exc}") from exc


def _check_sources_copied(conn: sqlite3.Connection) -> None:
    wrong = conn.execute("SELECT COUNT(*) FROM library_entries WHERE source_doc_id IS NOT old_source_doc_id").fetchone()[0]
    if wrong:
        raise ValueError(f"{wrong} entries lost their source.")


def query(sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    with tx() as conn:
        return [dict(row) for row in conn.execute(sql, params).fetchall()]


def one(sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple | list = ()) -> int:
    """Run a write statement and return the last inserted row id."""
    with tx() as conn:
        cur = conn.execute(sql, params)
        return cur.lastrowid or 0


def get_setting(key: str) -> str:
    row = one("SELECT value FROM settings WHERE key = ?", (key,))
    if row is not None:
        return row["value"]
    return config.default_settings().get(key, "")


def set_setting(key: str, value: str) -> None:
    execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
