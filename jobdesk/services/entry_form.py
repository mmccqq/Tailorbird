"""The form for a new library entry, and the parts of a saved one: what they show, what is checked and what is saved."""

from __future__ import annotations

import uuid
from typing import Any

from starlette.datastructures import FormData

from .. import db
from . import entry_types, jobs, library

MAX_OWN = 20
MAX_NAME = 60
MAX_VALUE = 2000
STORY_TITLE = "Write a title, so you can find this story."
FACTS = ("organization", "location", "dates", "gpa")  # shown under the title, and edited together with it

# The fields with several texts, each with its own Edit. one: the word for one of them, if the field has a usual name.
ROWS = {
    "achievements": {"one": "achievement", "add": "Add an achievement", "usual": ("Achievements",),
                     "help": "What challenge or problem you faced, what you did, and what the result was.",
                     "kept": "Saved resumes that cite it keep their text. "},
    "lessons": {"one": "lesson", "add": "Add a lesson", "usual": ("Lessons", "Lessons learned"),
                "help": "What you learned, or what you would do better next time.", "kept": ""},
}

# How the known fields look in the form: rows (0 is one line), a hint next to the name, and a help line.
LOOK = {
    "organization": (0, "", ""), "location": (0, "", ""), "dates": (0, "", ""), "gpa": (0, "", ""),
    "summary": (4, "", "What you did, in your own words."),
    "background": (2, "", "Why the project existed, and who it was for."),
    "results": (3, "(one per line)", ""),
    "topics": (2, "", "What the course was about."),
    "courses": (4, "(one per line)", ""),
    "skills": (2, "(comma-separated)", "Each one also goes into your skills list."),
    "link": (0, "", "The project’s page or code. No AI step gets it."),
}


