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


def shown(app_id):
    """The review on the resume's page, and whether it is from before the user's last edits. A text that the user edited keeps
    the review of the text before, so they can work through its points one by one."""
    for n, version in enumerate(v for v in versions.history(app_id, "resume") if v["publication"] == "published"):
        report = latest(version["id"])
        if report or version["label"] != versions.EDITED:
            return report, bool(report and n)
    return {}, False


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


def points(report):
    """The suggestions and issues of a resume's review, without the discarded ones. In older reviews a suggestion is only a text."""
    check = report.get("verification", {})
    tips = [tip if isinstance(tip, dict) else {"text": tip} for tip in (*report.get("suggestions", []), *check.get("opportunities", []))]
    rows = [{"n": n, "part": "", **row} for n, row in enumerate([*tips, *check.get("issues", [])])]
    return [row for row in rows if row["n"] not in report.get("discarded", [])]


def discard(app_id, review_id, n):
    """Take one point off this review. The next review doesn't know about it."""
    report, _ = shown(app_id)
    if str(report.pop("review_id", "")) != review_id:
        raise ValueError("There is a newer review. Reload the page to see it.")
    report["discarded"] = sorted({*report.get("discarded", []), int(n)})
    db.execute("UPDATE reviews SET report=? WHERE id=?", (db.dumps(report), review_id))


SECTIONS = ("summary", "skills", "projects", "experience", "education")


def place(part, content):
    """Where a point goes on the resume's page: a section, or one project or job such as "projects-0". "" is above the editor,
    also for a name that isn't in the resume."""
    said = scoring.normalize(resume_doc.plain(part))
    if said in SECTIONS:
        return said
    hits = {}
    for section, fields in (("projects", ("name",)), ("experience", ("title", "company"))):
        for n, item in enumerate(content.get(section, [])):
            names = [scoring.normalize(resume_doc.plain(item[field])) for field in fields]
            hits[f"{section}-{n}"] = sum(resume_doc.keyword_in_text(name, said) or resume_doc.keyword_in_text(said, name) for name in names)
    best = max(hits.values(), default=0)
    found = [key for key, count in hits.items() if best and count == best]
    if len(found) == 1:
        return found[0]
    sections = {key.partition("-")[0] for key in found} or {s for s in SECTIONS if resume_doc.keyword_in_text(s, said)}
    return sections.pop() if len(sections) == 1 else ""


def _placed(report, content, stale, earlier):
    """The points for the page. The AI can change neither Education nor a text it wasn't told how to correct."""
    out = []
    for row in points(report):
        where = place(row["part"], content)
        pick = not stale and where != "education" and bool(row.get("text") or row.get("correction"))
        out.append({**row, "place": where, "pick": pick, "ticked": pick and "claim" in row and not earlier})
    return out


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


@tasks.register("revise_resume")
def revise_resume(task):
    """Write the ticked points and the user's note into the resume. It becomes the current draft without a review: the user
    asks for that. A note alone needs no review before it either."""
    app, job, entries = documents._context(task)
    options = db.loads(task["options"], {})
    ident = options["version"]
    if versions.capture(app["id"], "resume") != ident:
        raise ValueError("A newer draft exists. Review it before revising.")
    report, _ = shown(app["id"])
    if options["chosen"] and (not report or report["review_id"] != options["review_id"]
                              or _stale(report, job, library.content_hash(prompts.format_entries(entries)))):
        raise ValueError("The review or its inputs changed. Refresh the review and select edits again.")
    changes = options["chosen"] + ([{"user_note": options["note"]}] if options.get("note") else [])
    revision = {"draft": versions.word_text(versions.fetch(app["id"], ident, "resume")["docx"]), "changes": changes,
                "instruction": "Apply only supported selected changes. Preserve other facts and manual edits."}
    documents.write_resume(task, app, job, entries, ident, revision)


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
    report = latest(ident)
    issues = report.get("issues", []) if row["kind"] == "cover_letter" else [p for p in points(report) if "claim" in p]
    return row, diff, {**report, "issues": issues} if report else {}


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
        report, earlier = shown(app["id"]) if kind == "resume" else (latest(active["id"]) if active else {}, False)
        seen = digest if kind == "resume" else library.content_hash(prompts.format_entries(entries, letter=True))
        stale = modified or (report and _stale(report, job, seen))
        if kind == "cover_letter" and report:
            stale = stale or report["context_hash"] != library.content_hash(db.dumps(documents.letter_context(app)))
        report = library.with_names(report, names)
        state[kind] = {"history": history, "current": active, "report": report, "modified": modified, "files": files,
                       "inspection": inspection(app, versions.fetch(app["id"], active["id"])) if report else None,
                       "stale": bool(stale), "approved": active and active["approved_at"] and not modified,
                       "earlier": earlier,
                       "points": _placed(report, doc["content_data"], stale, earlier) if kind == "resume" and report and not modified else []}
    revision = state["review_tasks"][1]
    if revision and revision["status"] == "done":
        state["last_note"] = {"task": revision["id"], "text": db.loads(revision["options"], {}).get("note", "")}
    old = state["cover_letter"]
    if old["current"] and (not state["resume"]["approved"] or
                           old["current"]["resume_id"] != state["resume"]["current"]["id"]):
        old["approved"] = False
    active = state["resume"]["current"]
    state["shorten_task"] = _shorten_task(app["id"], resume, active)
    if active and active["label"] in (versions.SHORTENED, versions.REVISED):
        state["ai_changed"] = {"word": "shortened" if active["label"] == versions.SHORTENED else "revised",
                               "before": next(v["id"] for v in state["resume"]["history"]
                                              if v["publication"] == "published" and v["id"] < active["id"])}
    state["before_applied"] = _before_applied(state, {"resume": resume, "cover_letter": cover})
    return state
