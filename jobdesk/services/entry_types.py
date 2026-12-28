"""The types of library entries: which fields each one asks for, and where it goes on the resume."""

from __future__ import annotations

import re
import sqlite3
import uuid
from typing import Any

from starlette.datastructures import FormData

from .. import config, db

# Where a type goes on the resume. The rules for the AI and the resume follow this, never the type's name.
SECTIONS = {"experience": "Experience", "projects": "Projects", "coursework": "Relevant coursework",
            "backs": "No section, but the AI reads it", "education": "Education"}
OWN_SECTIONS = {key: name for key, name in SECTIONS.items() if key != "education"}  # that section is fixed text
FIELD_TYPES = {"text": "Plain text", "skills": "Skills", "achievements": "Achievements", "lessons": "Lessons", "link": "Link"}
SEEN_BY = {"all": "All AI steps", "letter": "Letter and interview only", "me": "Only me"}
SEEN_HELP = {"letter": "Only the cover letter and interview steps get this.", "me": "No AI step gets this."}
_WIDTH = ("me", "letter", "all")
MAX_NAME = 60

_BUILT_IN = {t["key"]: t for t in config.built_in_types()}
# The fields the app knows, by their first name. A field the user adds with such a name is that field again.
_KNOWN = {f["name"].casefold(): f["id"] for t in _BUILT_IN.values() for f in t["fields"]
          if f["field_type"] == "text" and f["id"] != "title"}


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "fields": db.loads(row["fields"], []), "show": bool(row["show"]), "built_in": bool(row["built_in"])}


def all_types() -> dict[str, dict[str, Any]]:
    return {r["key"]: _decode(r) for r in db.query("SELECT * FROM entry_types ORDER BY rowid")}


def get(key: str) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM entry_types WHERE key = ?", (key,))
    return _decode(row) if row else None


def is_built_in(key: str | None, field_id: str) -> bool:
    """A built-in field can be renamed and shown to other AI steps, but it can't be removed or change its field type."""
    return field_id == "title" or any(f["id"] == field_id for f in _BUILT_IN.get(key, {"fields": []})["fields"])


def wider(a: str, b: str) -> bool:
    """Whether a lets more AI steps see a field than b."""
    return _WIDTH.index(a) > _WIDTH.index(b)


def definition(field_id: str) -> dict[str, Any] | None:
    """A field of any type by its id, for text typed before the entry's type changed. If types differ on who may see
    it, the most private one counts."""
    found = [f for t in all_types().values() for f in t["fields"] if f["id"] == field_id]
    return min(found, key=lambda f: _WIDTH.index(f["seen_by"]), default=None)


def new_rows(field_type: str, texts: list[str]) -> list[dict[str, Any]]:
    """Texts as the value of an Achievements or Lessons field. Only an achievement can be a draft, so only that one says
    that it is confirmed."""
    more = {"confirmed": True} if field_type == "achievements" else {}
    return [{"id": uuid.uuid4().hex[:12], "text": text, **more} for text in texts if text]


def fit(fields: list[dict[str, Any]], entry_type: dict[str, Any], follow: set[str] = frozenset()) -> list[dict[str, Any]]:
    """An entry's fields in the order and with the names of its type. Nothing is ever dropped: text in a field that the
    type doesn't have stays after them, with its own name and who may see it.

    A text with the same name as a field of the type becomes that field, so a field that was removed and added again has
    its text back, for Lessons as one lesson. Not the title: it is saved outside this list. More AI steps see a text only
    for the field ids in "follow", after the user said yes.
    """
    left = list(fields)
    ids = {f["id"] for f in entry_type["fields"]}
    result = []
    for f in entry_type["fields"]:
        if f["id"] == "title":
            continue
        same = next((x for x in left if x["id"] == f["id"]), None) or next(
            (x for x in left if f["field_type"] in ("text", "lessons") and x["field_type"] == "text" and x["id"] not in ids
             and x["name"].casefold() == f["name"].casefold()), None)
        if same:
            left.remove(same)
            seen_by = f["seen_by"] if f["id"] in follow or wider(same["seen_by"], f["seen_by"]) else same["seen_by"]
            if f["field_type"] == "lessons" and same["field_type"] == "text":
                same = {**same, "field_type": "lessons", "value": new_rows("lessons", [same["value"]])}
            result.append({**same, "id": f["id"], "name": f["name"], "seen_by": seen_by})
    return result + left


