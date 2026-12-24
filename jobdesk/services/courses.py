"""Course folders: one folder holding a course's coursework and, optionally, some projects.

The user ticks the subfolders that are projects. One task, read_course, then reads each ticked project on its
own (Claude Code inside that subfolder, like a project folder) and the course itself, from documents Python
picks outside the ticked folders: that read gets no file tools. Every result arrives as a proposal to review.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path, PurePosixPath
from typing import Any

from pypdf import PdfReader

from .. import db, tasks
from ..ai import prompts, schemas
from . import library, projects

DOC_TYPES = {".md", ".txt", ".pdf", ".docx"}
MAX_DOC_BYTES = 20_000_000
MAX_COURSE_CHARS = 60_000
MIN_PART_CHARS = 1_000  # a long document is cut to fit, if at least this much of it still fits
COURSE_STEP = ":course"  # the saved step for the course read; project steps are saved by folder


def _hidden_or_skipped(path: Path) -> bool:
    return path.name.startswith(".") or path.name in projects.SKIP_DIRS or path.is_symlink()


def _secret(name: str) -> bool:
    return any(fnmatch.fnmatch(name.lower(), pat) for pat in projects.SECRET_PATTERNS)


def safe_subfolder(root: Path, rel: str) -> Path | None:
    """The ticked folder, if it is a real subfolder of the course: no link anywhere in its path, not hidden, not a
    dependency or secret folder, at most two levels down, and really inside the course. Otherwise None."""
    parts = PurePosixPath(rel).parts
    if not parts or len(parts) > 2 or any(p in ("..", ".") or p.startswith(".") or p in projects.SKIP_DIRS or _secret(p)
                                         for p in parts):
        return None
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or not path.is_dir():
            return None
    return path if root.resolve() in path.resolve().parents else None


def _count_files(folder: Path) -> int:
    count = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not _hidden_or_skipped(Path(root) / d)]
        count += len(files)
    return count


def subfolders(root: Path) -> list[dict[str, Any]]:
    """The folders the setup page offers: two levels, without hidden, dependency or linked folders."""

    def kids(folder: Path) -> list[Path]:
        try:
            found = [p for p in folder.iterdir() if p.is_dir() and not _hidden_or_skipped(p)]
        except OSError:
            return []
        return sorted(found, key=lambda p: p.name.lower())

    def row(path: Path, children: list[dict[str, Any]]) -> dict[str, Any]:
        return {"path": path.relative_to(root).as_posix(), "name": path.name, "files": _count_files(path),
                "marker": (path / library.MARKER).is_file(), "children": children}

    return [row(top, [row(child, []) for child in kids(top)]) for top in kids(root)]


def parse_setup(root: Path, form: dict[str, str], ticked: list[str]) -> dict[str, Any]:
    """Check the setup form. Raises ValueError with what to fix."""
    name = form.get("name", "").strip()
    if not name:
        raise ValueError("Enter the course name.")
    picked = sorted({t.strip().strip("/") for t in ticked if t.strip().strip("/")})
    for rel in picked:
        if safe_subfolder(root, rel) is None:
            raise ValueError(f"{rel}/ isn't a subfolder this setup can use. Tick only the folders in the list.")
    for outer in picked:
        inner = next((p for p in picked if p.startswith(outer + "/")), None)
        if inner:
            raise ValueError(f"{inner}/ is inside {outer}/, which is also ticked. Untick one of them.")
    return {"name": name, "school": form.get("school", "").strip(), "term": form.get("term", "").strip(),
            "projects": picked}


def last_school() -> str:
    """The school of the most recent course setup, so the next one starts with it."""
    for row in db.query("SELECT setup FROM source_docs WHERE setup != '' ORDER BY updated_at DESC"):
        school = db.loads(row["setup"], {}).get("school", "")
        if school:
            return school
    return ""


def save_setup(doc_id: int, setup: dict[str, Any]) -> int:
    """Save a course setup and start reading it. Refused while a read of this folder is busy."""
    if tasks.active_for("source_doc", doc_id):
        raise ValueError("A read of this folder is in progress. Change the setup when it has finished.")
    db.execute("UPDATE source_docs SET setup = ?, updated_at = ? WHERE id = ?", (db.dumps(setup), db.now(), doc_id))
    return library.queue_processing(doc_id)


# ------------------------------------------------------------------ what the course read may see


def course_files(root: Path, ticked: list[str]) -> tuple[list[Path], list[str]]:
    """The course's own documents, outside every ticked project, and the ones left out with the reason."""
    blocked = {root.joinpath(*PurePosixPath(t).parts) for t in ticked}
    found, left_out = [], []
    for here, dirs, files in os.walk(root):
        here_path = Path(here)
        for d in dirs:
            if _secret(d) and not _hidden_or_skipped(here_path / d):
                left_out.append(f"{(here_path / d).relative_to(root).as_posix()}/ (secret folder)")
        dirs[:] = sorted(d for d in dirs if not _hidden_or_skipped(here_path / d) and not _secret(d)
                         and here_path / d not in blocked)
        for name in sorted(files):
            path = here_path / name
            rel = path.relative_to(root).as_posix()
            if path.suffix.lower() not in DOC_TYPES or name.startswith(".") or path.is_symlink():
                continue
            if _secret(name):
                left_out.append(f"{rel} (secret)")
                continue
            try:
                too_big = path.stat().st_size > MAX_DOC_BYTES
            except OSError:
                continue
            if too_big:
                left_out.append(f"{rel} (larger than 20 MB)")
                continue
            found.append(path)
    found.sort(key=lambda p: (len(p.relative_to(root).parts), p.relative_to(root).as_posix().lower()))
    return found, left_out


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _files_fingerprint(root: Path, paths: list[Path]) -> str:
    stats = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        stats.append(f"{path.relative_to(root).as_posix()}:{stat.st_size}:{int(stat.st_mtime)}")
    return _fingerprint(*stats)


