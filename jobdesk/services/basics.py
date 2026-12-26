"""Basic information: the user's contact details, to copy into application forms. No AI step gets them from here."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from starlette.datastructures import FormData

from .. import db
from . import resume_doc

SETTING = "basic_information"
LINES = ("Name", "Phone number", "Email address", "LinkedIn link", "GitHub link", "Personal page")
MAX_NAME = 60
MAX_VALUE = 500

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\(?\d[\d \u00a0().-]{6,}\d")
_LINK = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?:/[^\s|•·,;]*)?", re.I)


def found_in_resume() -> dict[str, str]:
    """What code finds at the top of the base Word resume, by line name. Links behind a word count too."""
    path = Path(db.get_setting("base_resume_path")).expanduser()
    try:
        doc = Document(str(path))
    except Exception:  # noqa: BLE001 - no resume, or not a Word file: the page then starts empty
        return {}
    texts, links = [], []
    for p in doc.paragraphs:
        if resume_doc.section_key(p):
            break
        texts.append(p.text.strip())
        links += [link.address for link in p.hyperlinks if link.address]
    texts = [t for t in texts if t]
    if not texts:
        return {}
    found = {"Name": re.split(r"\s*[|•·]\s*|\t", texts[0])[0]}
    if _EMAIL.search(found["Name"]) or _PHONE.search(found["Name"]):
        del found["Name"]
    text = "\n".join(texts)
    email = _EMAIL.search(text) or _EMAIL.search("\n".join(links))
    if email:
        found["Email address"] = email.group()
    phone = _PHONE.search(text)
    if phone:
        found["Phone number"] = phone.group().strip()
    for link in [x for x in links if x.startswith("http")] + _LINK.findall(_EMAIL.sub(" ", text)):
        name = ("LinkedIn link" if "linkedin.com" in link.lower() else "GitHub link" if "github.com" in link.lower()
                else "Personal page")
        found.setdefault(name, link)
    return found


def lines() -> tuple[list[dict[str, Any]], bool]:
    """The lines to show, and whether the user has saved them. Until then they hold what the resume says."""
    saved = db.loads(db.get_setting(SETTING), [])
    if saved:
        return saved, True
    found = found_in_resume()
    return [{"name": name, "value": found.get(name, "")} for name in LINES], False


def from_form(data: FormData) -> list[dict[str, Any]]:
    """What was typed. A saved line that is only absent is kept: the user removes one by name, in "removed"."""
    typed = [{"name": " ".join(name.split()), "value": " ".join(value.split()), "new": bool(new)}
             for name, value, new in zip(*(data.getlist(f"line_{key}") for key in ("name", "value", "new")), strict=True)]
    there = {x["name"].casefold() for x in typed}
    removed = set(data.getlist("removed")) - set(LINES)
    return typed + [x for x in lines()[0] if x["name"].casefold() not in there and x["name"] not in removed]


def problems(typed: list[dict[str, Any]]) -> dict[str, str]:
    """What to fix before saving, by field name. A new line left empty is not a problem: it is dropped."""
    found, names = {}, set()
    for i, line in enumerate(typed):
        name = line["name"].casefold()
        if line["value"] and not name:
            found[f"line-{i}-name"] = "Give this line a name."
        elif len(name) > MAX_NAME:
            found[f"line-{i}-name"] = f"Use at most {MAX_NAME} characters."
        elif name and name in names:
            found[f"line-{i}-name"] = "There is already a line with this name."
        if len(line["value"]) > MAX_VALUE:
            found[f"line-{i}-value"] = f"Use at most {MAX_VALUE} characters."
        names.add(name)
    return found


def save(typed: list[dict[str, Any]]) -> None:
    db.set_setting(SETTING, db.dumps([{"name": x["name"], "value": x["value"]} for x in typed if x["name"]]))
