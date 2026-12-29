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
    try:
        extracted, pages = versions.pdf_text(pdf)
    except Exception:
        extracted, pages = "", 0
    checks = {}
    if pdf:
        plain = scoring.normalize(extracted)
        checks["Selectable PDF text"] = "Pass" if plain and "\ufffd" not in plain else "Review"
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
    if pdf:
        checks["Word content in PDF"] = ("Review" if missing else "Pass") if extracted else "Unavailable"
        checks["Reading order"] = ("Review" if missing or positions != sorted(positions) else "Pass") if extracted else "Unavailable"
    columns = doc.element.xpath("//w:cols")
    checks["Simple layout"] = "Review" if doc.tables or any(c.get(qn("w:num"), "1") != "1" for c in columns) else "Pass"
    normal = resume_doc.normal_style(doc)
    sizes = [resume_doc.font_values(r, p, normal, "size")["size"] for p in paragraphs for r in p.runs if r.text.strip()]
    checks["10 pt or larger"] = ("Review" if any(s and s.pt < 10 for s in sizes)
                                  else "Pass" if sizes and all(sizes) else "Unavailable")
    return {"text": extracted or versions.word_text(word), "checks": checks, "pdf": bool(pdf),
            "missing": missing if extracted else [], "terms": terms}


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
    tasks.set_progress(task["id"], "Reviewing your base resume against the posting…")
    report = _rate(task, job, versions.word_text(original))
    report.update(fingerprint=fingerprint, cache_key=key)
    db.execute("INSERT INTO baseline_reviews(job_id,cache_key,report) VALUES (?,?,?) "
               "ON CONFLICT(job_id) DO UPDATE SET cache_key=excluded.cache_key, report=excluded.report",
               (job["id"], key, db.dumps(report)))
    return report


def _review(task, job, entries, version):
    text = versions.word_text(version["docx"])  # like the base resume, so the two scores compare the same thing
    if not text.strip():
        raise ValueError("No readable text. Check your document before reviewing.")
    baseline = _baseline(task, job)
    tasks.set_progress(task["id"], "Reviewing this resume against the posting…")
    report = _rate(task, job, text)
    report["baseline"] = baseline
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
    report["verification"] = tasks.ai_call(task, prompts.verify_resume(text, entries, citations),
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
    text = versions.word_text(version["docx"])
    context = documents.letter_context(app)
    prompt = prompts.review_letter(job, text, versions.word_text(resume["docx"]), context, entries)
    report = tasks.ai_call(task, prompt, schemas.LETTER_REVIEW)
    scoring.score(report, [], text, "letter")
    report.update(resume_id=resume["id"], context_hash=library.content_hash(db.dumps(context)))
    db.execute("UPDATE versions SET approved_at=NULL WHERE id=?", (version["id"],))
    _save(version["id"], report, entries, job, letter=True)


def inspection(app, version):
    """The checks of a version's own files. They cost no AI, and they change when the user exports the PDF."""
    return inspect_files(version["docx"], version["pdf"], app["keywords_list"] if version["kind"] == "resume" else [])


def comparison(app_id, ident, other):
    row = versions.fetch(app_id, ident)
    first = versions.fetch(app_id, other, row["kind"]) if other else None
    before = versions.word_text(first["docx"]) if first else ""
    after = versions.word_text(row["docx"])
    diff = list(difflib.ndiff(before.splitlines(), after.splitlines()))
    return row, diff, latest(ident)


def _before_applied(state, docs):
    """What the user may have forgotten, asked before the status becomes Applied."""
    out = []
    for kind, name in (("resume", "resume"), ("cover_letter", "cover letter")):
        if not docs[kind]:
            continue
        mine = state[kind]
        if not mine["approved"] or (kind == "cover_letter" and mine["stale"]):
            out.append(f"The {name} isn't approved, or it needs another review.")
        if not mine["files"]:
            out.append(f"The {name} was never exported.")
        out += [f"{f['name']} doesn't have your Word edit." if f["state"] == "no edit" else
                f"{f['name']} isn't an export of your latest text."
                for f in mine["files"] if f["state"] not in ("current", "edited")]
    return out


def _shorten_task(app_id, resume, active):
    """The task to show: while it works, and when it failed, until the user saves another text or the new PDF shows that
    the AI has nothing to shorten."""
    task = tasks.latest_for("application", app_id, "shorten_resume")
    if not task or not active:
        return None
    over = resume["pdf_path"] and (resume["page_count"] == 1 or resume["content_data"].get("external"))
    failed = task["status"] == "error" and task["updated_at"] >= active["created_at"] and not over
    return task if task["status"] in tasks.ACTIVE or failed else None


def workspace(app, resume, cover):
    entries = library.confirmed_entries()
    job = jobs.get(app["job_id"])
    prefs = documents.preferences(app)
    state = {"prefs": prefs, "layout": documents.layout(app, entries),
             "courses": [e for e in entries if e["section"] == "coursework"],
             "notes": [n for n in library.personal_notes() if n["sharing"] != "private"],
             "requirements": job["requirements_list"], "unmatched": job["unmatched"]}
    # Before the reports: a review that ends in between then still shows as working, and the page loads its result.
    state["review_tasks"] = [tasks.latest_for("application", app["id"], k)
                             for k in ("review_resume", "revise_resume", "review_letter")]
    digest = library.content_hash(prompts.format_entries(entries))
    names = state["achievements"] = library.achievement_names()
    match = job["match_data"] or {}
    state["outdated_plan"] = (match.get("evidence_hash") != digest
                              or match.get("posting_hash") != library.content_hash(prompts._job_block(job)))
    for kind, doc in (("resume", resume), ("cover_letter", cover)):
        history = versions.history(app["id"], kind)
        active = next((v for v in history if v["publication"] == "published"), None)
        files = versions.files(doc, active) if doc else []
        modified = any(f["state"] == "edited" for f in files)
        report = latest(active["id"]) if active else {}
        seen = digest if kind == "resume" else library.content_hash(prompts.format_entries(entries, letter=True))
        stale = modified or (report and _stale(report, job, seen))
        if kind == "cover_letter" and report:
            stale = stale or report["context_hash"] != library.content_hash(db.dumps(documents.letter_context(app)))
        report = library.with_names(report, names)
        edits = suggestions(report)
        state[kind] = {"history": history, "current": active, "report": report, "modified": modified, "files": files,
                       "inspection": inspection(app, versions.fetch(app["id"], active["id"])) if report else None,
                       "stale": bool(stale), "approved": active and active["approved_at"] and not modified,
                       "suggestions": edits,
                       "first_fix": len(edits) - len(report.get("verification", {}).get("issues", []))}
    old = state["cover_letter"]
    if old["current"] and (not state["resume"]["approved"] or
                           old["current"]["resume_id"] != state["resume"]["current"]["id"]):
        old["approved"] = False
    active = state["resume"]["current"]
    state["shorten_task"] = _shorten_task(app["id"], resume, active)
    if active and active["label"] == versions.SHORTENED:
        state["shortened_from"] = next(v["id"] for v in state["resume"]["history"]
                                       if v["publication"] == "published" and v["id"] < active["id"])
    state["before_applied"] = _before_applied(state, {"resume": resume, "cover_letter": cover})
    shown = versions.numbers(app["id"])
    for task in filter(None, state["review_tasks"]):
        task["progress"] = versions.with_numbers(task["progress"], shown)
    return state
