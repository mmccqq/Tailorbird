"""The personal library: source documents and the structured entries the AI makes from them."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

from docx import Document

from .. import db, tasks
from ..ai import prompts, schemas

ENTRY_TYPES = ["work", "project", "course", "education", "other"]
KIND_LABELS = {"lark": "Lark Wiki", "project": "Project folder", "resume": "Base resume", "manual": "Pasted notes"}


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- source docs


def list_docs() -> list[dict[str, Any]]:
    docs = db.query("SELECT * FROM source_docs ORDER BY kind, title")
    counts = {
        r["source_doc_id"]: r
        for r in db.query(
            "SELECT source_doc_id, COUNT(*) AS n, SUM(confirmed) AS confirmed FROM library_entries GROUP BY source_doc_id"
        )
    }
    for d in docs:
        c = counts.get(d["id"], {})
        d["entry_count"] = c.get("n", 0) or 0
        d["confirmed_count"] = c.get("confirmed", 0) or 0
        d["kind_label"] = KIND_LABELS.get(d["kind"], d["kind"])
        d["files_read_list"] = db.loads(d["files_read"], [])
        d["files_skipped_list"] = db.loads(d["files_skipped"], [])
        d["active_task"] = (tasks.active_for("source_doc", d["id"]) or [None])[-1]
        last = tasks.latest_for("source_doc", d["id"])
        d["last_task"] = last
    return docs


def get_doc(doc_id: int) -> dict[str, Any] | None:
    return db.one("SELECT * FROM source_docs WHERE id = ?", (doc_id,))


def upsert_doc(kind: str, ref: str, title: str, raw_text: str, url: str = "", h: str | None = None) -> tuple[int, bool]:
    """Insert or update a source document. Returns (id, changed)."""
    h = h or content_hash(raw_text)
    stamp = db.now()
    existing = db.one("SELECT * FROM source_docs WHERE ref = ?", (ref,))
    if existing:
        changed = existing["processed_hash"] != h
        db.execute(
            "UPDATE source_docs SET title = ?, url = ?, raw_text = ?, content_hash = ?, last_read = ?, updated_at = ? WHERE id = ?",
            (title, url, raw_text, h, stamp, stamp, existing["id"]),
        )
        return existing["id"], changed
    doc_id = db.execute(
        "INSERT INTO source_docs (kind, ref, title, url, raw_text, content_hash, last_read, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (kind, ref, title, url, raw_text, h, stamp, stamp, stamp),
    )
    return doc_id, True


def queue_processing(doc_id: int) -> int:
    doc = get_doc(doc_id)
    if doc is None:
        raise ValueError("Source not found")
    kind = "read_project" if doc["kind"] == "project" else "structure_doc"
    verb = "Read project" if doc["kind"] == "project" else "Organize"
    db.execute("UPDATE source_docs SET status = 'processing', error = '' WHERE id = ?", (doc_id,))
    return tasks.enqueue(kind, f"{verb}: {doc['title']}", "source_doc", doc_id)


def delete_doc(doc_id: int) -> None:
    db.execute("DELETE FROM source_docs WHERE id = ?", (doc_id,))


def _doc_failed(task: dict[str, Any], message: str) -> None:
    db.execute("UPDATE source_docs SET status = 'error', error = ? WHERE id = ?", (message, task["ref_id"]))


# -------------------------------------------------------------------- entries


def _decorate(entry: dict[str, Any]) -> dict[str, Any]:
    entry["results_list"] = db.loads(entry["results"], [])
    entry["skills_list"] = db.loads(entry["skills"], [])
    entry["stories_list"] = db.loads(entry["stories"], [])
    entry["gaps_list"] = db.loads(entry["gaps"], [])
    return entry


def list_entries(doc_id: int | None = None, confirmed_only: bool = False) -> list[dict[str, Any]]:
    sql = (
        "SELECT e.*, d.kind AS source_kind, d.title AS source_title, d.url AS source_url, d.ref AS source_ref "
        "FROM library_entries e JOIN source_docs d ON d.id = e.source_doc_id WHERE 1 = 1"
    )
    params: list[Any] = []
    if doc_id is not None:
        sql += " AND e.source_doc_id = ?"
        params.append(doc_id)
    if confirmed_only:
        sql += " AND e.confirmed = 1"
    sql += " ORDER BY CASE e.type WHEN 'work' THEN 0 WHEN 'project' THEN 1 WHEN 'education' THEN 2 WHEN 'course' THEN 3 ELSE 4 END, e.id"
    return [_decorate(e) for e in db.query(sql, params)]


def confirmed_entries() -> list[dict[str, Any]]:
    return list_entries(confirmed_only=True)


def get_entry(entry_id: int) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT e.*, d.kind AS source_kind, d.title AS source_title, d.url AS source_url, d.ref AS source_ref "
        "FROM library_entries e JOIN source_docs d ON d.id = e.source_doc_id WHERE e.id = ?",
        (entry_id,),
    )
    return _decorate(rows[0]) if rows else None


def replace_entries(doc_id: int, entries: list[dict[str, Any]]) -> None:
    stamp = db.now()
    with db.tx() as conn:
        conn.execute("DELETE FROM library_entries WHERE source_doc_id = ?", (doc_id,))
        for e in entries:
            conn.execute(
                "INSERT INTO library_entries (source_doc_id, type, title, organization, location, dates, what_i_did, "
                "results, skills, stories, summary, gaps, confirmed, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    doc_id,
                    e.get("type") if e.get("type") in ENTRY_TYPES else "other",
                    e.get("title", ""),
                    e.get("organization", ""),
                    e.get("location", ""),
                    e.get("dates", ""),
                    e.get("what_i_did", ""),
                    db.dumps(e.get("results", [])),
                    db.dumps(e.get("skills", [])),
                    db.dumps(e.get("stories", [])),
                    e.get("summary", ""),
                    db.dumps(e.get("gaps", [])),
                    stamp,
                    stamp,
                ),
            )


def update_entry(entry_id: int, fields: dict[str, Any]) -> None:
    db.execute(
        "UPDATE library_entries SET type = ?, title = ?, organization = ?, location = ?, dates = ?, what_i_did = ?, "
        "results = ?, skills = ?, summary = ?, updated_at = ? WHERE id = ?",
        (
            fields["type"] if fields.get("type") in ENTRY_TYPES else "other",
            fields.get("title", ""),
            fields.get("organization", ""),
            fields.get("location", ""),
            fields.get("dates", ""),
            fields.get("what_i_did", ""),
            db.dumps(fields.get("results", [])),
            db.dumps(fields.get("skills", [])),
            fields.get("summary", ""),
            db.now(),
            entry_id,
        ),
    )


def set_confirmed(entry_id: int, confirmed: bool) -> None:
    db.execute("UPDATE library_entries SET confirmed = ?, updated_at = ? WHERE id = ?", (int(confirmed), db.now(), entry_id))


def confirm_doc(doc_id: int) -> None:
    db.execute("UPDATE library_entries SET confirmed = 1, updated_at = ? WHERE source_doc_id = ?", (db.now(), doc_id))


def delete_entry(entry_id: int) -> None:
    db.execute("DELETE FROM library_entries WHERE id = ?", (entry_id,))


def stats() -> dict[str, int]:
    row = db.one("SELECT COUNT(*) AS total, COALESCE(SUM(confirmed), 0) AS confirmed FROM library_entries") or {}
    return {"total": row.get("total", 0), "confirmed": row.get("confirmed", 0)}


# ---------------------------------------------------------- base resume & notes


def docx_text(path: Path) -> str:
    doc = Document(str(path))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def import_base_resume() -> int | None:
    """Read the base Word resume into the library (only re-processed when it changes)."""
    path = Path(db.get_setting("base_resume_path")).expanduser()
    if not path.is_file():
        return None
    text = docx_text(path)
    doc_id, changed = upsert_doc("resume", str(path), f"Base resume ({path.name})", text)
    if changed:
        queue_processing(doc_id)
    return doc_id


def add_manual(title: str, text: str) -> int:
    doc_id, _ = upsert_doc("manual", f"manual:{uuid.uuid4().hex}", title.strip() or "Pasted notes", text)
    queue_processing(doc_id)
    return doc_id


# ------------------------------------------------------------------- profile


def queue_profile() -> int:
    return tasks.enqueue("profile_summary", "Update profile summary", "profile", 0)


def profile() -> dict[str, Any]:
    return {"summary": db.get_setting("profile_summary"), "gaps": db.loads(db.get_setting("profile_gaps"), [])}


# --------------------------------------------------------------------- tasks


@tasks.register("structure_doc", on_failure=_doc_failed)
def _structure_doc(task: dict[str, Any]) -> None:
    doc = get_doc(task["ref_id"])
    if doc is None:
        return
    if not doc["raw_text"].strip():
        raise ValueError("This source has no text to read.")
    data = tasks.ai_call(task, prompts.structure_document(doc["kind"], doc["title"], doc["raw_text"]), schemas.STRUCTURE_DOC)
    replace_entries(doc["id"], data.get("entries", []))
    db.execute(
        "UPDATE source_docs SET status = 'ready', error = '', processed_hash = content_hash, updated_at = ? WHERE id = ?",
        (db.now(), doc["id"]),
    )


@tasks.register("profile_summary")
def _profile_summary(task: dict[str, Any]) -> None:
    entries = confirmed_entries()
    if not entries:
        raise ValueError("Confirm some library entries first.")
    data = tasks.ai_call(task, prompts.profile_summary(entries), schemas.PROFILE)
    db.set_setting("profile_summary", data.get("summary", ""))
    db.set_setting("profile_gaps", db.dumps(data.get("gaps", [])))
