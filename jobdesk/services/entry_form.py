"""The form for one library entry, used by New entry and Edit: what it shows, what it checks and what it saves."""

from __future__ import annotations

import uuid
from typing import Any

from starlette.datastructures import FormData

from .. import db
from . import jobs, library

TEXTS = ("title", "organization", "location", "dates", "summary", "what_i_did")
LISTS = ("results", "skills", "gaps")
LINKS = ("repository", "demo", "documentation")
SEEN_BY = {"all": "All AI steps", "letter": "Letter and interview only", "me": "Only me"}
MAX_PROPERTIES = 20
MAX_NAME = 60
MAX_VALUE = 2000


def _clean(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").strip()


def _shown(entry: dict[str, Any], key: str) -> str:
    """A saved list as the text its box shows."""
    return (", " if key == "skills" else "\n").join(entry[f"{key}_list"])


def blank() -> dict[str, Any]:
    """New entry. It counts as confirmed, because the user writes it."""
    return {**dict.fromkeys((*TEXTS, *LISTS, *LINKS), ""), "type": "", "public": False, "confirmed": True,
            "achievements": [{"id": "", "text": ""}], "properties": [], "removed": []}


def from_entry(entry: dict[str, Any]) -> dict[str, Any]:
    links = entry["links_data"]
    achievements = [{"id": a["id"], "text": library.achievement_text(a), "draft": not a["confirmed"]}
                    for a in entry["achievements_list"]]
    return {
        **{key: entry[key] for key in ("type", *TEXTS)},
        **{key: _shown(entry, key) for key in LISTS},
        **{key: links.get(key, "") for key in LINKS},
        "public": bool(links.get("public")), "confirmed": bool(entry["confirmed"]),
        "achievements": achievements or [{"id": "", "text": ""}],
        "properties": entry["properties_list"], "removed": [],
    }


def from_form(data: FormData, entry: dict[str, Any] | None = None) -> dict[str, Any]:
    """What was typed. Rows the user removed are named in "removed": a row that is only absent is never deleted.
    An incomplete row stops the save (strict), so typed text is never dropped without a word."""
    drafts = {a["id"] for a in entry["achievements_list"] if not a["confirmed"]} if entry else set()
    ticked = set(data.getlist("achievement_ok"))
    achievements = [{"id": ident, "text": _clean(text), "draft": ident in drafts, "ok": ident in ticked}
                    for ident, text in zip(data.getlist("achievement_id"), data.getlist("achievement_text"), strict=True)]
    properties = [{"id": ident, "name": " ".join(name.split()), "value": _clean(value), "seen_by": seen}
                  for ident, name, value, seen in zip(*(data.getlist(f"property_{key}")
                                                        for key in ("id", "name", "value", "seen_by")), strict=True)]
    return {
        **{key: _clean(data.get(key)) for key in ("type", *TEXTS, *LISTS, *LINKS)},
        "public": data.get("public") == "on", "confirmed": data.get("confirmed") == "on",
        "achievements": achievements, "properties": properties, "removed": data.getlist("removed"),
    }


def problems(values: dict[str, Any]) -> dict[str, str]:
    """What to fix before saving, by field name. A new row left empty is not a problem: it is dropped."""
    found = {}
    if values["type"] not in library.ENTRY_TYPES:
        found["type"] = "Choose a type."
    if not values["title"]:
        found["title"] = "Write a title, so you can find this entry in your library."
    for key in LINKS:
        url = values[key]
        if url and (not url.startswith(("https://", "http://")) or not jobs.clean_url(url)):
            found[key] = "Use the full link, starting with https:// or http://."
    for i, a in enumerate(values["achievements"]):
        if a["id"] and not a["text"]:
            found[f"achievement-{i}"] = "Write the text, or remove this achievement."
    for i, p in enumerate(values["properties"]):
        if not (p["name"] or p["value"] or p["id"]):
            continue
        if not p["name"]:
            found[f"property-{i}-name"] = "Give this field a name."
        elif len(p["name"]) > MAX_NAME:
            found[f"property-{i}-name"] = f"Use at most {MAX_NAME} characters."
        if not p["value"]:
            found[f"property-{i}-value"] = "Write the text, or remove this field."
        elif len(p["value"]) > MAX_VALUE:
            found[f"property-{i}-value"] = f"Use at most {MAX_VALUE:,} characters. This has {len(p['value']):,}."
        if p["seen_by"] not in SEEN_BY:
            found[f"property-{i}-seen_by"] = "Choose who may see it."
    if len([p for p in values["properties"] if p["name"]]) > MAX_PROPERTIES:
        found["properties"] = f"An entry can have at most {MAX_PROPERTIES} fields of your own. Remove one first."
    return found


def _achievements(saved: list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    typed = {a["id"]: a for a in values["achievements"] if a["id"]}
    result = []
    for a in saved:
        if a["id"] in values["removed"]:
            continue
        row = typed.pop(a["id"], None)
        if row and row["text"] != _clean(library.achievement_text(a)):  # an unchanged one keeps its separate fields
            a = {"id": a["id"], "confirmed": a["confirmed"], "text": row["text"]}
        if row and row.get("ok"):
            a = {**a, "confirmed": True}
        result.append(a)
    # New ones, and a changed one that was removed elsewhere in the meantime: the typed text is not lost.
    new = [a for a in values["achievements"] if not a["id"] or a["id"] in typed]
    return result + [{"id": uuid.uuid4().hex[:12], "confirmed": True, "text": a["text"]} for a in new if a["text"]]


def _properties(saved: list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    typed = {p["id"]: p for p in values["properties"] if p["id"]}
    result = [typed.pop(p["id"], p) for p in saved if p["id"] not in values["removed"]]
    new = [p for p in values["properties"] if not p["id"] or p["id"] in typed]
    return result + [{**p, "id": uuid.uuid4().hex[:12]} for p in new if p["name"]]


def save(values: dict[str, Any], entry_id: int | None = None) -> int | None:
    """Save checked values as a new entry, or into an existing one. Returns its number (None if it is gone).

    Text that only differs in line ends or outer spaces is kept as it was saved, so opening and saving an entry
    never makes a match or a resume look out of date.
    """
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = None
        if entry_id is not None:
            row = conn.execute("SELECT * FROM library_entries WHERE id = ?", (entry_id,)).fetchone()
            if row is None:
                return None
            old = library.decorate(dict(row))
        row = {"type": values["type"], "confirmed": int(values["confirmed"])}
        for key in TEXTS:
            row[key] = old[key] if old and _clean(old[key]) == values[key] else values[key]
        for key in LISTS:
            typed = ([s.strip() for s in values[key].replace("\n", ",").split(",") if s.strip()] if key == "skills"
                     else library.lines(values[key]))
            row[key] = old[key] if old and _clean(_shown(old, key)) == values[key] else db.dumps(typed)
        row["achievements"] = db.dumps(_achievements(old["achievements_list"] if old else [], values))
        row["properties"] = db.dumps(_properties(old["properties_list"] if old else [], values))
        links = {**{key: values[key] for key in LINKS}, "public": values["public"]}
        row["links"] = db.dumps(links) if any(links.values()) or (old and old["links_data"]) else "{}"
        row["updated_at"] = db.now()
        if old:
            conn.execute(f"UPDATE library_entries SET {', '.join(f'{key} = ?' for key in row)} WHERE id = ?",
                         (*row.values(), entry_id))
            return entry_id
        row["created_at"] = row["updated_at"]
        return conn.execute(f"INSERT INTO library_entries ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                            tuple(row.values())).lastrowid
