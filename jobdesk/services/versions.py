"""Every saved text as a version, and the files that the user exports from it into the application's folder."""
from __future__ import annotations

import hashlib
import io
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from pypdf import PdfReader

from .. import db
from . import applications, library

LOCK = threading.RLock()
NAMES = applications.DOC_FILES
SHORTENED = "Shortened with AI"


def _sha(blob):
    return hashlib.sha256(blob or b"").hexdigest()


def fingerprint(word, pdf):
    return _sha(word) + ":" + _sha(pdf)


def word_text(blob):
    return library.docx_text(io.BytesIO(blob))


def pdf_text(blob):
    if not blob:
        return "", 0
    pages = PdfReader(io.BytesIO(blob)).pages
    return "\n".join(p.extract_text() or "" for p in pages).strip(), len(pages)


def numbers(app_id):
    """The number the user sees for each version, by its id: every resume and every letter counts its own versions from 1."""
    return {v["id"]: v["number"] for v in db.query(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY kind ORDER BY id) AS number FROM versions WHERE application_id=?", (app_id,))}


def with_numbers(text, shown):
    """Saved texts, such as "Restored #12", name a version by its id. Put in the number the user sees."""
    return re.sub(r"#(\d+)", lambda m: f"#{shown.get(int(m[1]), m[1])}", text)


def _numbered(app_id, rows):
    shown = numbers(app_id)
    return [{**row, "number": shown[row["id"]], "label": with_numbers(row["label"], shown)} for row in rows]


def history(app_id, kind):
    return _numbered(app_id, db.query(
        "SELECT id, label, publication, created_at, approved_at, resume_id, fingerprint, pdf IS NOT NULL AS has_pdf "
        "FROM versions WHERE application_id=? AND kind=? ORDER BY id DESC", (app_id, kind)))


def fetch(app_id, ident, kind=None):
    row = db.one("SELECT * FROM versions WHERE application_id=? AND id=?", (app_id, ident))
    if not row or (kind and row["kind"] != kind):
        raise ValueError("Version not found for this application.")
    return _numbered(app_id, [row])[0]


def current(app_id, kind):
    return next((v for v in history(app_id, kind) if v["publication"] == "published"), None)


def paths(app_id, kind):
    """Where the exported Word file and PDF of an application go."""
    word = Path(db.one("SELECT folder FROM applications WHERE id=?", (app_id,))["folder"]) / (NAMES[kind] + ".docx")
    return word, word.with_suffix(".pdf")


def disk(doc):
    return tuple(path.read_bytes() if path.is_file() else None for path in paths(doc["application_id"], doc["kind"]))


def _known(app_id, kind):
    """The hashes of every Word file and PDF in the version history. A file with another hash was changed outside the app."""
    pairs = [v["fingerprint"].split(":") for v in history(app_id, kind)]
    return {word for word, _ in pairs}, {pdf for _, pdf in pairs}


def files(doc, version):
    """The exported files in the folder, and how each one stands to the current text: "current", "old" (the text is newer),
    or changed outside the app. A Word edit of the current text is "edited", and the PDF from before it is "no edit".
    A Word edit of an older text is "edited old"."""
    words, pdfs = _known(doc["application_id"], doc["kind"])
    now = version["fingerprint"].split(":") if version else ["", ""]
    out = []
    for path, blob, known, mine in zip(paths(doc["application_id"], doc["kind"]), disk(doc), (words, pdfs), now):
        if blob is None:
            continue
        pdf = path.suffix == ".pdf"
        if _sha(blob) == mine:
            state = "current"
        elif _sha(blob) in known:
            state = "old"
        elif pdf:
            state = "other"
        else:
            state = "edited" if doc["docx_path"] else "edited old"
        written = datetime.fromtimestamp(path.stat().st_mtime)
        stamp = written.strftime("%b %-d, %H:%M" if written.year == datetime.now().year else "%b %-d, %Y, %H:%M")
        out.append({"name": path.name, "pdf": pdf, "state": state, "time": stamp,
                    "pages": doc["page_count"] if pdf and state != "other" else None})
    if [f["state"] for f in out] == ["edited", "current"]:
        out[1]["state"] = "no edit"
    return out


def word_now(doc):
    """The Word file of the text as it is now, also with a Word edit that isn't a version yet."""
    version = current(doc["application_id"], doc["kind"])
    if not version or any(f["state"] == "edited" for f in files(doc, version)):
        return disk(doc)[0]
    return fetch(doc["application_id"], version["id"])["docx"]


def _insert(conn, doc, word, pdf, label, resume_id):
    return conn.execute(
        "INSERT INTO versions(application_id,kind,label,content,notes,warnings,docx,pdf,fingerprint,resume_id,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (doc["application_id"], doc["kind"], label, doc["content"], doc["notes"], doc["warnings"],
         word, pdf, fingerprint(word, pdf), resume_id, db.now())).lastrowid


