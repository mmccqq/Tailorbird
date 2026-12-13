"""Tailored resume and cover letter for an application: AI drafting, fact checks, Word + PDF export."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

from .. import config, db, tasks
from ..ai import prompts, schemas
from . import applications, jobs, library, resume_doc

FILE_NAMES = {"resume": "Resume", "cover_letter": "Cover Letter"}


# -------------------------------------------------------------- template


def template_status() -> dict[str, Any]:
    path = config.template_path()
    base = Path(db.get_setting("base_resume_path")).expanduser()
    return {
        "exists": path.is_file(),
        "path": str(path),
        "base": str(base),
        "base_exists": base.is_file(),
        "budget": db.loads(db.get_setting("resume_budget"), None),
    }


def build_template() -> dict[str, Any]:
    base = Path(db.get_setting("base_resume_path")).expanduser()
    if not base.is_file():
        raise resume_doc.TemplateError(f"Base resume not found: {base}. Set its path in Settings.")
    info = resume_doc.build_template(base, config.template_path())
    db.set_setting("resume_budget", db.dumps(info["budget"]))
    return info


def ensure_template() -> Path:
    path = config.template_path()
    if not path.is_file():
        build_template()
    return path


# ------------------------------------------------------------- documents


def get(app_id: int, kind: str) -> dict[str, Any] | None:
    doc = db.one("SELECT * FROM documents WHERE application_id = ? AND kind = ?", (app_id, kind))
    if doc:
        doc["content_data"] = db.loads(doc["content"], {})
        doc["warnings_list"] = db.loads(doc["warnings"], [])
    return doc


def _save(app_id: int, kind: str, content: dict[str, Any], notes: str, warnings: list[str], export: dict[str, Any]) -> None:
    stamp = db.now()
    db.execute(
        "INSERT INTO documents (application_id, kind, content, notes, warnings, docx_path, pdf_path, page_count, pdf_error, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(application_id, kind) DO UPDATE SET content = excluded.content, notes = excluded.notes, "
        "warnings = excluded.warnings, docx_path = excluded.docx_path, pdf_path = excluded.pdf_path, "
        "page_count = excluded.page_count, pdf_error = excluded.pdf_error, updated_at = excluded.updated_at",
        (
            app_id,
            kind,
            db.dumps(content),
            notes,
            db.dumps(warnings),
            export["docx"],
            export.get("pdf") or "",
            export.get("pages"),
            export.get("pdf_error", ""),
            stamp,
            stamp,
        ),
    )


def export(app: dict[str, Any], kind: str, content: dict[str, Any]) -> dict[str, Any]:
    """Write the .docx into the application's folder and convert it to PDF with Word."""
    template = ensure_template()
    folder = applications.folder_for(app)
    docx = folder / f"{FILE_NAMES[kind]}.docx"
    pdf = folder / f"{FILE_NAMES[kind]}.pdf"
    if kind == "resume":
        resume_doc.render(template, content, docx)
    else:
        name = (resume_doc.header_lines(template) or [""])[0]
        resume_doc.render_cover_letter(template, content, name, date.today().strftime("%B %-d, %Y"), docx)
    result: dict[str, Any] = {"docx": str(docx), "pdf": None, "pages": None, "pdf_error": ""}
    try:
        resume_doc.to_pdf(docx, pdf)
        result["pdf"] = str(pdf)
        result["pages"] = resume_doc.page_count(pdf)
    except Exception as exc:  # noqa: BLE001 - the .docx is still usable
        result["pdf_error"] = str(exc)
    return result


def _library_text(entries: list[dict[str, Any]]) -> str:
    return prompts.format_entries(entries).lower()


def _present(value: str, hay: str) -> bool:
    words = [w for w in re.split(r"[^a-z0-9+#.]+", value.lower()) if len(w) > 1]
    return all(w in hay for w in words) if words else True


