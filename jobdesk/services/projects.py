"""Project folders on this Mac: scanning, change detection and AI reading."""

from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path
from typing import Any

from .. import db, tasks
from ..ai import prompts, schemas
from . import library

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".next", ".nuxt",
    "target", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", ".ruff_cache", "coverage", ".gradle",
    ".terraform", "out", ".cache",
}
SECRET_PATTERNS = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
    "*secret*", "*credential*", "*.keystore", ".npmrc", ".pypirc",
]
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp4", ".mov", ".mp3", ".wav", ".zip", ".gz",
    ".tar", ".rar", ".7z", ".dmg", ".exe", ".dll", ".so", ".dylib", ".class", ".jar", ".pyc", ".o",
    ".bin", ".sqlite", ".db", ".woff", ".woff2", ".ttf", ".otf", ".parquet", ".pkl", ".pt", ".onnx",
}
MAX_FILE_BYTES = 1_000_000
MAX_LISTED = 300


def scan(folder: Path) -> dict[str, Any]:
    """List the files the AI may read and the ones it must skip, plus a fingerprint for change detection."""
    readable: list[str] = []
    skipped: list[str] = []
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(folder):
        rel_root = Path(root).relative_to(folder)
        for d in sorted(dirs):
            if d in SKIP_DIRS:
                skipped.append(f"{rel_root / d}/ (dependencies or build output)")
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            rel = str(rel_root / name) if str(rel_root) != "." else name
            path = Path(root) / name
            if any(fnmatch.fnmatch(name.lower(), pat) for pat in SECRET_PATTERNS):
                skipped.append(f"{rel} (secret)")
                continue
            if path.suffix.lower() in BINARY_EXTS:
                skipped.append(f"{rel} (binary)")
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > MAX_FILE_BYTES:
                skipped.append(f"{rel} (larger than 1 MB)")
                continue
            readable.append(rel)
            digest.update(f"{rel}:{stat.st_size}:{int(stat.st_mtime)}\n".encode())
    return {"readable": readable, "skipped": skipped, "fingerprint": digest.hexdigest()}


def folders() -> list[str]:
    return db.loads(db.get_setting("project_folders"), [])


def add_folder(path_text: str) -> int:
    folder = Path(path_text.strip()).expanduser()
    if not folder.is_dir():
        raise ValueError(f"Folder not found: {folder}")
    folder = folder.resolve()
    current = folders()
    if str(folder) not in current:
        current.append(str(folder))
        db.set_setting("project_folders", db.dumps(current))
    return refresh(folder, force=True)


def remove_folder(doc_id: int) -> None:
    doc = library.get_doc(doc_id)
    if doc and doc["kind"] == "project":
        db.set_setting("project_folders", db.dumps([f for f in folders() if f != doc["ref"]]))
    library.delete_doc(doc_id)


def refresh(folder: Path, force: bool = False) -> int:
    """Scan a folder; queue an AI read if its files changed since the last read."""
    info = scan(folder)
    doc_id, changed = library.upsert_doc(
        "project", str(folder), folder.name, raw_text="", url=f"file://{folder}", h=info["fingerprint"]
    )
    db.execute(
        "UPDATE source_docs SET files_skipped = ? WHERE id = ?",
        (db.dumps(info["skipped"][:MAX_LISTED]), doc_id),
    )
    if changed or force:
        library.queue_processing(doc_id)
    return doc_id


def check_all() -> int:
    """Re-scan every project folder; returns how many were queued for reading."""
    queued = 0
    for path in folders():
        folder = Path(path)
        if not folder.is_dir():
            continue
        before = db.one("SELECT processed_hash FROM source_docs WHERE ref = ?", (str(folder),))
        if before is None or before["processed_hash"] != scan(folder)["fingerprint"]:
            refresh(folder, force=True)
            queued += 1
    return queued


@tasks.register("read_project", on_failure=library._doc_failed)
def _read_project(task: dict[str, Any]) -> None:
    doc = library.get_doc(task["ref_id"])
    if doc is None:
        return
    folder = Path(doc["ref"])
    if not folder.is_dir():
        raise ValueError(f"Folder not found: {folder}")
    info = scan(folder)
    tasks.set_progress(task["id"], f"Reading {len(info['readable'])} files…")
    data = tasks.ai_call(
        task,
        prompts.read_project(folder.name, doc["excerpt"]),
        schemas.PROJECT,
        tools=("Read", "Glob", "Grep"),
        cwd=folder,
        block_secrets=True,
        timeout=1200,
    )
    entry = data.get("entry") or {}
    entry["type"] = "project"
    library.replace_entries(doc["id"], [entry])
    db.execute(
        "UPDATE source_docs SET status = 'ready', error = '', processed_hash = ?, content_hash = ?, files_read = ?, "
        "files_skipped = ?, last_read = ?, updated_at = ? WHERE id = ?",
        (
            info["fingerprint"],
            info["fingerprint"],
            db.dumps(data.get("files_consulted", [])[:MAX_LISTED]),
            db.dumps(info["skipped"][:MAX_LISTED]),
            db.now(),
            db.now(),
            doc["id"],
        ),
    )
