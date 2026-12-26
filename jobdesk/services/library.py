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
MARKER = "tailorbird.md"  # an optional notes file in a project folder
MAX_MARKER_CHARS = 4000


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def lines(text: str) -> list[str]:
    """One item per line, without the bullet signs people paste."""
    return [ln.strip().removeprefix("- ").removeprefix("• ").removeprefix("* ").strip()
            for ln in text.splitlines() if ln.strip()]


# ---------------------------------------------------------------- source docs


def list_docs() -> list[dict[str, Any]]:
    return [_doc_details(d) for d in db.query("SELECT * FROM source_docs ORDER BY kind, title")]


def doc_details(doc_id: int) -> dict[str, Any] | None:
    """One source with its counts, tasks and pending import proposals (for its own page)."""
    doc = get_doc(doc_id)
    return _doc_details(doc) if doc else None


def _doc_details(d: dict[str, Any]) -> dict[str, Any]:
    c = db.one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(confirmed), 0) AS confirmed FROM library_entries WHERE source_doc_id = ?",
        (d["id"],),
    ) or {}
    d["entry_count"] = c.get("n", 0) or 0
    d["confirmed_count"] = c.get("confirmed", 0) or 0
    d["setup_data"] = setup_of(d)
    d["kind_label"] = "Course folder" if d["setup_data"] else KIND_LABELS.get(d["kind"], d["kind"])
    d["files_read_list"] = db.loads(d["files_read"], [])
    d["files_skipped_list"] = db.loads(d["files_skipped"], [])
    d["active_task"] = (tasks.active_for("source_doc", d["id"]) or [None])[-1]
    d["last_task"] = tasks.latest_for("source_doc", d["id"])
    d["proposals"] = proposals(d["id"])
    d["removal_question"] = removal_question(d)
    return d


def get_doc(doc_id: int) -> dict[str, Any] | None:
    return db.one("SELECT * FROM source_docs WHERE id = ?", (doc_id,))


def setup_of(doc: dict[str, Any]) -> dict[str, Any]:
    """A course folder's setup (name, school, term, projects), or {} for any other source."""
    return db.loads(doc.get("setup") or "", {})


def marker_notes(doc: dict[str, Any], folder: str) -> str:
    """The tailorbird.md notes in a folder source, as written, for the review card. Someone else may have written them."""
    if doc.get("kind") != "project":
        return ""
    path = Path(doc["ref"]) / folder / MARKER
    try:
        if path.is_file() and not path.is_symlink():
            return path.read_text(encoding="utf-8", errors="replace")[:MAX_MARKER_CHARS].strip()
    except OSError:
        pass
    return ""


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
    if setup_of(doc):
        kind, verb = "read_course", "Read course"
    elif doc["kind"] == "project":
        kind, verb = "read_project", "Read project"
    else:
        kind, verb = "structure_doc", "Organize"
    db.execute("UPDATE source_docs SET status = 'processing', error = '' WHERE id = ?", (doc_id,))
    return tasks.enqueue(kind, f"{verb}: {doc['title']}", "source_doc", doc_id)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def removal_question(doc: dict[str, Any]) -> str:
    """What the page asks before it removes a source: what stays, and what goes with it."""
    parts = ["Remove this source?"]
    if doc["entry_count"]:
        parts.append(_plural(doc["entry_count"], "entry stays", "entries stay") + " in your library.")
    lost = []
    if doc["setup_data"]:
        entries = list_entries(doc["id"])
        linked = [e for e in entries if e["type"] != "course" and e["folder"]]
        if linked and any(e["type"] == "course" for e in entries):
            lost.append("the links between the course and its " + _plural(len(linked), "project", "projects"))
    if doc["proposals"]:
        lost.append(_plural(len(doc["proposals"]), "change that waits for you", "changes that wait for you"))
    if lost:
        text = " and ".join(lost)
        parts.append(f"{text[0].upper()}{text[1:]} will be removed.")
    return " ".join([*parts, "Your files are not touched. This can't be undone."])


def delete_doc(doc_id: int) -> None:
    """Remove a source. The database empties the source of its entries, and keeps them."""
    db.execute("DELETE FROM source_docs WHERE id = ?", (doc_id,))


def _doc_failed(task: dict[str, Any], message: str) -> None:
    db.execute("UPDATE source_docs SET status = 'error', error = ? WHERE id = ?", (message, task["ref_id"]))


# -------------------------------------------------------------------- entries


def decorate(entry: dict[str, Any]) -> dict[str, Any]:
    entry["links_data"] = db.loads(entry.get("links"), {})
    entry["achievements_list"] = db.loads(entry.get("achievements"), [])
    entry["results_list"] = db.loads(entry["results"], [])
    entry["skills_list"] = db.loads(entry["skills"], [])
    entry["stories_list"] = db.loads(entry["stories"], [])
    entry["gaps_list"] = db.loads(entry["gaps"], [])
    entry["properties_list"] = db.loads(entry.get("properties"), [])
    return entry


