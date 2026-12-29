"""The personal library: entries, behavioral stories, notes for letters, and the profile summary."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, BinaryIO

from docx import Document

from .. import db, tasks
from ..ai import prompts, schemas
from . import entry_types, resume_doc

OWN = "own-"  # the id of a field that the user added to one entry starts with this
ORDER = ("experience", "projects", "education", "coursework", "backs")  # entries are listed by resume section


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def lines(text: str) -> list[str]:
    """One item per line, without the bullet signs people paste."""
    return [ln.strip().removeprefix("- ").removeprefix("• ").removeprefix("* ").strip()
            for ln in text.splitlines() if ln.strip()]


def docx_text(file: Path | BinaryIO) -> str:
    return "\n".join(p.text for p in resume_doc.paragraphs(Document(str(file) if isinstance(file, Path) else file)))


# -------------------------------------------------------------------- entries


def is_own(field: dict[str, Any]) -> bool:
    return field["id"].startswith(OWN)


def _decorate(entry: dict[str, Any], types: dict[str, dict[str, Any]], stories: list[dict[str, Any]]) -> dict[str, Any]:
    fields = db.loads(entry["fields"], [])
    by_id = {f["id"]: f for f in fields}
    text = {key: by_id.get(key, {}).get("value", "") for key in ("organization", "location", "dates", "summary")}
    gpa = by_id.get("gpa")
    entry_type = types[entry["type"]]
    return {
        **entry, **text, "gpa": f"{gpa['name']} {gpa['value']}" if gpa else "", "fields_list": fields,
        "type_name": entry_type["name"], "section": entry_type["section"], "built_in": entry_type["built_in"],
        "skills_list": by_id.get("skills", {}).get("value", []),
        "achievements_list": by_id.get("achievements", {}).get("value", []),
        "lessons_list": by_id.get("lessons", {}).get("value", []),
        "link": by_id.get("link", {}), "own_list": [f for f in fields if is_own(f)],
        "sources_list": db.loads(entry["sources"], []), "gaps_list": db.loads(entry["gaps"], []),
        "stories_list": [s for s in stories if s["entry_id"] == entry["id"]],
    }


def list_entries(confirmed_only: bool = False) -> list[dict[str, Any]]:
    rows = db.query("SELECT * FROM library_entries" + (" WHERE confirmed = 1" if confirmed_only else "") + " ORDER BY id")
    types, stories = entry_types.all_types(), list_stories()
    entries = [_decorate(row, types, stories) for row in rows]
    return sorted(entries, key=lambda e: ORDER.index(e["section"]))


def confirmed_entries() -> list[dict[str, Any]]:
    return list_entries(confirmed_only=True)


def achievement_names() -> dict[str, str]:
    """What the user sees instead of an achievement's id, such as "Entry 4, achievement 1"."""
    return {a["id"]: f"Entry {e['id']}, achievement {n}" for e in list_entries() for n, a in enumerate(e["achievements_list"], 1)}


def with_names(value: Any, names: dict[str, str]) -> Any:
    """AI texts name an achievement by its id. Put in its name, also inside lists and dicts."""
    if isinstance(value, dict):
        return {key: with_names(x, names) for key, x in value.items()}
    if isinstance(value, list):
        return [with_names(x, names) for x in value]
    if not isinstance(value, str):
        return value
    return re.sub(r"(?:\bentry \d+[,:]? )?(?:\bachievement )?\b([0-9a-f]{12})\b", lambda m: names.get(m[1], m[0]), value, flags=re.I)


def get_entry(entry_id: int) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM library_entries WHERE id = ?", (entry_id,))
    return _decorate(row, entry_types.all_types(), list_stories()) if row else None


def set_confirmed(entry_id: int, confirmed: bool) -> None:
    """Confirm covers the whole entry, also the stories that an import wrote for it."""
    with db.tx() as conn:
        conn.execute("UPDATE library_entries SET confirmed = ?, updated_at = ? WHERE id = ?", (int(confirmed), db.now(), entry_id))
        if confirmed:
            conn.execute("UPDATE stories SET draft = 0 WHERE entry_id = ?", (entry_id,))


def delete_entry(entry_id: int) -> None:
    """Remove an entry. Its stories stay, about no entry. Only the drafts go with it: without an entry, a letter or an
    interview answer would use a story that nobody confirmed."""
    with db.tx() as conn:
        conn.execute("DELETE FROM stories WHERE entry_id = ? AND draft = 1", (entry_id,))
        conn.execute("DELETE FROM library_entries WHERE id = ?", (entry_id,))


def stats() -> dict[str, int]:
    row = db.one("SELECT COUNT(*) AS total, COALESCE(SUM(confirmed), 0) AS confirmed FROM library_entries") or {}
    return {"total": row.get("total", 0), "confirmed": row.get("confirmed", 0)}


# -------------------------------------------------------------------- stories


def list_stories() -> list[dict[str, Any]]:
    return db.query("SELECT * FROM stories ORDER BY id")


def get_story(story_id: int) -> dict[str, Any] | None:
    return db.one("SELECT * FROM stories WHERE id = ?", (story_id,))


def save_story(title: str, text: str, entry_id: int | None, story_id: int | None = None) -> int:
    if story_id:
        db.execute("UPDATE stories SET title = ?, text = ?, entry_id = ?, draft = 0 WHERE id = ?", (title, text, entry_id, story_id))
        return story_id
    return db.execute("INSERT INTO stories (title, text, entry_id) VALUES (?, ?, ?)", (title, text, entry_id))


def delete_story(story_id: int) -> None:
    db.execute("DELETE FROM stories WHERE id = ?", (story_id,))


# ------------------------------------------------------- personal notes for letters


def personal_notes():
    return db.query("SELECT * FROM personal_notes ORDER BY id")


def selected_notes(ids):
    return [{"sharing": n["sharing"], "topic": n["topic"], "body": n["body"]}
            for n in personal_notes() if str(n["id"]) in ids and n["sharing"] != "private"]


def save_personal(data):
    ident = data.get("id")
    if data.get("action") == "remove":
        db.execute("DELETE FROM personal_notes WHERE id=?", (ident,))
        return
    values = (data.get("topic", "").strip(), data.get("body", "").strip(), data.get("sharing", "private"))
    if not values[0] or not values[1] or values[2] not in ("private", "context", "include"):
        raise ValueError("Enter a topic, a note and a sharing choice.")
    if ident:
        db.execute("UPDATE personal_notes SET topic=?,body=?,sharing=? WHERE id=?", (*values, ident))
    else:
        db.execute("INSERT INTO personal_notes(topic,body,sharing) VALUES (?,?,?)", values)


# ------------------------------------------------------------------- profile


def queue_profile() -> int:
    return tasks.enqueue("profile_summary", "Update profile summary", "profile", 0)


def profile() -> dict[str, Any]:
    return {"summary": db.get_setting("profile_summary"), "gaps": db.loads(db.get_setting("profile_gaps"), [])}


# --------------------------------------------------------------------- tasks


@tasks.register("profile_summary")
def _profile_summary(task: dict[str, Any]) -> None:
    entries = confirmed_entries()
    if not entries:
        raise ValueError("Confirm some library entries first.")
    data = tasks.ai_call(task, prompts.profile_summary(entries), schemas.PROFILE)
    db.set_setting("profile_summary", data.get("summary", ""))
    db.set_setting("profile_gaps", db.dumps(data.get("gaps", [])))