# ------------------------------------------------------------------ the form in Settings


def blank() -> dict[str, Any]:
    """New type: only the title, which every entry needs. The user adds the other fields."""
    return {"name": "", "section": "", "show": True, "removed": [],
            "fields": [f for f in _BUILT_IN["work"]["fields"] if f["id"] == "title"]}


def from_type(entry_type: dict[str, Any]) -> dict[str, Any]:
    return {**{key: entry_type[key] for key in ("name", "section", "show", "fields")}, "removed": []}


def _named(text: str) -> str:
    return " ".join(text.split())


def from_form(data: FormData, entry_type: dict[str, Any] | None = None) -> dict[str, Any]:
    """What was typed. A saved field that is only absent is kept: the user removes one by name, in "removed"."""
    key = entry_type["key"] if entry_type else None
    saved = {f["id"]: f for f in entry_type["fields"]} if entry_type else {}
    fields = []
    for ident, kind, name, seen in zip(*(data.getlist(f"field_{part}") for part in ("id", "type", "name", "seen_by")), strict=True):
        if is_built_in(key, ident):
            kind = saved[ident]["field_type"] if ident in saved else "text"
        usual = "" if kind == "text" else FIELD_TYPES.get(kind, "")
        fields.append({"id": ident, "field_type": kind, "name": _named(name) or usual,
                       "seen_by": "all" if ident == "title" else "me" if kind == "link" else seen})
    there = {f["id"] for f in fields}
    removed = [ident for ident in data.getlist("removed") if not is_built_in(key, ident)]
    fields += [f for ident, f in saved.items() if ident not in there and ident not in removed]
    return {"name": _named(str(data.get("name", ""))), "section": str(data.get("section", "")),
            "show": data.get("show") == "on", "fields": fields, "removed": removed}


def entries_of(key: str) -> list[dict[str, Any]]:
    return [{**r, "fields": db.loads(r["fields"], [])}
            for r in db.query("SELECT id, title, fields FROM library_entries WHERE type = ? ORDER BY id", (key,))]


def filled(entries: list[dict[str, Any]]) -> dict[str, int]:
    """In how many of these entries each field has text, by field id."""
    count: dict[str, int] = {}
    for e in entries:
        for f in e["fields"]:
            count[f["id"]] = count.get(f["id"], 0) + 1
    return count


def problems(values: dict[str, Any], entry_type: dict[str, Any] | None = None) -> dict[str, str]:
    """What to fix before saving, by field name."""
    found = {}
    key = entry_type["key"] if entry_type else None
    entries = entries_of(key) if key else []
    if not values["name"]:
        found["name"] = "Give this type a name."
    elif len(values["name"]) > MAX_NAME:
        found["name"] = f"Use at most {MAX_NAME} characters."
    elif any(t["name"].casefold() == values["name"].casefold() for k, t in all_types().items() if k != key):
        found["name"] = "There is already a type with this name."
    if not (entry_type and (entry_type["built_in"] or entries)) and values["section"] not in OWN_SECTIONS:
        found["section"] = "Choose where it goes on the resume."
    before = {f["id"]: f for f in entry_type["fields"]} if entry_type else {}
    has_text = filled(entries)
    names, kinds = set(), set()
    for i, f in enumerate(values["fields"]):
        name, kind = f["name"].casefold(), f["field_type"]
        if not name:
            found[f"field-{i}-name"] = "Give this field a name, or remove it."
        elif len(name) > MAX_NAME:
            found[f"field-{i}-name"] = f"Use at most {MAX_NAME} characters."
        elif name in names:
            found[f"field-{i}-name"] = "This type already has a field with this name."
        if kind not in FIELD_TYPES:
            found[f"field-{i}-type"] = "Choose a field type."
        elif kind != "text" and kind in kinds:
            found[f"field-{i}-type"] = f"This type already has a field of the type {FIELD_TYPES[kind]}."
        elif f["id"] in before and kind != before[f["id"]]["field_type"] and has_text.get(f["id"]):
            found[f"field-{i}-type"] = "This can't change while an entry has text in it. Remove this field and add another one."
        if f["seen_by"] not in SEEN_BY:
            found[f"field-{i}-seen_by"] = "Choose who may see it."
        names.add(name)
        kinds.add(kind)
    return found


