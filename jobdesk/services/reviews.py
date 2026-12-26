"""Independent document reviews, source checks and single-step revisions."""
from __future__ import annotations

import difflib
import io
import re
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from .. import db, tasks
from ..ai import prompts, schemas
from . import documents, jobs, library, resume_doc, scoring, versions


RUBRIC_VERSION = "2026-12-26"


def inspect_files(word, pdf, keywords):
    doc = Document(io.BytesIO(word))
    paragraphs = [p for p in doc.paragraphs if p.text.strip()]
    source = versions.word_text(word)
    try:
        extracted, pages = versions.pdf_text(pdf)
    except Exception:
        extracted, pages = "", 0
    checks = {}
    plain = scoring.normalize(extracted)
    valid = bool(plain) and "\ufffd" not in plain
    checks["Selectable PDF text"] = "Pass" if valid else ("Review" if pdf else "Unavailable")
    checks["One page"] = ("Pass" if pages == 1 else "Review") if pages else "Unavailable"
    missing, positions = [], []
    terms = {keyword: [] for keyword in keywords}
    section = "Contact"
    def compact(text):
        return re.sub(r"\W+", "", text.casefold())

    body = compact(extracted)
    for p in paragraphs:
        key = resume_doc.section_key(p)
        if key:
            section = key.title()
        index = body.find(compact(p.text))
        if index < 0:
            missing.append(p.text)
        else:
            positions.append(index)
        for term in terms:
            if resume_doc.keyword_in_text(term, p.text) and section not in terms[term]:
                terms[term].append(section)
    checks["Word content in PDF"] = ("Review" if missing else "Pass") if extracted else "Unavailable"
    checks["Reading order"] = ("Review" if missing or positions != sorted(positions) else "Pass") if extracted else "Unavailable"
    columns = doc.element.xpath("//w:cols")
    checks["Simple layout"] = "Review" if doc.tables or any(c.get(qn("w:num"), "1") != "1" for c in columns) else "Pass"
    sizes = [r.font.size or r.style.font.size or p.style.font.size or doc.styles["Normal"].font.size
             for p in paragraphs for r in p.runs if r.text.strip()]
    checks["10 pt or larger"] = ("Review" if any(s and s.pt < 10 for s in sizes)
                                  else "Pass" if sizes and all(sizes) else "Unavailable")
    return {"text": extracted if valid else source, "provisional": not valid, "checks": checks,
            "missing": missing if extracted else [], "terms": terms, "pages": pages, "preview": extracted}


def latest(ident):
    row = db.one("SELECT * FROM reviews WHERE version_id=? ORDER BY id DESC LIMIT 1", (ident,))
    return {**db.loads(row["report"], {}), "review_id": row["id"]} if row else {}


def _save(ident, report, entries, job, letter=False):
    report.update(model=db.get_setting("model"), rubric=RUBRIC_VERSION, effort=db.get_setting("effort"),
                  library_hash=library.content_hash(prompts.format_entries(entries, letter)),
                  posting_hash=library.content_hash(prompts._job_block(job)), reviewed=db.now())
    db.execute("INSERT INTO reviews(version_id,report,created_at) VALUES (?,?,?)",
               (ident, db.dumps(report), db.now()))


def _rate(task, job, text):
    return scoring.rated_call(task, prompts.review_resume(job, text), schemas.REVIEW,
                              job["requirements_list"], text, "resume")


def _baseline_key(job, fingerprint):
    # Hash the actual reviewer prompt (including the posting and requirement IDs).
    # The library is deliberately absent from the independent score.
    return library.content_hash(db.dumps([
        fingerprint, prompts.review_resume(job, ""), schemas.REVIEW, RUBRIC_VERSION,
        scoring.GROUPS, schemas.RESUME_DIMENSIONS, db.get_setting("model"), db.get_setting("effort"),
    ]))


