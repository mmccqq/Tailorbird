"""The places a library entry comes from: what one line of its Source is, and what an AI read of it gets."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .. import db
from . import courses, lark, library, projects

MAX_CHARS = 100_000  # of one file, page or pasted text
MAX_LISTED = 200  # file names kept with an entry


class SourceError(Exception):
    """A place that can't be read. The message says what to do."""


def kind(ref: str) -> str:
    """What this line is: "path" (a folder or file on this Mac) or "lark" (a Lark page), which can be read, and "link" or
    "" for anything else, which is only saved as text."""
    if re.match(r"https?://", ref, re.I):
        return "lark" if lark.PAGE.match(ref) else "link"
    return "path" if ref.startswith(("/", "~")) else ""


def can_read(ref: str) -> bool:
    return kind(ref) in ("path", "lark")


def problem(ref: str) -> str:
    """Why this line can't be read, as far as the app knows without opening it. Empty when it can be tried."""
    what = kind(ref)
    if what == "link":
        return f"The app can’t read this link: {ref}. Open the page, then paste its text."
    if not what:
        return f"Write the whole path, starting with /: {ref}"
    if what == "lark":
        return "" if lark.is_configured() else "To read a Lark page, first save your Lark login in Settings."
    path = Path(ref).expanduser()
    if path.is_file() and path.suffix.lower() not in courses.DOC_TYPES:
        return f"The app can’t read this kind of file: {ref}. It reads .docx, .pdf, .md and .txt files."
    if path.is_file() and courses.is_secret(path.name):
        return f"The app doesn’t open a file with a name like this, because it may hold a password: {ref}"
    return ""


def name(ref: str) -> str:
    """A short name for tasks and messages."""
    return {"lark": "a Lark page", "path": Path(ref).name or ref}.get(kind(ref), ref)


def other_entries_folders(folder: Path, entry_id: int | None = None) -> list[str]:
    """The subfolders that are another entry's Source, so a course doesn't repeat its projects."""
    found = set()
    for row in db.query("SELECT id, sources FROM library_entries"):
        for ref in (s["ref"] for s in db.loads(row["sources"], [])):
            path = Path(ref).expanduser()
            if row["id"] != entry_id and kind(ref) == "path" and folder in path.parents:
                found.add(path.relative_to(folder).as_posix())
    return sorted(found)


def _read_text(text: str, title: str, files: list[str], skipped: list[str]) -> dict[str, Any]:
    if not text.strip():
        raise SourceError(f"There is no text in {title}, so there is nothing to read. A scan has only pictures.")
    if len(text) > MAX_CHARS:
        skipped = [*skipped, f"{title} (partly read: the first {MAX_CHARS:,} characters)"]
    return {"title": title, "text": text[:MAX_CHARS], "folder": None, "fingerprint": library.content_hash(text),
            "files": files, "skipped": skipped}


def pasted(text: str) -> dict[str, Any]:
    return _read_text(text, "the pasted text", [], [])


def _course(folder: Path, leave_out: list[str]) -> dict[str, Any]:
    """A course's folder is read from its documents: never its code, and nothing of its projects."""
    paths, left_out = courses.course_files(folder, leave_out)
    docs = courses.course_text(folder, paths)
    return {"title": folder.name, "text": docs["text"], "folder": None, "fingerprint": courses.fingerprint(folder, paths),
            "files": docs["included"], "skipped": left_out + docs["left_out"], "root": folder}


def load(ref: str, *, course: bool = False, leave_out: list[str] | None = None, entry_id: int | None = None) -> dict[str, Any]:
    """What an AI read of this place gets: its text, or the folder it may open. Raises SourceError or LarkError.

    course: a folder is read as a course's. leave_out: subfolders to skip; without it, the ones of other entries.
    """
    if problem(ref):
        raise SourceError(problem(ref))
    if kind(ref) == "lark":
        title, text = lark.client_from_settings().page(ref)
        return _read_text(text, f"Lark page “{title}”", [], [])
    path = Path(ref).expanduser()
    if path.is_dir():
        if leave_out is None:
            leave_out = other_entries_folders(path, entry_id)
        if course:
            return _course(path, leave_out)
        info = projects.scan(path, leave_out)
        if not info["readable"]:
            raise SourceError(f"There is no file in this folder that the app can read: {ref}")
        return {"title": path.name, "text": "", "folder": path, **info}
    if not path.is_file():
        what = "file" if path.suffix.lower() in courses.DOC_TYPES else "folder"
        raise SourceError(f"This {what} isn’t there: {ref}. Check the path.")
    text = courses.file_text(path)
    if text is None:
        raise SourceError(f"The app couldn’t open this file: {ref}. Check that it isn’t damaged or locked with a password.")
    return _read_text(text, path.name, [path.name], [])


def saved(ref: str, found: dict[str, Any], files: list[str] | None = None) -> dict[str, Any]:
    """What an entry keeps with a line of its Source after a read. files: the ones the AI says it opened in a folder."""
    if files is None:
        files = found["files"]
    else:
        files = [f for f in dict.fromkeys(f.removeprefix("./") for f in files) if f in found["readable"]]
    return {"ref": ref, "read_at": db.now(), "fingerprint": found["fingerprint"], "files": files[:MAX_LISTED],
            "skipped": found["skipped"][:MAX_LISTED]}
