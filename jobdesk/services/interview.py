"""Interview preparation: experience links, questions with AI-drafted answers, notes per round."""

from __future__ import annotations

from typing import Any

from .. import db, tasks
from ..ai import prompts, schemas
from . import applications, jobs, library

KINDS = ["behavioral", "technical", "other"]


def links(app_id: int) -> list[dict[str, Any]]:
    return db.query("SELECT * FROM interview_links WHERE application_id = ? ORDER BY id", (app_id,))


def add_link(app_id: int, url: str, title: str, notes: str) -> None:
    db.execute(
        "INSERT INTO interview_links (application_id, url, title, notes, created_at) VALUES (?, ?, ?, ?, ?)",
        (app_id, url.strip(), title.strip(), notes.strip(), db.now()),
    )


def questions(app_id: int) -> list[dict[str, Any]]:
    rows = db.query("SELECT * FROM interview_questions WHERE application_id = ? ORDER BY id", (app_id,))
    for q in rows:
        q["active_task"] = (tasks.active_for("question", q["id"]) or [None])[-1]
        q["last_task"] = tasks.latest_for("question", q["id"])
    return rows


def add_question(app_id: int, question: str, kind: str) -> int:
    stamp = db.now()
    return db.execute(
        "INSERT INTO interview_questions (application_id, question, kind, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (app_id, question.strip(), kind if kind in KINDS else "other", stamp, stamp),
    )


def update_question(q_id: int, answer: str, notes: str) -> None:
    db.execute(
        "UPDATE interview_questions SET answer = ?, notes = ?, updated_at = ? WHERE id = ?",
        (answer.strip(), notes.strip(), db.now(), q_id),
    )


def queue_draft(q_id: int) -> int:
    return tasks.enqueue("draft_answer", "Draft interview answer", "question", q_id)


def queue_suggestions(app_id: int) -> int:
    return tasks.enqueue("suggest_questions", "Suggest likely questions", "application", app_id)


def rounds(app_id: int) -> list[dict[str, Any]]:
    return db.query("SELECT * FROM interview_rounds WHERE application_id = ? ORDER BY COALESCE(date, created_at)", (app_id,))


def add_round(app_id: int, name: str, date: str, notes: str) -> None:
    db.execute(
        "INSERT INTO interview_rounds (application_id, name, date, notes, created_at) VALUES (?, ?, ?, ?, ?)",
        (app_id, name.strip() or "Interview", date or None, notes.strip(), db.now()),
    )


def delete(table: str, row_id: int) -> int | None:
    """Delete a link, question or round; returns its application id."""
    if table not in {"interview_links", "interview_questions", "interview_rounds"}:
        raise ValueError("Unknown table")
    row = db.one(f"SELECT application_id FROM {table} WHERE id = ?", (row_id,))
    db.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
    return row["application_id"] if row else None


def _guide() -> str:
    row = db.one("SELECT content FROM guide WHERE key = 'interview'")
    return row["content"] if row else ""


@tasks.register("draft_answer")
def _draft_answer(task: dict[str, Any]) -> None:
    q = db.one("SELECT * FROM interview_questions WHERE id = ?", (task["ref_id"],))
    if q is None:
        return
    app = applications.get(q["application_id"])
    job = jobs.get(app["job_id"])
    entries = library.confirmed_entries()
    if not entries:
        raise ValueError("The library has no confirmed entries yet.")
    data = tasks.ai_call(task, prompts.draft_answer(q["question"], q["kind"], job, entries, _guide()), schemas.ANSWER)
    notes = data.get("notes", "").strip()
    used = data.get("used_entry_ids", [])
    if used:
        notes = (notes + "\n" if notes else "") + "Based on library entries: " + ", ".join(f"#{i}" for i in used)
    db.execute(
        "UPDATE interview_questions SET answer = ?, notes = ?, updated_at = ? WHERE id = ?",
        (data.get("answer", "").strip(), notes, db.now(), q["id"]),
    )


@tasks.register("suggest_questions")
def _suggest_questions(task: dict[str, Any]) -> None:
    app = applications.get(task["ref_id"])
    if app is None:
        return
    job = jobs.get(app["job_id"])
    data = tasks.ai_call(task, prompts.suggest_questions(job, library.confirmed_entries()), schemas.QUESTIONS)
    existing = {q["question"].strip().lower() for q in questions(app["id"])}
    for item in data.get("questions", []):
        text = item.get("question", "").strip()
        if text and text.lower() not in existing:
            q_id = add_question(app["id"], text, item.get("kind", "other"))
            if item.get("why"):
                db.execute("UPDATE interview_questions SET notes = ? WHERE id = ?", (f"Why it's likely: {item['why']}", q_id))
