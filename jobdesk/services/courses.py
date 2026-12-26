"""Course folders: one folder holding a course's coursework and, optionally, some projects.

The user ticks the subfolders that are projects. Each of them is read like a project folder. The course itself is read
from documents Python picks outside the ticked folders: that read gets no file tools.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path, PurePosixPath
from typing import Any

from pypdf import PdfReader

from . import library, projects

DOC_TYPES = {".md", ".txt", ".pdf", ".docx"}
MAX_DOC_BYTES = 20_000_000
MAX_COURSE_CHARS = 60_000
MIN_PART_CHARS = 1_000  # a long document is cut to fit, if at least this much of it still fits
MARKER = "tailorbird.md"  # a folder with this file is offered as a project


def _hidden_or_skipped(path: Path) -> bool:
    return path.name.startswith(".") or path.name in projects.SKIP_DIRS or path.is_symlink()


def is_secret(name: str) -> bool:
    return any(fnmatch.fnmatch(name.lower(), pat) for pat in projects.SECRET_PATTERNS)


def safe_subfolder(root: Path, rel: str) -> Path | None:
    """The ticked folder, if it is a real subfolder of the course: no link anywhere in its path, not hidden, not a
    dependency or secret folder, at most two levels down, and really inside the course. Otherwise None."""
    parts = PurePosixPath(rel).parts
    if not parts or len(parts) > 2 or any(p in ("..", ".") or p.startswith(".") or p in projects.SKIP_DIRS or is_secret(p)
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
    """The folders the setup page offers: two levels, without hidden, dependency, linked or secret folders."""

    def kids(folder: Path) -> list[Path]:
        try:
            found = [p for p in folder.iterdir() if p.is_dir() and not _hidden_or_skipped(p) and not is_secret(p.name)]
        except OSError:
            return []
        return sorted(found, key=lambda p: p.name.lower())

    def row(path: Path, children: list[dict[str, Any]]) -> dict[str, Any]:
        return {"path": path.relative_to(root).as_posix(), "name": path.name, "files": _count_files(path),
                "marker": (path / MARKER).is_file(), "children": children}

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
    return {"name": name, "school": form.get("school", "").strip(), "dates": form.get("dates", "").strip(),
            "projects": picked}


# ------------------------------------------------------------------ what the course read may see


def course_files(root: Path, ticked: list[str]) -> tuple[list[Path], list[str]]:
    """The course's own documents, outside every ticked project, and the ones left out with the reason."""
    blocked = {root.joinpath(*PurePosixPath(t).parts) for t in ticked}
    found, left_out = [], []
    for here, dirs, files in os.walk(root):
        here_path = Path(here)
        for d in dirs:
            if is_secret(d) and not _hidden_or_skipped(here_path / d):
                left_out.append(f"{(here_path / d).relative_to(root).as_posix()}/ (secret folder)")
        dirs[:] = sorted(d for d in dirs if not _hidden_or_skipped(here_path / d) and not is_secret(d)
                         and here_path / d not in blocked)
        for name in sorted(files):
            path = here_path / name
            rel = path.relative_to(root).as_posix()
            if path.suffix.lower() not in DOC_TYPES or name.startswith(".") or path.is_symlink():
                continue
            if is_secret(name):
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


def file_text(path: Path) -> str | None:
    """The text of a .pdf, .docx, .md or .txt file, or of any other text file. None if it can't be opened."""
    try:
        if path.suffix.lower() == ".pdf":
            text = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
        elif path.suffix.lower() == ".docx":
            text = library.docx_text(path)
        else:
            text = path.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - the caller says that this file couldn't be read
        return None
    # PDF text can hold stray halves of characters ("surrogates") that can't be sent; replace them.
    return text.encode("utf-8", "replace").decode("utf-8")


def fingerprint(root: Path, paths: list[Path]) -> str:
    """Changes when one of the course's documents does."""
    lines = []
    for path in paths:
        stat = path.stat()
        lines.append(f"{path.relative_to(root).as_posix()}:{stat.st_size}:{int(stat.st_mtime)}")
    return library.content_hash("\n".join(lines))


def course_text(root: Path, paths: list[Path]) -> dict[str, Any]:
    """Join the documents, top-level files first, up to MAX_COURSE_CHARS. Lists what was used and left out."""
    blocks, included, left_out, used = [], [], [], 0
    for path in paths:
        rel = path.relative_to(root).as_posix()
        text = file_text(path)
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
