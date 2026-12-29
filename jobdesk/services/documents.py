"""Tailored resume and cover letter for an application: AI drafting, fact checks, and export to Word and PDF."""

from __future__ import annotations

import logging
import re
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from .. import config, db, tasks
from ..ai import prompts, schemas
from . import applications, jobs, library, resume_doc, scoring, versions

# -------------------------------------------------------------- template

log = logging.getLogger("jobdesk.documents")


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
        doc["notes_list"] = note_points(doc["notes"])
    return doc


NOTE_MARK = re.compile(r"(?:^|(?<=\s))\(?(\d{1,2})([.)])\s+")


def note_points(notes: str) -> list[str]:
    """The AI's notes as separate points, without its own marks: "1) … 2) …" in one paragraph, or a mark on each line."""
    points, last = [], 0
    for line in map(str.strip, notes.splitlines()):
        cuts = []
        for mark in NOTE_MARK.finditer(line):
            # A number inside a sentence is not a mark: "The team size is 2. …" or "entries (1 and 2) …".
            before = line[:mark.start()].rstrip(" \"'”’)")
            if int(mark[1]) == len(cuts) + 1 and (not before or before[-1] in ".:;,!?") and (not cuts or mark[2] == cuts[0][2]):
                cuts.append(mark)
        if len(cuts) > 1:
            last = len(cuts)
            ends = [mark.start() for mark in cuts] + [len(line)]
            points += [line[:ends[0]], *(line[mark.end():end] for mark, end in zip(cuts, ends[1:]))]
        elif (own := NOTE_MARK.match(line)) and int(own[1]) in (1, last + 1):
            last = int(own[1])
            points.append(line[own.end():])
        else:
            points.append(re.sub(r"^[-*•]\s+", "", line))
    return [p.strip() for p in points if p.strip()]


def _save(app_id, kind, content, notes, warnings, label, resume_id=None, expected=None):
    return versions.publish(applications.get(app_id), kind, content, notes, warnings, _render(kind, content), label,
                            resume_id, expected)


def _render(kind: str, content: dict[str, Any]) -> bytes:
    """The text in the user's own Word layout. This doesn't open Word."""
    template = ensure_template()
    with tempfile.TemporaryDirectory() as tmp:
        docx = Path(tmp) / "draft.docx"
        if kind == "resume":
            resume_doc.render(template, content, docx)
        else:
            name = (resume_doc.header_lines(template) or [""])[0]
            resume_doc.render_cover_letter(template, content, name, date.today().strftime("%B %-d, %Y"), docx)
        return docx.read_bytes()


def preview(app_id: int, kind: str) -> list[dict[str, Any]] | None:
    """The current text for the page, or None when its Word file can't be read. That must not take the page away."""
    doc = get(app_id, kind)
    try:
        return resume_doc.preview(versions.word_now(doc))
    except Exception:  # noqa: BLE001 - the page says it, with what to do
        log.exception("No preview for the %s of application %s", kind, app_id)
        return None


def export_pdf(app: dict[str, Any], kind: str) -> int:
    """Let Word make the PDF of the current text, and return its number of pages."""
    ident = versions.capture(app["id"], kind)
    row = versions.fetch(app["id"], ident, kind)
    # Word sees a temporary subfolder within the previously granted applications folder.
    folder = applications.folder_for(app)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=folder, prefix=".render-") as tmp:
            docx = Path(tmp) / (versions.NAMES[kind] + ".docx")
            docx.write_bytes(row["docx"])
            pdf = docx.with_suffix(".pdf")
            resume_doc.to_pdf(docx, pdf)
            pages = resume_doc.page_count(pdf)
            versions.write_pdf(app["id"], kind, ident, pdf.read_bytes(), pages)
    except Exception as exc:
        db.execute("UPDATE documents SET pdf_error=? WHERE application_id=? AND kind=?", (str(exc), app["id"], kind))
        raise
    return pages


def _library_text(entries: list[dict[str, Any]]) -> str:
    return prompts.format_entries(entries).lower()


def _present(value: str, hay: str) -> bool:
    words = [w for w in re.split(r"[^a-z0-9+#.]+", value.lower()) if len(w) > 1]
    return all(w in hay for w in words) if words else True


def fact_warnings(content: dict[str, Any], entries: list[dict[str, Any]]) -> list[str]:
    """Flag text that doesn't appear in the library, and bullets under the wrong section, so I can check them before
    sending."""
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
    known = {e["id"]: e for e in entries}
    cited = {resume_doc.plain(c["bullet"]): [known[i] for i in c["entries"] if i in known] for c in content.get("citations", [])}
    for section, place in (("experience", "Experience"), ("projects", "Projects")):
        for bullet in (resume_doc.plain(b) for item in content.get(section, []) for b in item["bullets"]):
            sources = cited.get(bullet, [])
            if sources and all(e["section"] != section for e in sources):
                names = ", ".join(f"{e['title']} ({e['type_name']})" for e in sources)
                warnings.append(f"\"{bullet}\" is under {place}, but it comes from {names}. Check that it is in the right place.")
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


