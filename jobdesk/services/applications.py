"""The job tracker: applications, statuses and their history, and each application's folder."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from .. import db
from . import jobs

STATUSES = ["Saved", "Applied", "Online assessment", "Interview", "Offer", "Rejected", "No response", "Withdrawn"]
DOC_FILES = {"resume": "Resume", "cover_letter": "Cover Letter"}


def _safe(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\n\r\t]+', " ", name)
    return re.sub(r"\s+", " ", name).strip(" .")[:80] or "Untitled"


def folder_for(app: dict[str, Any]) -> Path:
    return Path(app["folder"])


def create_for_job(job_id: int) -> int:
    existing = db.one("SELECT id FROM applications WHERE job_id = ?", (job_id,))
    if existing:
        return existing["id"]
    job = jobs.get(job_id)
    if job is None:
        raise ValueError("Job not found")
    base = Path(db.get_setting("applications_dir")).expanduser()
    folder = base / _safe(f"{db.today()} {job['company']} - {job['title']}")
    original = folder
    suffix = 2
    while folder.exists() or db.one("SELECT id FROM applications WHERE folder=?", (str(folder),)):
        folder = original.with_name(f"{original.name} ({suffix})")
        suffix += 1
    stamp = db.now()
    app_id = db.execute(
        "INSERT INTO applications (job_id, status, folder, created_at, updated_at) VALUES (?, 'Saved', ?, ?, ?)",
        (job_id, str(folder), stamp, stamp),
    )
    db.execute("INSERT INTO status_history (application_id, status, changed_at) VALUES (?, 'Saved', ?)", (app_id, stamp))
    db.execute("UPDATE jobs SET stage = 'tracked', updated_at = ? WHERE id = ?", (stamp, job_id))
    return app_id


def get(app_id: int) -> dict[str, Any] | None:
    row = db.one(
        "SELECT a.*, j.company, j.title, j.location, j.job_type, j.source, j.url, j.posting_date, j.deadline, "
        "j.no_deadline, j.match, j.keywords, j.description FROM applications a JOIN jobs j ON j.id = a.job_id WHERE a.id = ?",
        (app_id,),
    )
    if row is None:
        return None
    row["match_data"] = jobs.decorate_match(db.loads(row["match"], None))
    row["keywords_list"] = db.loads(row["keywords"], [])
    row["history"] = db.query(
        "SELECT * FROM status_history WHERE application_id = ? ORDER BY id DESC", (app_id,)
    )
    return row


def list_all(status: str = "", sort: str = "deadline") -> list[dict[str, Any]]:
    sql = (
        "SELECT a.*, j.company, j.title, j.source, j.posting_date, j.deadline, j.no_deadline, j.match "
        "FROM applications a JOIN jobs j ON j.id = a.job_id"
    )
    params: list[Any] = []
    if status:
        sql += " WHERE a.status = ?"
        params.append(status)
    order = {
        "deadline": "CASE WHEN j.deadline IS NULL THEN 1 ELSE 0 END, j.deadline, a.id DESC",
        "posted": "j.posting_date DESC, a.id DESC",
        "added": "a.id DESC",
        "company": "j.company COLLATE NOCASE, a.id DESC",
    }.get(sort, "a.id DESC")
    rows = db.query(f"{sql} ORDER BY {order}", params)
    for r in rows:
        match = db.loads(r["match"], None)
        r["score"] = match.get("score") if match else None
    return rows


def counts() -> dict[str, int]:
    rows = db.query("SELECT status, COUNT(*) AS n FROM applications GROUP BY status")
    return {r["status"]: r["n"] for r in rows}


def set_status(app_id: int, status: str) -> list[str] | None:
    """Returns the names of the files copied to Sent when the status becomes Applied."""
    if status not in STATUSES:
        raise ValueError(f"Unknown status: {status}")
    app = get(app_id)
    if app is None or app["status"] == status:
        return None
    stamp = db.now()
    applied = app["applied_date"] or (db.today() if status == "Applied" else None)
    db.execute(
        "UPDATE applications SET status = ?, applied_date = ?, updated_at = ? WHERE id = ?",
        (status, applied, stamp, app_id),
    )
    db.execute("INSERT INTO status_history (application_id, status, changed_at) VALUES (?, ?, ?)", (app_id, status, stamp))
    return snapshot_sent(app) if status == "Applied" else None


def snapshot_sent(app: dict[str, Any]) -> list[str]:
    """Copy the exported resume and cover letter into a 'Sent' folder: the exact files I applied with."""
    folder = folder_for(app)
    copied = []
    for doc in db.query("SELECT kind FROM documents WHERE application_id = ?", (app["id"],)):
        for suffix in (".docx", ".pdf"):
            src = folder / (DOC_FILES[doc["kind"]] + suffix)
            if src.is_file():
                dest = folder / "Sent" / src.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                copied.append(src.name)
    return copied


def files(app: dict[str, Any]) -> list[dict[str, Any]]:
    folder = folder_for(app)
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.name.startswith((".", "~$")):
            out.append({"name": str(path.relative_to(folder)), "size_kb": max(1, path.stat().st_size // 1024)})
    return out


def delete(app_id: int) -> None:
    app = get(app_id)
    if app:
        db.execute("DELETE FROM applications WHERE id = ?", (app_id,))
        db.execute("UPDATE jobs SET stage = 'analyzed', updated_at = ? WHERE id = ?", (db.now(), app["job_id"]))