def _baseline(task, job):
    path = Path(db.get_setting("base_resume_path")).expanduser()
    if not path.is_file():
        return {}
    original = path.read_bytes()
    fingerprint = versions.fingerprint(original, None)
    key = _baseline_key(job, fingerprint)
    cached = db.one("SELECT report FROM baseline_reviews WHERE job_id=? AND cache_key=?", (job["id"], key))
    if cached:
        return db.loads(cached["report"], {})
    tasks.set_progress(task["id"], "Reviewing the original Word resume independently…")
    report = _rate(task, job, versions.word_text(original))
    report.update(fingerprint=fingerprint, cache_key=key)
    db.execute("INSERT INTO baseline_reviews(job_id,cache_key,report) VALUES (?,?,?) "
               "ON CONFLICT(job_id) DO UPDATE SET cache_key=excluded.cache_key, report=excluded.report",
               (job["id"], key, db.dumps(report)))
    return report


def _review(task, job, entries, version):
    info = inspect_files(version["docx"], version["pdf"], job["keywords_list"])
    if not info["text"].strip():
        raise ValueError("No readable text. Check your document before reviewing.")
    baseline = _baseline(task, job)
    tasks.set_progress(task["id"], "Reviewing the exported resume against the posting…")
    report = _rate(task, job, info["text"])
    report.update(baseline=baseline, inspection=info)
    # Compare only after the independent calls. Never put the candidate ratings in the reviewer prompt.
    match = job["match_data"] or {}
    if (match.get("evidence_hash") == library.content_hash(prompts.format_entries(entries))
            and match.get("posting_hash") == library.content_hash(prompts._job_block(job))):
        candidate = {r["id"]: r for r in match.get("ratings", [])}
        for row in report["ratings"]:
            source = candidate.get(row["id"])
            if source:
                row["candidate"] = source
                if source["rating"] and not row["rating"]:
                    row["gap"] = "Omitted evidence"
                elif source["rating"] > row["rating"]:
                    row["gap"] = "Strengthen the example"
                elif not source["rating"]:
                    row["gap"] = "Check the claim" if row["rating"] else "Unknown · ask for evidence"
    tasks.set_progress(task["id"], "Checking the claims against confirmed sources…")
    citations = db.loads(version["content"], {}).get("citations", [])
    report["verification"] = tasks.ai_call(task, prompts.verify_resume(info["text"], entries, citations),
                                           schemas.VERIFY, call_kind="verify_resume")
    _save(version["id"], report, entries, job)
    return report


def suggestions(report):
    check = report.get("verification", {})
    return [*report.get("suggestions", []), *check.get("opportunities", []),
            *(issue["correction"] for issue in check.get("issues", []))]


@tasks.register("review_resume")
def review_resume(task):
    app, job, entries = documents._context(task)
    options = db.loads(task["options"], {})
    version = versions.fetch(app["id"], options["version"], "resume")
    _review(task, job, entries, version)


def _stale(report, job, digest):
    if (report.get("library_hash") != digest or report.get("posting_hash") != library.content_hash(prompts._job_block(job))
            or report.get("rubric") != RUBRIC_VERSION or report.get("model") != db.get_setting("model")
            or report.get("effort") != db.get_setting("effort")):
        return True
    if "baseline" in report:
        base = Path(db.get_setting("base_resume_path")).expanduser()
        key = _baseline_key(job, versions.fingerprint(base.read_bytes(), None)) if base.is_file() else None
        return report["baseline"].get("cache_key") != key
    return False


def _check_source(app_id, job_id, options, report):
    if versions.capture(app_id, "resume") != options["version"]:
        raise ValueError("A newer draft exists. Review it before revising.")
    current = latest(options["version"])
    if (not report or current.get("review_id") != options.get("review_id", report.get("review_id"))
            or _stale(report, jobs.get(job_id), library.content_hash(prompts.format_entries(library.confirmed_entries())))):
        raise ValueError("The review or its inputs changed. Refresh the review and select edits again.")