def preferences(app):
    return db.loads(app.get("preferences"), {})


def layout(app, entries):
    prefs = preferences(app)
    fmt = db.loads(db.get_setting("resume_layout"), {}) | prefs.get("layout", {})
    selected = prefs.get("courses", [])
    fmt["courses"] = [e["title"] for e in entries if str(e["id"]) in selected and e["section"] == "coursework"]
    return fmt


def letter_context(app):
    prefs = preferences(app)
    return {"motivation": prefs.get("motivation", ""), "company": prefs.get("company", {}),
            "notes": library.selected_notes(prefs.get("notes", []))}


def _prepare(data, entries, job):
    content = _clean_resume(data)
    fmt = job["layout"]
    content["layout"] = fmt
    if fmt.get("summary") == "off":
        content["summary"] = ""
    if fmt.get("limit"):
        content["projects"] = content["projects"][:fmt["limit"]]
    for project in content["projects"]:
        for entry in entries:
            if entry["section"] == "projects" and entry["title"].casefold() == project["name"].casefold():
                if entry["link"].get("public") and fmt.get("links") == "on":
                    project["link"] = entry["link"]["value"]
                break
    bullets = {resume_doc.plain(b) for section in ("projects", "experience") for row in content[section]
               for b in row["bullets"]}
    content["citations"] = [scoring.valid_sources(c, entries, job["requirements_list"])
                            for c in data.get("citations", []) if resume_doc.plain(c["bullet"]) in bullets]
    content["used_entry_ids"] = [e["id"] for e in entries if e["id"] in data.get("used_entry_ids", [])]
    content["evidence_hash"] = library.content_hash(prompts.format_entries(entries))
    return content


def _keep_courses_and_links(content: dict[str, Any], old: dict[str, Any], selected: list[str]) -> set[int]:
    """The coursework line and the links are made from the library. Where an entry isn't in the library any more, keep what
    the resume had. Returns the entries that are there."""
    everything = library.list_entries()
    there = {e["id"] for e in everything}
    if not {str(ident) for ident in there}.issuperset(selected):
        content["layout"]["courses"] = old.get("layout", {}).get("courses", [])
    linked = {e["title"].casefold() for e in everything if e["section"] == "projects" and e["link"].get("value")}
    links = {p["name"].casefold(): p["link"] for p in old.get("projects", []) if p.get("link")}
    for project in content["projects"]:
        name = project["name"].casefold()
        if content["layout"].get("links") == "on" and name in links and name not in linked:
            project["link"] = links[name]
    return there


def _keep_what_is_gone(content: dict[str, Any], old: dict[str, Any], selected: list[str]) -> None:
    """The same for an edit, with the citations, so it changes only what the user typed."""
    there = _keep_courses_and_links(content, old, selected)
    bullets = {c["bullet"] for c in content["citations"]}
    before = [c for c in old.get("citations", []) if c["bullet"] in bullets]  # the same rows in the same order
    for cite, was in zip(content["citations"], before, strict=True):
        if not there.issuperset(was["entries"]):
            cite.update(entries=was["entries"], achievements=was["achievements"])
    content["used_entry_ids"] = [i for i in old.get("used_entry_ids", []) if i in content["used_entry_ids"] or i not in there]


def queue_resume(app_id: int) -> int:
    return tasks.enqueue("tailor_resume", "Tailor resume", "application", app_id,
                         options={"expected": versions.capture(app_id, "resume") or 0})


def _long_resume(app_id: int) -> tuple[int, int]:
    """The current version and its number of pages, if there is something to shorten."""
    ident = versions.capture(app_id, "resume")
    doc = get(app_id, "resume")
    if not doc or not doc["pdf_path"] or not doc["page_count"]:
        raise ValueError("The text changed. Export the PDF first, so the AI knows how long it is.")
    if doc["page_count"] == 1:
        raise ValueError("The resume fits on one page, so there is nothing to shorten.")
    if doc["content_data"].get("external"):
        raise ValueError("This version was edited in Word. Shorten it there, then export the PDF again.")
    return ident, doc["page_count"]


def queue_shorten(app_id: int) -> int:
    _long_resume(app_id)
    return tasks.enqueue("shorten_resume", "Shorten resume", "application", app_id)


def queue_cover_letter(app_id: int) -> int:
    resume = versions.approved_resume(app_id)
    return tasks.enqueue("cover_letter", "Write cover letter", "application", app_id,
                         options={"resume": resume["id"], "expected": versions.capture(app_id, "cover_letter") or 0})


def save_resume_edits(app_id: int, content: dict[str, Any]) -> None:
    app = applications.get(app_id)
    if app is None:
        raise ValueError("Application not found")
    previous = get(app_id, "resume")
    expected = versions.capture(app_id, "resume")
    old = previous["content_data"] if previous else {}
    entries = library.confirmed_entries()
    job = jobs.get(app["job_id"])
    job["layout"] = layout(app, entries)
    content = _prepare({**old, **content}, entries, job)
    _keep_what_is_gone(content, old, preferences(app).get("courses", []))
    _save(app_id, "resume", content, previous["notes"] if previous else "", fact_warnings(content, entries), "Manual edit",
          expected=expected)


