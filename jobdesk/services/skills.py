"""The skills list. Entries are the only place where skills are saved: this reads them there and writes them there."""

from __future__ import annotations

from typing import Any

from .. import db
from . import entry_types, library


def all_skills(entries: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every skill of the confirmed entries, by name, with the entries it is in. Upper and lower case don't matter."""
    found: dict[str, dict[str, Any]] = {}
    for e in library.confirmed_entries() if entries is None else entries:
        for name in e["skills_list"]:
            skill = found.setdefault(name.casefold(), {"name": name, "entries": []})
            if e not in skill["entries"]:
                skill["entries"].append(e)
    return sorted(found.values(), key=lambda s: s["name"].casefold())


def find(name: str) -> dict[str, Any] | None:
    return next((s for s in all_skills() if s["name"].casefold() == name.casefold()), None)


def check_name(name: str) -> str:
    """Why this can't be a skill's name, or "". A comma separates two skills in the entry's form."""
    if not name:
        return "Write the skill."
    return "Leave out the comma: it separates two skills." if "," in name else ""


def _write(skill: dict[str, Any], change: Any) -> None:
    """Change the skills of the entries this skill is in, all or none."""
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for e in skill["entries"]:
            row = conn.execute("SELECT fields FROM library_entries WHERE id = ?", (e["id"],)).fetchone()
            fields = db.loads(row["fields"], []) if row else []
            for f in fields:
                if f["id"] == "skills":
                    names: dict[str, str] = {}
                    for name in change(f["value"]):
                        names.setdefault(name.casefold(), name)
                    f["value"] = list(names.values())
            if row:
                conn.execute("UPDATE library_entries SET fields = ?, updated_at = ? WHERE id = ?",
                             (db.dumps([f for f in fields if f["value"]]), db.now(), e["id"]))


def rename(skill: dict[str, Any], name: str) -> None:
    """Give a skill another name in all its entries. With the name of another skill, the two become one."""
    old = skill["name"].casefold()
    _write(skill, lambda names: [name if n.casefold() == old else n for n in names])


def remove(skill: dict[str, Any]) -> None:
    old = skill["name"].casefold()
    _write(skill, lambda names: [n for n in names if n.casefold() != old])


def choices() -> list[dict[str, Any]]:
    """The entries a skill can be added to: those whose type has a Skills field."""
    with_skills = {key for key, t in entry_types.all_types().items() if any(f["id"] == "skills" for f in t["fields"])}
    return [e for e in library.list_entries() if e["type"] in with_skills]


def add(name: str, entry: dict[str, Any]) -> None:
    """Add a skill to one entry."""
    entry_type = entry_types.get(entry["type"])
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        fields = db.loads(conn.execute("SELECT fields FROM library_entries WHERE id = ?", (entry["id"],)).fetchone()["fields"], [])
        if not any(f["id"] == "skills" for f in fields):
            fields.append({**next(f for f in entry_type["fields"] if f["id"] == "skills"), "value": []})
        for f in fields:
            if f["id"] == "skills" and name.casefold() not in {n.casefold() for n in f["value"]}:
                f["value"].append(name)
        conn.execute("UPDATE library_entries SET fields = ?, updated_at = ? WHERE id = ?",
                     (db.dumps(entry_types.fit(fields, entry_type)), db.now(), entry["id"]))