def list_entries(doc_id: int | None = None, confirmed_only: bool = False) -> list[dict[str, Any]]:
    """Entries stand on their own: an entry may have no source, so this never looks at sources."""
    sql = "SELECT * FROM library_entries WHERE 1 = 1"
    params: list[Any] = []
    if doc_id is not None:
        sql += " AND source_doc_id = ?"
        params.append(doc_id)
    if confirmed_only:
        sql += " AND confirmed = 1"
    sql += " ORDER BY CASE type WHEN 'work' THEN 0 WHEN 'project' THEN 1 WHEN 'education' THEN 2 WHEN 'course' THEN 3 ELSE 4 END, id"
    return [decorate(e) for e in db.query(sql, params)]


def confirmed_entries() -> list[dict[str, Any]]:
    return list_entries(confirmed_only=True)


def get_entry(entry_id: int) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM library_entries WHERE id = ?", (entry_id,))
    return decorate(row) if row else None


ENTRY_FIELDS = ("type", "title", "organization", "location", "dates", "what_i_did",
                "results", "skills", "stories", "summary", "gaps", "achievements")
LIST_FIELDS = {"results", "skills", "stories", "gaps", "achievements"}
ACHIEVEMENT_FIELDS = tuple(schemas.ACHIEVEMENT["properties"])


def _values(item: dict) -> dict:
    values = {}
    for key in ENTRY_FIELDS:
        value = item.get(key, [] if key in LIST_FIELDS else "")
        if key in LIST_FIELDS and isinstance(value, str):
            value = db.loads(value, [])
        values[key] = value
    return values


def achievement_text(a: dict) -> str:
    """An achievement as one text. One the user wrote or edited is a plain text. One the AI read from a source keeps
    its separate fields until the user edits it, and shows all of them."""
    if "text" in a:
        return a["text"]
    named = (("Problem", "problem"), ("Approach", "approach"), ("Result", "result"), ("Skills", "skills"),
             ("Ownership", "ownership"), ("Source", "source"))
    parts = [a.get("action", ""), *(f"{name}: {a[key]}" for name, key in named if a.get(key, "").strip())]
    return "\n".join(p.strip() for p in parts if p.strip()).replace("\r\n", "\n")


def _achievement(item: dict) -> dict:
    return {**{key: str(item.get(key, "")) for key in ACHIEVEMENT_FIELDS},
            "id": uuid.uuid4().hex[:12], "confirmed": False}


def _store_entry(conn, doc_id, item, entry_id=None):
    """Save an entry. A new one keeps the folder it was read from; an update never changes it."""
    values = _values(item)
    args = [db.dumps(value) if key in LIST_FIELDS else value for key, value in values.items()]
    if entry_id:
        changes = ", ".join(f"{k}=?" for k in ENTRY_FIELDS)
        conn.execute(f"UPDATE library_entries SET {changes}, confirmed=0, updated_at=? WHERE id=? AND source_doc_id=?",
                     (*args, db.now(), entry_id, doc_id))
    else:
        fields = ", ".join(ENTRY_FIELDS)
        marks = ", ".join("?" for _ in ENTRY_FIELDS)
        conn.execute(f"INSERT INTO library_entries(source_doc_id, folder, {fields}, created_at, updated_at) "
                     f"VALUES (?, ?, {marks}, ?, ?)", (doc_id, str(item.get("folder", "")), *args, db.now(), db.now()))