def save_cover_edits(app_id: int, letter: dict[str, Any]) -> None:
    if applications.get(app_id) is None:
        raise ValueError("Application not found")
    expected = versions.capture(app_id, "cover_letter")
    current = versions.current(app_id, "cover_letter")
    _save(app_id, "cover_letter", letter, "", [], "Manual edit", current and current["resume_id"], expected)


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


@tasks.register("tailor_resume")
def _tailor_resume(task: dict[str, Any]) -> None:
    app, job, entries = _context(task)
    write_resume(task, app, job, entries, db.loads(task.get("options"), {}).get("expected"))


def _writing_brief(app, job, entries):
    """Add the layout and the content plan to the job, and return the length budget."""
    ensure_template()
    job["layout"] = layout(app, entries)
    match = job["match_data"] or {}
    if (match.get("evidence_hash") == library.content_hash(prompts.format_entries(entries))
            and match.get("posting_hash") == library.content_hash(prompts._job_block(job))):
        job["plan"] = [scoring.valid_sources(p, entries, job["requirements_list"]) for p in match.get("plan", [])]
    else:
        job["plan"] = []
    return db.loads(db.get_setting("resume_budget"), None) or {"words": 420, "bullets": 12, "skill_lines": 4}


def _draft_warnings(content, entries):
    warnings = fact_warnings(content, entries)
    if content["summary"] and len(content["summary"].split()) >= 50:
        warnings.append("The summary is 50 words or longer. Consider tightening it.")
    cited = {resume_doc.plain(c["bullet"]) for c in content["citations"] if c["entries"]}
    if any(resume_doc.plain(b) not in cited for key in ("projects", "experience")
           for item in content[key] for b in item["bullets"]):
        warnings.append("Some bullets lack a confirmed source. Check their evidence before approving.")
    if content["evidence_hash"] != library.content_hash(prompts.format_entries(library.confirmed_entries())):
        raise ValueError("Confirmed evidence changed during writing. Generate again with current sources.")
    return warnings


def write_resume(task, app, job, entries, expected, revision=None):
    budget = _writing_brief(app, job, entries)
    if revision:
        job["revision"] = revision
    tasks.set_progress(task["id"], "Writing the tailored resume…")
    data = tasks.ai_call(task, prompts.tailor_resume(job, entries, budget),
                         schemas.RESUME, call_kind="tailor_resume")
    notes = data.get("notes", "")
    content = _prepare(data, entries, job)
    warnings = _draft_warnings(content, entries)
    if revision:
        return versions.stage_revision(task, content, notes, warnings, _render("resume", content))
    return _save(app["id"], "resume", content, notes, warnings, "AI draft", expected=expected)


@tasks.register("shorten_resume")
def _shorten_resume(task: dict[str, Any]) -> None:
    app, job, entries = _context(task)
    ident, pages = _long_resume(app["id"])  # the text of now: it can be another one than when the user clicked
    source = versions.fetch(app["id"], ident, "resume")
    old, notes = db.loads(source["content"], {}), source["notes"]
    budget = _writing_brief(app, job, entries)
    tasks.set_progress(task["id"], "Shortening the resume…")
    data = tasks.ai_call(task, prompts.shorten_resume(old, pages, budget, job),
                         schemas.RESUME, call_kind="tailor_resume")
    content = _prepare(data, entries, job)
    _keep_courses_and_links(content, old, preferences(app).get("courses", []))
    notes += "\n" + data.get("notes", "")
    prior, remaining = ({r for cite in c.get("citations", []) for r in cite["requirements"]} for c in (old, content))
    for req in job["requirements_list"]:
        if req["id"] in prior - remaining and req["importance"] != "preferred":
            notes += "\nCheck coverage after shortening: " + req["text"]
    _save(app["id"], "resume", content, notes, _draft_warnings(content, entries), versions.SHORTENED, expected=ident)


@tasks.register("cover_letter")
def _cover_letter(task: dict[str, Any]) -> None:
    app, job, entries = _context(task)
    options = db.loads(task.get("options"), {})
    resume = versions.approved_resume(app["id"])
    if options.get("resume") != resume["id"]:
        raise ValueError("The approved resume changed. Start a new letter.")
    name = (resume_doc.header_lines(ensure_template()) or [""])[0]
    context = letter_context(app)
    data = tasks.ai_call(task, prompts.cover_letter(job, entries, name, db.today(),
                                                   versions.word_text(resume["docx"]), context), schemas.COVER_LETTER)
    letter = {"greeting": data["greeting"].strip(), "paragraphs": [p.strip() for p in data["paragraphs"] if p.strip()],
              "closing": data["closing"].strip()}
    if versions.approved_resume(app["id"])["id"] != resume["id"] or context != letter_context(applications.get(app["id"])):
        raise ValueError("The approved resume or writing context changed during drafting. Generate again.")
    _save(app["id"], "cover_letter", letter, "", [], "AI draft", resume["id"], options["expected"])
