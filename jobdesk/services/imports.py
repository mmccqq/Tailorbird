"""Import entries: read folders, files, Lark pages and pasted text into new entries. No other AI step gets them until the
user has confirmed them."""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from .. import db, tasks
from ..ai import prompts, schemas
from . import entry_form, entry_types, library, projects, sources


def refs(text: str) -> list[str]:
    """The folders, links and files as typed, one per line. A repeated one counts once."""
    return list(dict.fromkeys(line.rstrip("/") or line for line in library.lines(text)))


def problem(lines: str, text: str) -> str:
    """What to fix before the read starts."""
    if not refs(lines) and not text.strip():
        return "Write a link or file, or paste text below."
    return next(filter(None, map(sources.problem, refs(lines))), "")


def start(lines: str, text: str) -> None:
    rows = [{"ref": ref} for ref in refs(lines)]
    if text.strip():
        rows.append({"ref": "", "text": text.strip()})
    _start(rows)


def start_course(root: Path, setup: dict[str, Any]) -> None:
    """Each ticked subfolder becomes a project of its own, and the rest of the folder the course."""
    projects = [{"ref": str(root / rel), "course": {"of": setup["name"]}} for rel in setup["projects"]]
    _start([*projects, {"ref": str(root), "course": setup}])


def _start(rows: list[dict[str, Any]]) -> None:
    """Read each row in a task of its own, so the others go on when one fails."""
    now = current()
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        run = conn.execute("SELECT COALESCE(MAX(run), 0) FROM imports").fetchone()[0] + (0 if now and now["open"] else 1)
        for r in rows:
            ident = conn.execute("INSERT INTO imports (run, ref, text, course) VALUES (?, ?, ?, ?)",
                                 (run, r["ref"], r.get("text", ""), db.dumps(r.get("course", {})))).lastrowid
            tasks.add(conn, "import_entries", f"Import {sources.name(r['ref']) or 'pasted text'}", "import", ident)
    tasks.wake()


def current() -> dict[str, Any] | None:
    """What New entries shows: the last import, and the ones before it if they weren't finished when it started."""
    rows = db.query("SELECT * FROM imports WHERE run = (SELECT MAX(run) FROM imports) ORDER BY id")
    if not rows:
        return None
    by_id = {e["id"]: e for e in library.list_entries()}
    skills = {name.casefold() for e in by_id.values() for name in e["skills_list"]}
    for r in rows:
        r["task"] = tasks.latest_for("import", r["id"])
        r["is_course"] = bool(db.loads(r["course"], {}).get("name"))
        r["added_ids"] = db.loads(r["added"], [])
        left_out = db.loads(r["left_out"], {})
        r["already_list"] = [{**by_id[i], "left_out": [s for s in left_out.get(str(i), []) if s.casefold() not in skills]}
                             for i in db.loads(r["already"], []) if i in by_id]
    entries = [by_id[i] for r in rows for i in r["added_ids"] if i in by_id]
    reading = sum(r["task"]["status"] in tasks.ACTIVE for r in rows)
    waiting = [e["id"] for e in entries if not e["confirmed"]]
    return {"rows": rows, "entries": entries, "reading": reading, "waiting": waiting, "open": bool(reading or waiting)}


# ------------------------------------------------------------------ the read


@tasks.register("import_entries")
def _import(task: dict[str, Any]) -> None:
    row = db.one("SELECT * FROM imports WHERE id = ?", (task["ref_id"],))
    if row and not row["added"]:
        _save(row["id"], *_read(task, row["ref"], row["text"], db.loads(row["course"], {})))