def clean(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").strip()


def split_skills(text: str) -> list[str]:
    """Skills as typed, separated by commas or lines. A repeated one is saved once."""
    found: dict[str, str] = {}
    for name in text.replace("\n", ",").split(","):
        if name.strip():
            found.setdefault(" ".join(name.split()).casefold(), " ".join(name.split()))
    return list(found.values())


def blank() -> dict[str, Any]:
    """New entry. It counts as confirmed, because the user writes it."""
    return {"type": "", "title": "", "texts": {}, "public": False, **{kind: [{"id": "", "text": ""}] for kind in ROWS}, "own": [],
            "sources": "", "gaps": "", "confirmed": True, "removed": []}


def from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    fields = entry["fields_list"]
    return {
        "type": entry["type"], "title": entry["title"], "confirmed": bool(entry["confirmed"]), "removed": [],
        "texts": {f["id"]: ", ".join(f["value"]) if f["field_type"] == "skills" else f["value"]
                  for f in fields if not library.is_own(f) and f["field_type"] not in ROWS},
        "public": bool(entry["link"].get("public")),
        "achievements": [{"id": a["id"], "text": a["text"], "draft": not a["confirmed"]} for a in entry["achievements_list"]],
        "lessons": entry["lessons_list"],
        "own": [f for f in fields if library.is_own(f)],
        "sources": "\n".join(s["ref"] for s in entry["sources_list"]), "gaps": "\n".join(entry["gaps_list"]),
    }


def from_form(data: FormData, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """What was typed. The entry page sends one part of a saved entry, and only that part is in the result. What the user
    removed is named in "removed": a row that is only absent is never deleted.
    An incomplete row stops the save (strict), so typed text is never dropped without a word."""
    drafts = {a["id"] for a in entry["achievements_list"] if not a["confirmed"]} if entry else set()
    ticked = set(data.getlist("achievement_ok"))
    rows = {kind: [{"id": ident, "text": clean(text), "draft": ident in drafts, "ok": ident in ticked}
                   for ident, text in zip(data.getlist(f"{look['one']}_id"), data.getlist(f"{look['one']}_text"), strict=True)]
            for kind, look in ROWS.items()}
    own = [{"id": ident, "field_type": "text", "name": " ".join(name.split()), "value": clean(value), "seen_by": seen}
           for ident, name, value, seen in zip(*(data.getlist(f"own_{key}") for key in ("id", "name", "value", "seen_by")),
                                               strict=True)]
    stories = [{"id": ident, "title": " ".join(title.split()), "text": clean(text)}
               for ident, title, text in zip(*(data.getlist(f"story_{key}") for key in ("id", "title", "text")), strict=True)]
    values = {
        **{key: clean(data.get(key)) for key in ("type", "title", "sources", "gaps") if key in data or not entry},
        "texts": {key.removeprefix("field-"): clean(value) for key, value in data.items() if key.startswith("field-")},
        "public": data.get("public") == "on", **rows, "own": own, "stories": stories,
        "removed": data.getlist("removed"),
    }
    if not entry:
        values |= {"confirmed": data.get("confirmed") == "on", **{kind: rows[kind] or [{"id": "", "text": ""}] for kind in ROWS}}
    return values


def layout(values: dict[str, Any], entry: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    """The fields the form shows. asks: what the type asks for. more: fields it doesn't have, with text in them."""
    entry_type = entry_types.get(values["type"])
    if entry_type is None:
        return {"asks": [], "more": []}
    saved = {f["id"]: f for f in entry["fields_list"]} if entry else {}

    def shown(f: dict[str, Any]) -> dict[str, Any]:
        rows, hint, about = LOOK.get(f["id"], (2, "", ""))
        seen_by = f["seen_by"]
        if f["id"] in saved and entry_types.wider(seen_by, saved[f["id"]]["seen_by"]):  # see entry_types.fit
            seen_by = saved[f["id"]]["seen_by"]
        if f["id"] == "title" and values["type"] == "education":
            about = "Write the degree too, such as “B.S. in Computer Science”."
        seen = "" if f["field_type"] == "link" else entry_types.SEEN_HELP.get(seen_by, "")
        return {**f, "rows": 0 if f["id"] == "title" else rows, "hint": hint, "help": " ".join(x for x in (about, seen) if x)}

    asks = [shown(f) for f in entry_type["fields"]]
    ids = {f["id"] for f in asks}
    filled = {key for key, text in values["texts"].items() if text}
    filled |= {kind for kind in ROWS if any(row["text"] or row["id"] for row in values[kind])}
    order = [*saved, *(key for key in [*values["texts"], *ROWS] if key not in saved)]
    more = [saved.get(key) or entry_types.definition(key) for key in order if key in filled and key not in ids]
    return {"asks": asks, "more": [shown(f) for f in more if f]}


def for_page(entry: dict[str, Any], sent: dict[str, Any] | None = None) -> dict[str, Any]:
    """The entry page: what is saved, with what was typed in the open part (sent) in its place.

    head: the title and the facts under it. body: the other fields that the type asks for or that have text.
    """
    values, sent = from_entry(entry), sent or {"texts": {}, **{kind: [] for kind in ROWS}, "own": [], "stories": []}
    values |= {key: sent[key] for key in ("type", "title", "sources", "gaps") if key in sent}
    values["texts"] = {**values["texts"], **sent["texts"]}
    if "link" in sent["texts"]:
        values["public"] = sent["public"]
    values["stories"] = [{**s, "id": str(s["id"])} for s in entry["stories_list"]]
    empty = {**{kind: {"id": "", "text": ""} for kind in ROWS}, "own": {"id": "", "name": "", "value": "", "seen_by": "all"},
             "stories": {"id": "", "title": "", "text": ""}}
    for key, blank_row in empty.items():
        typed = {row["id"]: row for row in sent[key]}
        values[key] = [typed.get(row["id"], row) for row in values[key]]
        values[f"new_{key}"] = typed.get("", blank_row)
    saved = {f["id"]: f for f in entry["fields_list"]}

    def fields(entry_type: str) -> list[dict[str, Any]]:
        found = layout({**values, "type": entry_type}, entry)
        return [*found["asks"], *found["more"]]

    return {**values, "head": [f for f in fields(values["type"]) if f["id"] in ("title", *FACTS)],
            "body": [{**f, **saved.get(f["id"], {})} for f in fields(entry["type"]) if f["id"] not in ("title", *FACTS)]}


def problems(values: dict[str, Any], entry: dict[str, Any] | None = None) -> dict[str, str]:
    """What to fix before saving, by field name. In the form for a new entry, a row left empty is not a problem: it is
    dropped."""
    found = {}
    entry_type = entry_types.get(values["type"]) if "type" in values else None
    if "type" in values and entry_type is None:
        found["type"] = "Choose a type."
    if "title" in values and not values["title"]:
        name = entry_type["fields"][0]["name"].lower() if entry_type else "title"
        found["title"] = f"Write the {name}, so you can find this entry in your library."
    url = values["texts"].get("link", "")
    if url and (not url.startswith(("https://", "http://")) or not jobs.clean_url(url)):
        found["field-link"] = "Use the full link, starting with https:// or http://."
    for kind, look in ROWS.items():
        for i, row in enumerate(values[kind]):
            if entry and not row["text"]:
                found[f"{look['one']}-{i}"] = f"Write the text, or click Cancel{' and remove this ' + look['one'] if row['id'] else ''}."
    for i, p in enumerate(values["own"]):
        if not (p["name"] or p["value"] or entry):
            continue
        if not p["name"]:
            found[f"own-{i}-name"] = "Give this field a name."
        elif len(p["name"]) > MAX_NAME:
            found[f"own-{i}-name"] = f"Use at most {MAX_NAME} characters."
        if not p["value"]:
            found[f"own-{i}-value"] = f"Write the text, or {'click Cancel' if entry and not p['id'] else 'remove this field'}."
        elif len(p["value"]) > MAX_VALUE:
            found[f"own-{i}-value"] = f"Use at most {MAX_VALUE:,} characters. This has {len(p['value']):,}."
        if p["seen_by"] not in entry_types.SEEN_BY:
            found[f"own-{i}-seen_by"] = "Choose who may see it."
    for i, s in enumerate(values["stories"]):
        if not s["title"]:
            found[f"story-{i}-title"] = STORY_TITLE
    others = {p["id"] for p in entry["own_list"]} - {p["id"] for p in values["own"]} if entry else set()
    if len([p for p in values["own"] if p["name"]]) + len(others) > MAX_OWN:
        found["own"] = f"An entry can have at most {MAX_OWN} fields of your own. Remove one first."
    return found


def _rows(kind: str, saved: list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    typed = {row["id"]: row for row in values[kind] if row["id"]}
    result = []
    for old in saved:
        if old["id"] in values["removed"]:
            continue
        row = typed.pop(old["id"], None)
        result.append({**old, "text": row["text"], **({"confirmed": True} if row.get("ok") else {})} if row else old)
    # New ones, and a changed one that was removed elsewhere in the meantime: the typed text is not lost.
    new = [row for row in values[kind] if not row["id"] or row["id"] in typed]
    return result + entry_types.new_rows(kind, [row["text"] for row in new])


def _own(saved: list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    typed = {p["id"]: p for p in values["own"] if p["id"]}
    result = [typed.pop(p["id"], p) for p in saved if p["id"] not in values["removed"]]
    new = [p for p in values["own"] if not p["id"] or p["id"] in typed]
    return result + [{**p, "id": library.OWN + uuid.uuid4().hex[:12]} for p in new if p["name"]]


def _fields(saved: list[dict[str, Any]], values: dict[str, Any], entry_type: dict[str, Any]) -> list[dict[str, Any]]:
    """The entry's fields after this save: the typed ones, saved ones that weren't in the form, and the user's own."""
    known = {f["id"]: f for f in entry_type["fields"] if f["id"] != "title"}
    result = {f["id"]: f for f in saved if not library.is_own(f)}
    for key, text in values["texts"].items():
        field = result.get(key) or known.get(key) or entry_types.definition(key)
        if field is None:
            continue
        value = split_skills(text) if field["field_type"] == "skills" else text
        if field["field_type"] == "lessons":  # from a page that was open since before there could be several
            value = entry_types.new_rows("lessons", [text])
        result[key] = {**field, "value": value, **({"public": values["public"]} if key == "link" else {})}
    for kind in ROWS:
        field = result.get(kind) or known.get(kind) or entry_types.definition(kind)
        if field:
            result[kind] = {**field, "value": _rows(kind, result.get(kind, {}).get("value", []), values)}
    own = _own([f for f in saved if library.is_own(f)], values)
    return entry_types.fit([f for f in result.values() if f["value"]] + own, entry_type)


def save(values: dict[str, Any], entry_id: int | None = None) -> int | None:
    """Save checked values as a new entry, or the part that was sent into a saved one: nothing else in it changes.
    Returns its number (None if it is gone)."""
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = {"type": "", "fields": "[]", "sources": "[]"}
        if entry_id is not None:
            old = conn.execute("SELECT type, fields, sources FROM library_entries WHERE id = ?", (entry_id,)).fetchone()
            if old is None:
                return None
        row = {key: values[key] for key in ("type", "title", "confirmed") if key in values}
        row["fields"] = db.dumps(_fields(db.loads(old["fields"], []), values, entry_types.get(row.get("type", old["type"]))))
        if "sources" in values:
            read = {s["ref"]: s for s in db.loads(old["sources"], [])}  # a line that stays keeps when it was read
            row["sources"] = db.dumps([read.get(ref, {"ref": ref}) for ref in dict.fromkeys(library.lines(values["sources"]))])
        if "gaps" in values:
            row["gaps"] = db.dumps(library.lines(values["gaps"]))
        row["updated_at"] = db.now()
        if entry_id is not None:
            conn.execute(f"UPDATE library_entries SET {', '.join(f'{key} = ?' for key in row)} WHERE id = ?",
                         (*row.values(), entry_id))
            return entry_id
        row["created_at"] = row["updated_at"]
        return conn.execute(f"INSERT INTO library_entries ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                            tuple(row.values())).lastrowid