@tasks.register("revise_resume")
def revise_resume(task):
    """Generate once, resume a pending evaluation on retry, and publish only a clean improvement."""
    app, job, entries = documents._context(task)
    options = db.loads(task["options"], {})
    source_id = options["version"]
    report = latest(source_id)
    ident = options.get("candidate")
    if ident:
        candidate = versions.fetch(app["id"], ident, "resume")
        if candidate["publication"] != "pending":
            return  # A restart after the publish/hold transaction only needs to finish the task.
    _check_source(app["id"], job["id"], options, report)
    if not ident:
        source = versions.fetch(app["id"], source_id, "resume")
        revision = {"draft": versions.word_text(source["docx"]), "changes": options["chosen"],
                    "instruction": "Apply only supported selected changes. Preserve other facts and manual edits."}
        ident = documents.write_resume(task, app, job, entries, source_id, revision)
        candidate = versions.fetch(app["id"], ident, "resume")
    result = latest(ident) or _review(task, job, entries, candidate)
    with versions.LOCK:
        _check_source(app["id"], job["id"], options, report)
        before, after = report["score"], result["score"]
        if result["verification"]["issues"]:
            reason = "Source check flagged factual issues"
        elif before is None or after is None:
            reason = "Cannot compare scores"
        elif after <= before:
            reason = f"Score did not improve ({before} → {after})"
        elif (not result["inspection"]["pages"]
              or not report["inspection"]["provisional"] and result["inspection"]["provisional"]):
            reason = "The revised PDF could not be checked"
        else:
            versions.promote(app, candidate, source_id)
            tasks.set_progress(task["id"], f"Revision #{ident} improved the score from {before} to {after}. Check the draft.")
            return
        db.execute("UPDATE versions SET publication='held', label=? WHERE id=? AND publication='pending'",
                   (f"Revision · {reason}", ident))
        tasks.set_progress(task["id"], f"{reason}. Kept #{source_id} current. Compare #{ident} in version history.")


@tasks.register("review_letter")
def review_letter(task):
    app, job, entries = documents._context(task)
    options = db.loads(task["options"], {})
    resume = versions.approved_resume(app["id"])
    version = versions.fetch(app["id"], options["version"], "cover_letter")
    info = inspect_files(version["docx"], version["pdf"], [])
    context = documents.letter_context(app)
    prompt = prompts.review_letter(job, info["text"], versions.word_text(resume["docx"]), context, entries)
    report = tasks.ai_call(task, prompt, schemas.LETTER_REVIEW)
    scoring.score(report, [], info["text"], "letter")
    report.update(resume_id=resume["id"], context_hash=library.content_hash(db.dumps(context)), inspection=info)
    db.execute("UPDATE versions SET approved_at=NULL WHERE id=?", (version["id"],))
    _save(version["id"], report, entries, job, letter=True)


def comparison(app_id, ident, other):
    row = versions.fetch(app_id, ident)
    first = versions.fetch(app_id, other, row["kind"]) if other else None
    before = versions.word_text(first["docx"]) if first else ""
    after = versions.word_text(row["docx"])
    diff = list(difflib.ndiff(before.splitlines(), after.splitlines()))
    return row, diff, latest(ident)


def workspace(app, resume, cover):
    entries = library.confirmed_entries()
    job = jobs.get(app["job_id"])
    prefs = documents.preferences(app)
    state = {"prefs": prefs, "layout": documents.layout(app, entries),
             "courses": [e for e in entries if e["section"] == "coursework"],
             "notes": [n for n in library.personal_notes() if n["sharing"] != "private"],
             "requirements": job["requirements_list"], "unmatched": job["unmatched"]}
    digest = library.content_hash(prompts.format_entries(entries))
    match = job["match_data"] or {}
    state["outdated_plan"] = (match.get("evidence_hash") != digest
                              or match.get("posting_hash") != library.content_hash(prompts._job_block(job)))
    for kind, doc in (("resume", resume), ("cover_letter", cover)):
        history = versions.history(app["id"], kind)
        active = next((v for v in history if v["publication"] == "published"), None)
        modified = versions.changed(doc, active)
        report = latest(active["id"]) if active else {}
        seen = digest if kind == "resume" else library.content_hash(prompts.format_entries(entries, letter=True))
        stale = modified or (report and _stale(report, job, seen))
        if kind == "cover_letter" and report:
            stale = stale or report["context_hash"] != library.content_hash(db.dumps(documents.letter_context(app)))
        state[kind] = {"history": history, "current": active, "report": report, "modified": modified,
                       "stale": bool(stale), "approved": active and active["approved_at"] and not modified,
                       "suggestions": suggestions(report)}
    old = state["cover_letter"]
    if old["current"] and (not state["resume"]["approved"] or
                           old["current"]["resume_id"] != state["resume"]["current"]["id"]):
        old["approved"] = False
    state["review_tasks"] = [tasks.latest_for("application", app["id"], k)
                             for k in ("review_resume", "revise_resume", "review_letter")]
    return state