def _read(task: dict[str, Any], ref: str, text: str, course: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """One read. Returns the line of Source its entries get (None for pasted text), and the entries as the AI wrote them."""
    if not ref:
        return None, _from_text(task, "text the user pasted", sources.pasted(text))
    if course.get("name"):
        found = sources.load(ref, course=True, leave_out=course["projects"])
        entry = {}
        if found["text"]:  # with no documents, the entry is made from the setup alone
            tasks.set_progress(task["id"], f"reading {len(found['files'])} documents of the course")
            about = ", ".join(filter(None, (course["name"], course["school"], course["dates"])))
            entry = tasks.ai_call(task, prompts.read_course(about, course["projects"], found["text"]), schemas.COURSE,
                                  call_kind="read_course")["entry"]
        return sources.saved(ref, found), [{**entry, "type": "course", "title": course["name"],
                                            "organization": course["school"], "dates": course["dates"]}]
    found = sources.load(ref)
    if not found["folder"]:
        where = "a page from the user's Lark Wiki" if sources.kind(ref) == "lark" else "a file about the user"
        return sources.saved(ref, found), _from_text(task, where, found)
    data = projects.read_folder(task, found, prompts.read_project(found["title"]), schemas.PROJECT, "read_project")
    entry = {**data["entry"], "type": "project"}
    entry["title"] = entry.get("title") or found["title"]
    if course.get("of"):
        entry["organization"] = course["of"]
    return sources.saved(ref, found, data.get("files_consulted", [])), [entry]


def _from_text(task: dict[str, Any], where: str, found: dict[str, Any]) -> list[dict[str, Any]]:
    tasks.set_progress(task["id"], f"reading {found['title']}")
    data = tasks.ai_call(task, prompts.structure_document(where, found["title"], found["text"]), schemas.STRUCTURE_DOC,
                         call_kind="structure_document")
    return data["entries"]


def _fields(item: dict[str, Any], entry_type: dict[str, Any]) -> list[dict[str, Any]]:
    """What the AI wrote, in the fields of its type. Achievements aren't drafts: Confirm covers the whole entry."""
    fields = []
    for f in entry_type["fields"]:
        value = item.get(f["id"])
        if f["id"] == "title" or not value:
            continue
        if f["field_type"] == "skills":
            value = entry_form.split_skills(",".join(value))
        elif f["field_type"] == "achievements":
            value = [{"id": uuid.uuid4().hex[:12], "text": text.strip(), "confirmed": True} for text in value if text.strip()]
        elif isinstance(value, list):
            value = "\n".join(" ".join(x.split()) for x in value if x.strip())
        else:
            value = value.strip()
        if value:
            fields.append({**f, "value": value})
    return fields


def _same(*texts: str) -> tuple[str, ...]:
    return tuple(" ".join(t.split()).casefold() for t in texts)


def _dates(text: str) -> str:
    return re.sub(r"\s*[-–—]\s*", "-", *_same(text))


def _save(import_id: int, source: dict[str, Any] | None, items: list[dict[str, Any]]) -> None:
    """Add the new entries, not confirmed. One the library has already (same type, title and organization, and no other
    dates) is left out, but its skills are kept to show the new ones. One that the AI returned twice is left out too."""
    types = entry_types.all_types()
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        there: dict[tuple[str, ...], list[tuple[int, str]]] = {}
        already, added, seen, left_out = set(), [], set(), {}
        for row in conn.execute("SELECT id, type, title, fields, sources FROM library_entries").fetchall():
            values = {f["id"]: f["value"] for f in db.loads(row["fields"], [])}
            there.setdefault(_same(row["type"], row["title"], values.get("organization", "")), []).append(
                (row["id"], _dates(values.get("dates", ""))))
            if source and any(s["ref"].rstrip("/") == source["ref"] for s in db.loads(row["sources"], [])):
                already.add(row["id"])  # listed too, so the user notices one with another title
        for item in items:
            title = item.get("title", "").strip() or item.get("organization", "").strip() or "No title"
            key, dates = _same(item["type"], title, item.get("organization", "")), _dates(item.get("dates", ""))
            known = next((ident for ident, at in there.get(key, []) if at == dates or not at or not dates), None)
            if known:
                already.add(known)
                left_out[known] = entry_form.split_skills(",".join([*left_out.get(known, []), *item.get("skills", [])]))
                continue
            if (*key, dates) in seen:
                continue
            seen.add((*key, dates))
            stamp = db.now()
            ident = conn.execute(
                "INSERT INTO library_entries (type, title, fields, sources, gaps, confirmed, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                (item["type"], title, db.dumps(_fields(item, types[item["type"]])), db.dumps([source] if source else []),
                 db.dumps([g.strip() for g in item.get("gaps", []) if g.strip()]), stamp, stamp)).lastrowid
            conn.executemany("INSERT INTO stories (title, text, entry_id, draft) VALUES (?, ?, ?, 1)",
                             [(s["title"].strip() or "Story", s["text"].strip(), ident) for s in item.get("stories", [])
                              if s["text"].strip()])
            added.append(ident)
        # The pasted text isn't kept: the entries have what matters.
        conn.execute("UPDATE imports SET added = ?, already = ?, left_out = ?, text = '' WHERE id = ?",
                     (db.dumps(added), db.dumps(sorted(already)), db.dumps(left_out), import_id))