def _text(path: Path) -> str | None:
    try:
        if path.suffix.lower() == ".pdf":
            text = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
        elif path.suffix.lower() == ".docx":
            text = library.docx_text(path)
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - a broken file is listed as skipped, not fatal
        return None
    # PDF text can hold stray halves of characters ("surrogates") that can't be sent; replace them.
    return text.encode("utf-8", "replace").decode("utf-8")


def course_text(root: Path, paths: list[Path]) -> dict[str, Any]:
    """Join the documents, top-level files first, up to MAX_COURSE_CHARS. Lists what was used and left out."""
    blocks, included, left_out, used = [], [], [], 0
    for path in paths:
        rel = path.relative_to(root).as_posix()
        text = _text(path)
        if text is None:
            left_out.append(f"{rel} (couldn't be read)")
            continue
        if not text.strip():
            continue
        head, body = f"--- {rel} ---\n", text.strip()
        room = MAX_COURSE_CHARS - used - len(head) - 1
        if len(body) > room:
            if room < MIN_PART_CHARS:
                left_out.append(f"{rel} (over the {MAX_COURSE_CHARS:,} character limit)")
                continue
            body = body[:room]
            left_out.append(f"{rel} (partly read: the first {room:,} characters)")
        block = f"{head}{body}\n"
        blocks.append(block)
        included.append(rel)
        used += len(block)
    return {"text": "\n".join(blocks), "included": included, "left_out": left_out}


# ------------------------------------------------------------------ the task


def _save_step(task: dict[str, Any], steps: dict[str, Any]) -> None:
    options = db.loads(task.get("options"), {})
    options["steps"] = steps
    db.execute("UPDATE tasks SET options = ?, updated_at = ? WHERE id = ?", (db.dumps(options), db.now(), task["id"]))


@tasks.register("read_course", on_failure=library._doc_failed)
def _read_course(task: dict[str, Any]) -> None:
    """Read each ticked project, then the course. Each finished read is saved in the task, so a retry (for
    example after the usage limit) repeats only the reads whose input changed. Proposals are saved at the end."""
    doc = library.get_doc(task["ref_id"])
    if doc is None:
        return
    setup = library.setup_of(doc)
    root = Path(doc["ref"])
    if not setup:
        raise ValueError("This folder has no course setup. Use Set up as a course first.")
    if not root.is_dir():
        raise ValueError(f"Folder not found: {root}")
    gone = [p for p in setup["projects"] if safe_subfolder(root, p) is None]
    if gone:
        raise ValueError("These ticked folders are gone, or are now links: " + ", ".join(f"{p}/" for p in gone)
                         + ". Change the setup, then read again.")
    whole = projects.scan(root)  # before the reads, so a file changed during them is noticed by the next Sync

    setup_key = _fingerprint(doc["setup"])
    steps = db.loads(task.get("options"), {}).get("steps", {})
    org = " · ".join(part for part in (setup["school"], setup["name"]) if part)
    entries, files_read = [], []
    count = len(setup["projects"])

    for n, rel in enumerate(setup["projects"], 1):
        folder = safe_subfolder(root, rel)
        key = _fingerprint(setup_key, projects.scan(folder)["fingerprint"])
        if steps.get(rel, {}).get("key") != key:
            entry, consulted, _ = projects.read_folder(task, folder, progress=f"Project {n} of {count} · {rel}/ · ")
            steps[rel] = {"key": key, "entry": entry, "files": consulted}
            _save_step(task, steps)
        step = steps[rel]
        entries.append({**step["entry"], "type": "project", "folder": rel, "organization": org})
        files_read += [f"{rel}/{f}" for f in step["files"]]

    paths, left_out = course_files(root, setup["projects"])
    key = _fingerprint(setup_key, _files_fingerprint(root, paths))
    if steps.get(COURSE_STEP, {}).get("key") != key:
        docs = course_text(root, paths)
        entry: dict[str, Any] = {}
        if docs["text"]:  # with no documents, the entry is made from the setup alone: no AI call
            tasks.set_progress(task["id"], f"The course · reading {len(docs['included'])} documents…")
            course = ", ".join(part for part in (setup["name"], setup["school"], setup["term"]) if part)
            data = tasks.ai_call(task, prompts.read_course(course, setup["projects"], docs["text"]), schemas.COURSE)
            entry = data.get("entry") or {}
        steps[COURSE_STEP] = {"key": key, "entry": entry, "files": docs["included"], "left_out": docs["left_out"]}
        _save_step(task, steps)
    step = steps[COURSE_STEP]
    entries.append({**step["entry"], "type": "course", "folder": "", "title": setup["name"],
                    "organization": setup["school"], "dates": setup["term"] or step["entry"].get("dates", "")})
    files_read += step["files"]

    current = library.get_doc(doc["id"])
    if current is None:
        return
    if current["setup"] != doc["setup"]:
        raise ValueError("The course setup changed while reading, so nothing was saved. Read the folder again.")
    library.replace_entries(doc["id"], entries, by_folder=True)
    skipped = whole["skipped"] + left_out + step.get("left_out", [])
    db.execute(
        "UPDATE source_docs SET status = 'ready', error = '', processed_hash = ?, content_hash = ?, files_read = ?, "
        "files_skipped = ?, last_read = ?, updated_at = ? WHERE id = ?",
        (whole["fingerprint"], whole["fingerprint"], db.dumps(files_read[:projects.MAX_LISTED]),
         db.dumps(skipped[:projects.MAX_LISTED]), db.now(), db.now(), doc["id"]),
    )
