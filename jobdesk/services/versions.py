"""Immutable copies of exported files, separate from the editable working files."""
from __future__ import annotations

import hashlib
import io
import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

from docx import Document
from pypdf import PdfReader

from .. import db
from . import applications

LOCK = threading.RLock()
NAMES = {"resume": "Resume", "cover_letter": "Cover Letter"}


def fingerprint(word, pdf):
    return hashlib.sha256(word).hexdigest() + ":" + hashlib.sha256(pdf or b"").hexdigest()


def word_text(blob):
    return "\n".join(p.text for p in Document(io.BytesIO(blob)).paragraphs if p.text.strip())


def pdf_text(blob):
    if not blob:
        return "", 0
    pages = PdfReader(io.BytesIO(blob)).pages
    return "\n".join(p.extract_text() or "" for p in pages).strip(), len(pages)


def history(app_id, kind):
    return db.query("SELECT id, label, publication, created_at, approved_at, resume_id, fingerprint, pdf IS NOT NULL AS has_pdf "
                    "FROM versions WHERE application_id=? AND kind=? ORDER BY id DESC", (app_id, kind))


def fetch(app_id, ident, kind=None):
    row = db.one("SELECT * FROM versions WHERE application_id=? AND id=?", (app_id, ident))
    if not row or (kind and row["kind"] != kind):
        raise ValueError("Version not found for this application.")
    return row


def current(app_id, kind):
    return next((v for v in history(app_id, kind) if v["publication"] == "published"), None)


def disk(doc):
    if not doc or not Path(doc["docx_path"]).is_file():
        return None, None
    word = Path(doc["docx_path"]).read_bytes()
    pdf = Path(doc["pdf_path"])
    if not doc["pdf_path"]:
        pdf = Path(doc["docx_path"]).with_suffix(".pdf")
    return word, pdf.read_bytes() if pdf.is_file() else None


def changed(doc, version):
    if not doc:
        return False
    word, pdf = disk(doc)
    return not word or not version or fingerprint(word, pdf) != version["fingerprint"]


def _insert(conn, doc, word, pdf, label, resume_id):
    return conn.execute(
        "INSERT INTO versions(application_id,kind,label,content,notes,warnings,docx,pdf,fingerprint,resume_id,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (doc["application_id"], doc["kind"], label, doc["content"], doc["notes"], doc["warnings"],
         word, pdf, fingerprint(word, pdf), resume_id, db.now())).lastrowid


def stage_revision(task, content, notes, warnings, result):
    """Persist the files and retry checkpoint together, without touching working files."""
    options = db.loads(task["options"], {})
    doc = {"application_id": task["ref_id"], "kind": "resume", "content": db.dumps(content),
           "notes": notes, "warnings": db.dumps(warnings)}
    with db.tx() as conn:
        ident = _insert(conn, doc, result["docx"], result["pdf"], "Revision", None)
        conn.execute("UPDATE versions SET publication='pending' WHERE id=?", (ident,))
        options["candidate"] = ident
        conn.execute("UPDATE tasks SET options=? WHERE id=?", (db.dumps(options), task["id"]))
    return ident


def promote(app, candidate, source_id):
    return publish(app, "resume", db.loads(candidate["content"], {}), candidate["notes"],
                   db.loads(candidate["warnings"], []), candidate["docx"], candidate["pdf"], "",
                   "Revision", expected=source_id, staged=candidate["id"])


def capture(app_id, kind):
    """Archive a pre-upgrade document or a Word edit before replacing or reviewing it."""
    with LOCK:
        doc = db.one("SELECT * FROM documents WHERE application_id=? AND kind=?", (app_id, kind))
        if not doc:
            return None
        word, pdf = disk(doc)
        if not word:
            raise ValueError("Working Word file is missing. Restore the file before continuing.")
        previous = current(app_id, kind)
        if previous and previous["fingerprint"] == fingerprint(word, pdf):
            return previous["id"]
        with db.tx() as conn:
            if previous:
                old = conn.execute("SELECT docx FROM versions WHERE id=?", (previous["id"],)).fetchone()
                if word != old["docx"]:
                    content = db.loads(doc["content"], {})
                    content["external"] = True
                    content.pop("citations", None)
                    doc["content"] = db.dumps(content)
                    conn.execute("UPDATE documents SET content=? WHERE id=?", (doc["content"], doc["id"]))
            return _insert(conn, doc, word, pdf, "External edit" if previous else "Imported draft",
                           previous and previous["resume_id"])