def _with_ids(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give new fields their id. The app knows every field but a plain text by its field type."""
    result = []
    taken = {f["id"] for f in fields if f["field_type"] == "text" and f["id"] not in FIELD_TYPES}
    for f in fields:
        ident = f["id"]
        if f["field_type"] != "text":
            ident = f["field_type"]
        elif not ident or ident in FIELD_TYPES:
            ident = _KNOWN.get(f["name"].casefold())
            if not ident or ident in taken:
                ident = f"x-{uuid.uuid4().hex[:12]}"
            taken.add(ident)
        result.append({**f, "id": ident})
    return result


def _new_key(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "type"
    used = {*all_types(), "new"}  # /settings/types/new is the form for a new type
    return next(key for key in (base, *(f"{base}-{n}" for n in range(2, len(used) + 3))) if key not in used)


def save(values: dict[str, Any], key: str | None = None, sure: set[str] = frozenset()) -> tuple[str | None, dict[str, Any]]:
    """Save checked values as a new type, or into a saved one, and bring its entries in line with it.

    Returns (key, {}). If more AI steps would see a text that is already saved, nothing is saved unless the user said yes
    to that field's name (sure): the result is then (None, {"names": the fields, "entries": in how many entries}).
    """
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = get(key) if key else None
        new = {"name": values["name"], "section": values["section"], "show": values["show"], "fields": _with_ids(values["fields"])}
        entries = entries_of(key) if old else []
        if old and (old["built_in"] or entries):
            new["section"] = old["section"]
        before = {f["id"]: f["seen_by"] for f in old["fields"]} if old else {}
        follow = {f["id"] for f in new["fields"] if before.get(f["id"]) != f["seen_by"]}
        opened, count = [], 0
        for e in entries:
            e["fitted"] = fit([{**f, "was": f["seen_by"]} for f in e["fields"]], new, follow)
            names = [f["name"] for f in e["fitted"] if wider(f["seen_by"], f.pop("was"))]
            opened += [name for name in names if name not in opened]
            count += bool(names)
        if set(opened) - sure:
            return None, {"names": opened, "entries": count}
        row = (new["name"], new["section"], db.dumps(new["fields"]), int(new["show"]))
        if old:
            conn.execute("UPDATE entry_types SET name = ?, section = ?, fields = ?, show = ? WHERE key = ?", (*row, key))
        else:
            key = _new_key(new["name"])
            conn.execute("INSERT INTO entry_types (name, section, fields, show, key) VALUES (?, ?, ?, ?, ?)", (*row, key))
        for e in entries:
            if e["fitted"] != e["fields"]:
                conn.execute("UPDATE library_entries SET fields = ?, updated_at = ? WHERE id = ?",
                             (db.dumps(e["fitted"]), db.now(), e["id"]))
    return key, {}


def remove(key: str) -> None:
    """Remove one of the user's own types. The database refuses while an entry uses it."""
    try:
        db.execute("DELETE FROM entry_types WHERE key = ? AND built_in = 0", (key,))
    except sqlite3.IntegrityError as exc:
        raise ValueError("An entry uses this type. Change the type of its entries first.") from exc