def stage_revision(task, content, notes, warnings, word):
    """Persist the revision and retry checkpoint together, without touching the current text."""
    options = db.loads(task["options"], {})
    doc = {"application_id": task["ref_id"], "kind": "resume", "content": db.dumps(content),
           "notes": notes, "warnings": db.dumps(warnings)}
    with db.tx() as conn:
        ident = _insert(conn, doc, word, None, "Revision", None)
        conn.execute("UPDATE versions SET publication='pending' WHERE id=?", (ident,))
        options["candidate"] = ident
        conn.execute("UPDATE tasks SET options=? WHERE id=?", (db.dumps(options), task["id"]))
    return ident


def promote(app, candidate, source_id):
    return publish(app, "resume", db.loads(candidate["content"], {}), candidate["notes"],
                   db.loads(candidate["warnings"], []), candidate["docx"], "Revision",
                   expected=source_id, staged=candidate["id"], pdf=candidate["pdf"])


def capture(app_id, kind):
    """Archive a Word edit, or a document from before the version history. Returns the current version."""
    with LOCK:
        doc = db.one("SELECT * FROM documents WHERE application_id=? AND kind=?", (app_id, kind))
        if not doc:
            return None
        word, pdf = disk(doc)
        previous = current(app_id, kind)
        if not previous:
            if not word:
                raise ValueError("Working Word file is missing. Restore the file before continuing.")
            with db.tx() as conn:
                return _insert(conn, doc, word, pdf, "Imported draft", None)
        if not word or _sha(word) in _known(app_id, kind)[0]:
            return previous["id"]
        content = db.loads(doc["content"], {})
        content["external"] = True
        content.pop("citations", None)
        doc["content"] = db.dumps(content)
        with db.tx() as conn:
            if not doc["docx_path"]:  # an edit of an older export: keep it, but the newer text stays the current one
                ident = _insert(conn, doc, word, None, "Word edit of an older export", previous["resume_id"])
                conn.execute("UPDATE versions SET publication='held' WHERE id=?", (ident,))
                return previous["id"]
            conn.execute("UPDATE documents SET content=?, pdf_path='', pdf_error='' WHERE id=?", (doc["content"], doc["id"]))
            return _insert(conn, doc, word, None, "External edit", previous["resume_id"])


def _write(path, blob):
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(blob)
    os.replace(tmp.name, path)


def publish(app, kind, content, notes, warnings, word, label, resume_id=None, expected=None, staged=None, pdf=None):
    """Make a text the current version, if the draft it was made from is still current. The files in the folder stay as they
    are until the user exports."""
    doc = {"application_id": app["id"], "kind": kind, "content": db.dumps(content),
           "notes": notes, "warnings": db.dumps(warnings)}
    with LOCK:
        current_id = capture(app["id"], kind)
        if expected is not None and (current_id or 0) != expected:
            raise ValueError("The document changed while working. Your newer draft was kept.")
        # documents names a file only while it holds the current text, for example after restoring the version it came from.
        docx_path, pdf_path = (str(path) if blob and blob == there else ""
                               for path, blob, there in zip(paths(app["id"], kind), (word, pdf), disk(doc)))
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
                "INSERT INTO documents(application_id,kind,content,notes,warnings,docx_path,pdf_path,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(application_id,kind) DO UPDATE SET content=excluded.content, notes=excluded.notes, "
                "warnings=excluded.warnings,docx_path=excluded.docx_path,pdf_path=excluded.pdf_path,"
                "pdf_error='',updated_at=excluded.updated_at",
                (app["id"], kind, doc["content"], notes, doc["warnings"], docx_path, pdf_path, db.now(), db.now()))
        return ident


def write_word(app_id, kind):
    """Export the Word file of the current version."""
    with LOCK:
        word = fetch(app_id, capture(app_id, kind), kind)["docx"]
        path = paths(app_id, kind)[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        with db.tx() as conn:
            conn.execute("UPDATE documents SET docx_path=? WHERE application_id=? AND kind=?", (str(path), app_id, kind))
            _write(path, word)


def write_pdf(app_id, kind, ident, pdf, pages):
    """Export the PDF of the current version, and keep it with that version. Its text, review and approval don't change."""
    with LOCK:
        if capture(app_id, kind) != ident:
            raise ValueError("The text changed while Word made the PDF. Export it again.")
        path = paths(app_id, kind)[1]
        if path.is_file() and _sha(path.read_bytes()) not in _known(app_id, kind)[1]:
            # The app didn't make this one, so it isn't in the version history: keep it under another name.
            path.rename(path.with_name(f"{NAMES[kind]} (replaced {datetime.now():%Y-%m-%d %H.%M.%S}).pdf"))
        word = fetch(app_id, ident, kind)["docx"]
        with db.tx() as conn:
            conn.execute("UPDATE versions SET pdf=?, fingerprint=? WHERE id=?", (pdf, fingerprint(word, pdf), ident))
            conn.execute("UPDATE documents SET pdf_path=?, page_count=?, pdf_error='' WHERE application_id=? AND kind=?",
                         (str(path), pages, app_id, kind))
            _write(path, pdf)


def restore(app, ident):
    row = fetch(app["id"], ident)
    return publish(app, row["kind"], db.loads(row["content"], {}), row["notes"], db.loads(row["warnings"], []),
                   row["docx"], f"Restored #{ident}", row["resume_id"], pdf=row["pdf"])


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
