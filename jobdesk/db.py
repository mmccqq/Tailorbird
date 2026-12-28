"""SQLite storage. Rows come back as plain dicts."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- The kinds of entries. fields: a JSON list of {id, field_type, name, seen_by}, in the order the form asks for them.
CREATE TABLE IF NOT EXISTS entry_types (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    section TEXT NOT NULL,
    fields TEXT NOT NULL,
    show INTEGER NOT NULL DEFAULT 1,
    built_in INTEGER NOT NULL DEFAULT 0
);

-- fields: every text of an entry in one JSON list of {id, field_type, name, value, seen_by}.
-- sources: the folders, links or files it comes from, a JSON list of {ref}. A line that was read also has
-- {read_at, fingerprint, files, skipped}.
CREATE TABLE IF NOT EXISTS library_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL REFERENCES entry_types(key),
    title TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '[]',
    sources TEXT NOT NULL DEFAULT '[]',
    gaps TEXT NOT NULL DEFAULT '[]',
    confirmed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- draft: 1 for one that an import wrote, until the user confirms its entry or saves the story.
CREATE TABLE IF NOT EXISTS stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    draft INTEGER NOT NULL DEFAULT 0,
    entry_id INTEGER REFERENCES library_entries(id) ON DELETE SET NULL
);

-- What the user chose to import: a row for each folder, link, file or pasted text (then ref is empty). run: the rows that
-- New entries shows together. course: a course folder's setup. added, already: the new entries, and the ones that were
-- there before, as JSON lists of ids. added is empty until the row was read.
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run INTEGER NOT NULL,
    ref TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    course TEXT NOT NULL DEFAULT '{}',
    added TEXT NOT NULL DEFAULT '',
    already TEXT NOT NULL DEFAULT '[]',
    left_out TEXT NOT NULL DEFAULT '{}'
);

-- What a read of an entry's Source suggests. field: a field's id, "story" or "gap". found: whether the quote really is in
-- the source. skipped_at: empty while the suggestion waits. One the user accepted is deleted, because it is in the entry.
CREATE TABLE IF NOT EXISTS suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_id INTEGER NOT NULL REFERENCES library_entries(id) ON DELETE CASCADE,
    ref TEXT NOT NULL,
    action TEXT NOT NULL,
    field TEXT NOT NULL,
    old TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    place TEXT NOT NULL DEFAULT '',
    found INTEGER NOT NULL DEFAULT 0,
    skipped_at TEXT NOT NULL DEFAULT ''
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
    _start_new_library()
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
        for t in config.built_in_types():
            conn.execute("INSERT OR IGNORE INTO entry_types (key, name, section, fields, show, built_in) VALUES (?, ?, ?, ?, ?, 1)",
                         (t["key"], t["name"], t["section"], dumps(t["fields"]), int(t["show"])))
        _several_lessons(conn)


def _several_lessons(conn: sqlite3.Connection) -> None:
    """Lessons learned was one text and is a list now. A saved text becomes the first lesson, unchanged."""
    for table in ("entry_types", "library_entries"):
        for row in conn.execute(f"SELECT rowid AS at, fields FROM {table}").fetchall():
            fields = loads(row["fields"], [])
            old = [f for f in fields if f["id"] == "lessons" and f["field_type"] == "text"]
            for f in old:
                f["field_type"] = "lessons"
                if "value" in f:  # a type only names the field
                    f["value"] = [{"id": uuid.uuid4().hex[:12], "text": f["value"]}]
            if old:
                conn.execute(f"UPDATE {table} SET fields = ? WHERE rowid = ?", (dumps(fields), row["at"]))


def _start_new_library() -> None:
    """Once, in a database from before the new library: save the old library as a text file, then take it out.

    The user chose an empty start, so nothing is carried over. Everything outside the library stays. All or nothing:
    if the file can't be written or a check fails, the database is as it was.
    """
    with tx() as conn:
        # Not the table source_docs: the version before makes it again when it is started once more on the new library.
        if "source_doc_id" not in {row["name"] for row in conn.execute("PRAGMA table_info(library_entries)")}:
            return
        try:
            conn.execute("BEGIN IMMEDIATE")
            _save_old_library(conn)
            before = _rows_outside_library(conn)
            last = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'library_entries'").fetchone()
            for table in ("import_proposals", "library_entries", "source_docs"):
                conn.execute(f"DROP TABLE IF EXISTS {table}")
            if last:  # numbers go on from the last one: a saved resume's "#12" must never open a new entry
                conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('library_entries', ?)", (last["seq"],))
            if _rows_outside_library(conn) != before:
                raise ValueError("Something outside the library would have changed.")
            conn.execute("DELETE FROM tasks WHERE ref_type IN ('source_doc', 'lark') AND status != 'done'")
            conn.execute("DELETE FROM settings WHERE key IN ('lark_space', 'lark_wiki_url', 'project_folders')")
        except Exception as exc:
            raise RuntimeError("Tailorbird couldn't start the new library. Your data is as it was, and nothing was "
                               f"removed. Reason: {exc}") from exc


def _rows_outside_library(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "AND name NOT IN ('import_proposals', 'library_entries', 'source_docs')")]
    return {name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in names}


def _readable(value: Any, pad: str = "") -> str:
    """Any saved value as plain text: a list as "- " lines, a group of fields as "name: text" lines."""
    if isinstance(value, dict):
        return "\n".join(f"{pad}{k}:\n{_readable(v, pad + '  ')}" if isinstance(v, (dict, list)) else f"{pad}{k}: {v}"
                         for k, v in value.items() if v not in ("", [], {}, None))
    if isinstance(value, list):
        return "\n".join(f"{pad}- {_readable(v, pad + '  ').strip()}" for v in value)
    return str(value)


def _save_old_library(conn: sqlite3.Connection) -> None:
    """Write every text of the old library to one file in the data folder: all columns of all entries, and what the
    user pasted. Text read from a folder, page or file is only named, because it is still there."""
    entries = [dict(r) for r in conn.execute("SELECT * FROM library_entries ORDER BY id")]
    docs = [dict(r) for r in conn.execute("SELECT * FROM source_docs ORDER BY id")]
    if not entries and not docs:
        return
    parts = [f"Your old Tailorbird library, saved {now()} before the new library started empty."]
    for e in entries:
        head = f"Entry #{e.pop('id')} · {e.pop('type')} · {e.pop('title')} · {'confirmed' if e.pop('confirmed') else 'not confirmed'}"
        texts = {k: loads(v, v) if str(v)[:1] in "[{" else v for k, v in e.items()
                 if k not in ("source_doc_id", "created_at", "updated_at")}
        parts.append(f"{'=' * 72}\n{head}\n\n{_readable(texts)}")
    for d in docs:
        pasted = {"pasted notes": d["raw_text"] if d["kind"] == "manual" else "", "pasted conversation": d.get("excerpt", "")}
        parts.append(f"{'=' * 72}\nSource · {d['kind']} · {d['title']}\n\n{_readable({'from': d['ref'], 'link': d['url'], **pasted})}")
    path = config.DATA_DIR / f"old-library-{datetime.now():%Y%m%d-%H%M%S}.txt"
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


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