def _write(path, blob):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(blob)
    os.replace(tmp.name, path)


def publish(app, kind, content, notes, warnings, word, pdf, error, label, resume_id=None, expected=None, staged=None):
    """Publish only after rendering succeeds and the draft is still current."""
    folder = applications.folder_for(app)
    folder.mkdir(parents=True, exist_ok=True)
    docx_path = folder / (NAMES[kind] + ".docx")
    pdf_path = docx_path.with_suffix(".pdf")
    try:
        pages = len(PdfReader(io.BytesIO(pdf)).pages) if pdf else None
    except Exception as exc:
        raise ValueError("Cannot restore an unreadable PDF. Rebuild the PDF from Word.") from exc
    doc = {"application_id": app["id"], "kind": kind, "content": db.dumps(content),
           "notes": notes, "warnings": db.dumps(warnings)}
    with LOCK:
        if not docx_path.is_file() and label.startswith("Restored #"):
            current_id = (current(app["id"], kind) or {}).get("id")
        else:
            current_id = capture(app["id"], kind)
        if expected is not None and (current_id or 0) != expected:
            raise ValueError("The document changed while working. Your newer draft was kept.")
        with db.tx() as conn:
            if staged is None:
                ident = _insert(conn, doc, word, pdf, label, resume_id)
            else:
                ident = staged
                updated = conn.execute(
                    "UPDATE versions SET publication='published' WHERE id=? AND application_id=? "
                    "AND kind=? AND publication='pending' AND fingerprint=?",
                    (ident, app["id"], kind, fingerprint(word, pdf)))
                if updated.rowcount != 1:
                    raise ValueError("The revision is no longer pending.")
            conn.execute(
                "INSERT INTO documents(application_id,kind,content,notes,warnings,docx_path,pdf_path,page_count,"
                "pdf_error,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(application_id,kind) DO UPDATE SET content=excluded.content, notes=excluded.notes, "
                "warnings=excluded.warnings,docx_path=excluded.docx_path,pdf_path=excluded.pdf_path,"
                "page_count=excluded.page_count,pdf_error=excluded.pdf_error,updated_at=excluded.updated_at",
                (app["id"], kind, doc["content"], notes, doc["warnings"], str(docx_path),
                 str(pdf_path) if pdf else "", pages, error, db.now(), db.now()))
            _write(docx_path, word)
            if pdf:
                _write(pdf_path, pdf)
            elif pdf_path.is_file() and current_id:
                # Keep the previous PDF out of the working set after export failure.
                pdf_path.rename(folder / f"{NAMES[kind]} (previous {current_id}).pdf")
        return ident


def restore(app, ident):
    row = fetch(app["id"], ident)
    return publish(app, row["kind"], db.loads(row["content"], {}), row["notes"], db.loads(row["warnings"], []),
                   row["docx"], row["pdf"], "" if row["pdf"] else "This version has no PDF.",
                   f"Restored #{ident}", row["resume_id"])


def approve(app_id, kind, ident):
    with LOCK:
        if capture(app_id, kind) != ident:
            raise ValueError("The file changed. Check the latest version before approving.")
        row = fetch(app_id, ident, kind)
        if kind == "cover_letter" and row["resume_id"] != approved_resume(app_id)["id"]:
            raise ValueError("Check the letter against the latest approved resume first.")
        db.execute("UPDATE versions SET approved_at=? WHERE id=?", (db.now(), ident))


def approved_resume(app_id):
    current_id = capture(app_id, "resume")
    version = current(app_id, "resume")
    if not current_id or not version["approved_at"]:
        raise ValueError("Approve the current resume before writing or reviewing the letter.")
    return fetch(app_id, current_id, "resume")