def replace_entries(doc_id: int, entries: list[dict[str, Any]], by_folder: bool = False) -> None:
    """Import once. Later reads propose changes without rewriting human decisions.

    by_folder (folder sources): an entry matches only an old one of the same type read from the same
    subfolder. Documents match on title, type and organization. A doubtful match becomes a new entry,
    and the old one a "missing" proposal the user keeps or removes; it is never merged into the wrong entry.
    """
    with db.tx() as conn:
        conn.execute("DELETE FROM import_proposals WHERE doc_id=?", (doc_id,))
        old = [dict(r) for r in conn.execute("SELECT * FROM library_entries WHERE source_doc_id=?", (doc_id,))]
        available = old.copy()
        for item in entries:
            incoming = _values(item)
            incoming["achievements"] = [_achievement(a) for a in incoming["achievements"]]
            folder = str(item.get("folder", ""))
            if not old:
                _store_entry(conn, doc_id, {**incoming, "folder": folder})
                continue
            if by_folder:
                matches = [e for e in available if e["type"] == incoming["type"] and e["folder"] == folder]
            else:
                matches = [e for e in available if all(e[k].casefold() == incoming[k].casefold()
                                                       for k in ("title", "type", "organization"))]
                if len(old) == len(entries) == 1 and old[0]["type"] == incoming["type"]:
                    matches = old
            target = matches[0] if len(matches) == 1 else None
            if target:
                available.remove(target)
                previous = _values(target)
                # Reuse IDs on exact re-reads. Keep manually added achievements on merges.
                for idx, a in enumerate(incoming["achievements"]):
                    same = next((x for x in previous["achievements"]
                                 if all(x.get(k) == a[k] for k in ACHIEVEMENT_FIELDS)), None)
                    if same:
                        incoming["achievements"][idx] = same
                        continue
                    # A revised result for the same sourced contribution retains its identity.
                    related = [x for x in previous["achievements"] if a["action"] and a["source"]
                               and x.get("source") == a["source"] and x.get("action") == a["action"]]
                    if len(related) == 1:
                        a["id"] = related[0]["id"]
                if previous == incoming:
                    continue
            conn.execute("INSERT INTO import_proposals(doc_id, entry_id, proposed) VALUES (?,?,?)",
                         (doc_id, target["id"] if target else None, db.dumps({**incoming, "folder": folder})))
        for missing in available:
            conn.execute("INSERT INTO import_proposals(doc_id, entry_id, proposed) VALUES (?,?,?)",
                         (doc_id, missing["id"], "{}"))


def proposals(doc_id):
    doc = get_doc(doc_id) or {}
    rows = db.query("SELECT * FROM import_proposals WHERE doc_id=?", (doc_id,))
    for row in rows:
        current = get_entry(row["entry_id"]) if row["entry_id"] else None
        old = _values(current or {})
        new = db.loads(row["proposed"], {})
        row["title"] = old["title"] or new.get("title")
        row["changes"] = [(key, old[key], new[key]) for key in ENTRY_FIELDS if key in new and old[key] != new[key]]
        row["missing"] = not new
        row["new"] = bool(new) and not row["entry_id"]
        row["entry"] = new
        row["folder"] = new.get("folder", "")
        row["marker"] = marker_notes(doc, row["folder"]) if row["new"] else ""
        if current:
            achieved = current["achievements_list"]
            row["old"] = {"type": current["type"], "achievements": len(achieved),
                          "confirmed": sum(1 for a in achieved if a.get("confirmed")), "entry_confirmed": current["confirmed"]}
    return rows


def proposal_doc(proposal_id: int) -> int | None:
    row = db.one("SELECT doc_id FROM import_proposals WHERE id=?", (proposal_id,))
    return row["doc_id"] if row else None


def resolve(proposal_id, data):
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM import_proposals WHERE id=?", (proposal_id,)).fetchone()
        if not row:
            return
        incoming = db.loads(row["proposed"], {})
        action = data.get("action")
        if not incoming and action == "remove" and row["entry_id"]:
            # The page asked first. Only an entry missing from the latest read can be removed here.
            conn.execute("DELETE FROM library_entries WHERE id=? AND source_doc_id=?", (row["entry_id"], row["doc_id"]))
        if incoming and action in ("accept", "merge"):
            if action == "merge" and not any(key in data for key in ENTRY_FIELDS):
                return
            if row["entry_id"]:
                current = _values(dict(conn.execute("SELECT * FROM library_entries WHERE id=?",
                                                    (row["entry_id"],)).fetchone()))
                for key in ENTRY_FIELDS:
                    if action == "merge" and key not in data:
                        continue
                    if key == "achievements":
                        by_id = {a["id"]: a for a in current[key]}
                        for a in incoming[key]:
                            saved = by_id.get(a["id"])
                            if saved and all(saved.get(k) == a[k] for k in ACHIEVEMENT_FIELDS):
                                continue
                            if saved and "text" in saved:  # the user rewrote it: keep theirs, add this one next to it
                                a = {**a, "id": uuid.uuid4().hex[:12]}
                            by_id[a["id"]] = {**a, "confirmed": False}
                        current[key] = list(by_id.values())
                    else:
                        current[key] = incoming[key]
                incoming = current
            _store_entry(conn, row["doc_id"], incoming, row["entry_id"])
        conn.execute("DELETE FROM import_proposals WHERE id=?", (proposal_id,))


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
        "UPDATE source_docs SET status = 'ready', error = '', processed_hash = ?, updated_at = ? WHERE id = ?",
        (doc["content_hash"], db.now(), doc["id"]),
    )


@tasks.register("profile_summary")
def _profile_summary(task: dict[str, Any]) -> None:
    entries = confirmed_entries()
    if not entries:
        raise ValueError("Confirm some library entries first.")
    data = tasks.ai_call(task, prompts.profile_summary(entries), schemas.PROFILE)
    db.set_setting("profile_summary", data.get("summary", ""))
    db.set_setting("profile_gaps", db.dumps(data.get("gaps", [])))