def fact_warnings(content: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """Flag text that doesn't appear in the library, so I can check it before sending."""
    hay = _library_text(entries)
    warnings = []
    for job in content.get("experience", []):
        for field in ("company", "dates"):
            if job.get(field) and not _present(job[field], hay):
                warnings.append(f"Experience {field} \"{job[field]}\" was not found in the library.")
    for skill in content.get("skills", []):
        for item in [s.strip() for s in skill.get("items", "").split(",") if s.strip()]:
            if not _present(item, hay):
                warnings.append(f"Skill \"{item}\" was not found in the library.")
    return warnings


def _clean_resume(content: dict[str, Any]) -> dict[str, Any]:
    def strip(s: Any) -> str:
        return str(s or "").strip()

    return {
        "summary": strip(content.get("summary")),
        "skills": [
            {"category": strip(s.get("category")), "items": strip(s.get("items"))}
            for s in content.get("skills", [])
            if strip(s.get("category")) or strip(s.get("items"))
        ],
        "projects": [
            {
                "name": strip(p.get("name")),
                "role": strip(p.get("role")),
                "tech": strip(p.get("tech")),
                "bullets": [strip(b) for b in p.get("bullets", []) if strip(b)],
            }
            for p in content.get("projects", [])
            if strip(p.get("name"))
        ],
        "experience": [
            {
                "title": strip(e.get("title")),
                "company": strip(e.get("company")),
                "location": strip(e.get("location")),
                "dates": strip(e.get("dates")),
                "bullets": [strip(b) for b in e.get("bullets", []) if strip(b)],
            }
            for e in content.get("experience", [])
            if strip(e.get("title")) or strip(e.get("company"))
        ],
    }


def resume_text(content: dict[str, Any]) -> str:
    parts = [content.get("summary", "")]
    for s in content.get("skills", []):
        parts.append(f"{s['category']} {s['items']}")
    for p in content.get("projects", []):
        parts += [p["name"], p["role"], p["tech"], *p["bullets"]]
    for e in content.get("experience", []):
        parts += [e["title"], e["company"], *e["bullets"]]
    return resume_doc.plain("\n".join(parts))


def keyword_report(app: dict[str, Any], content: dict[str, Any]) -> dict[str, list[str]]:
    return resume_doc.keyword_report(app["keywords_list"], resume_text(content))


def queue_resume(app_id: int) -> int:
    return tasks.enqueue("tailor_resume", "Tailor resume", "application", app_id)


def queue_cover_letter(app_id: int) -> int:
    return tasks.enqueue("cover_letter", "Write cover letter", "application", app_id)


def save_resume_edits(app_id: int, content: dict[str, Any]) -> None:
    app = applications.get(app_id)
    if app is None:
        raise ValueError("Application not found")
    previous = get(app_id, "resume")
    content = _clean_resume(content)
    warnings = fact_warnings(content, library.confirmed_entries())
    result = export(app, "resume", content)
    if result["pages"] and result["pages"] > 1:
        warnings.append(f"The resume is {result['pages']} pages. Shorten it to fit one page.")
    _save(app_id, "resume", content, previous["notes"] if previous else "", warnings, result)


def save_cover_edits(app_id: int, letter: dict[str, Any]) -> None:
    app = applications.get(app_id)
    if app is None:
        raise ValueError("Application not found")
    result = export(app, "cover_letter", letter)
    warnings = [f"The cover letter is {result['pages']} pages."] if result["pages"] and result["pages"] > 1 else []
    _save(app_id, "cover_letter", letter, "", warnings, result)


# ----------------------------------------------------------------- tasks


def _context(task: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    app = applications.get(task["ref_id"])
    if app is None:
        raise ValueError("Application not found")
    job = jobs.get(app["job_id"])
    entries = library.confirmed_entries()
    if not entries:
        raise ValueError("The library has no confirmed entries yet.")
    return app, job, entries


def _guide(key: str) -> str:
    row = db.one("SELECT content FROM guide WHERE key = ?", (key,))
    return row["content"] if row else ""


@tasks.register("tailor_resume")
def _tailor_resume(task: dict[str, Any]) -> None:
    app, job, entries = _context(task)
    ensure_template()
    budget = db.loads(db.get_setting("resume_budget"), None) or {"words": 420, "bullets": 12, "skill_lines": 4}
    tasks.set_progress(task["id"], "Writing the tailored resume…")
    data = tasks.ai_call(task, prompts.tailor_resume(job, entries, _guide("resume"), budget), schemas.RESUME)
    notes = data.get("notes", "")
    content = _clean_resume(data)
    tasks.set_progress(task["id"], "Exporting to Word and PDF…")
    result = export(app, "resume", content)
    attempts = 0
    while result["pages"] and result["pages"] > 1 and attempts < 2:
        attempts += 1
        tasks.set_progress(task["id"], f"Resume is {result['pages']} pages; shortening (try {attempts})…")
        content = _clean_resume(
            tasks.ai_call(task, prompts.shorten_resume(content, result["pages"], budget), schemas.RESUME)
        )
        result = export(app, "resume", content)
    warnings = fact_warnings(content, entries)
    if result["pages"] and result["pages"] > 1:
        warnings.append(f"The resume is still {result['pages']} pages. Remove a bullet or two below and save.")
    _save(app["id"], "resume", content, notes, warnings, result)


@tasks.register("cover_letter")
def _cover_letter(task: dict[str, Any]) -> None:
    app, job, entries = _context(task)
    template = ensure_template()
    name = (resume_doc.header_lines(template) or [""])[0]
    data = tasks.ai_call(
        task, prompts.cover_letter(job, entries, _guide("cover_letter"), name, db.today()), schemas.COVER_LETTER
    )
    letter = {
        "greeting": data.get("greeting", "").strip(),
        "paragraphs": [p.strip() for p in data.get("paragraphs", []) if p.strip()],
        "closing": data.get("closing", "").strip(),
    }
    result = export(app, "cover_letter", letter)
    warnings = [f"The cover letter is {result['pages']} pages."] if result["pages"] and result["pages"] > 1 else []
    _save(app["id"], "cover_letter", letter, "", warnings, result)
