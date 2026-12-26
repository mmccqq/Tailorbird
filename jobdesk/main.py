"""FastAPI app: server-rendered pages plus a small JSON API for task progress."""

from __future__ import annotations

import logging
import os
import subprocess
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config, db, tasks, workflows
from .ai import engine as ai_engine
from .ai import prompts
from .services import (ai_check, applications, courses, documents, entry_form, interview, jobs, lark, library, projects,
                       resume_doc, reviews, versions)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "testserver"}
# The Chrome extension may only call these. Websites can't (their Origin is refused).
EXTENSION_PATHS = {"/api/jobs"}
EXTENSION_DIR = config.PACKAGE_DIR.parent / "chrome-extension"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    if os.environ.get("JOBDESK_NO_WORKERS") != "1":
        tasks.start_workers()
        try:
            library.import_base_resume()
        except Exception:  # noqa: BLE001 - shown on the Library page instead
            logging.getLogger("jobdesk").exception("Base resume import failed")
    yield
    projects.stop_chooser()


class CheckedStaticFiles(StaticFiles):
    """The browser asks before it reuses a saved copy, so a normal refresh gets the new CSS and JS after an
    update. An unchanged file costs only a 304 answer."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = FastAPI(title="Tailorbird", lifespan=lifespan)
app.mount("/static", CheckedStaticFiles(directory=config.PACKAGE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(config.PACKAGE_DIR / "templates"))


@app.middleware("http")
async def local_only(request: Request, call_next: Any) -> Any:
    """Only answer requests addressed to this Mac, and refuse form posts from other websites."""
    host = (request.headers.get("host") or "").split(":")[0]
    if host not in ALLOWED_HOSTS:
        return PlainTextResponse("Tailorbird only accepts requests from this computer.", status_code=403)
    if request.method == "POST":
        origin = request.headers.get("origin") or request.headers.get("referer") or ""
        parts = urlsplit(origin)
        from_extension = parts.scheme == "chrome-extension" and request.url.path in EXTENSION_PATHS
        if origin and parts.hostname not in ALLOWED_HOSTS and not from_extension:
            return PlainTextResponse("Cross-site request refused.", status_code=403)
    return await call_next(request)


# ------------------------------------------------------------------ helpers


def page(request: Request, name: str, **ctx: Any) -> Any:
    ctx.setdefault("msg", request.query_params.get("msg", ""))
    ctx.setdefault("err", request.query_params.get("err", ""))
    ctx["request"] = request
    ctx["active_tasks"] = tasks.active_all()
    return templates.TemplateResponse(request, name, ctx)


def go(url: str, msg: str = "", err: str = "") -> RedirectResponse:
    if msg or err:
        sep = "&" if "?" in url else "?"
        anchor = ""
        if "#" in url:
            url, anchor = url.split("#", 1)
            anchor = "#" + anchor
        url = f"{url}{sep}{'msg=' + quote(msg) if msg else 'err=' + quote(err)}{anchor}"
    return RedirectResponse(url, status_code=303)


async def form(request: Request) -> dict[str, str]:
    data = await request.form()
    return {k: str(v) for k, v in data.items()}


def fmt_date(value: str | None) -> str:
    if not value:
        return ""
    try:
        return date.fromisoformat(value[:10]).strftime("%b %-d, %Y")
    except ValueError:
        return value


def days_until(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return (date.fromisoformat(value[:10]) - date.today()).days
    except ValueError:
        return None


templates.env.filters["fdate"] = fmt_date
templates.env.filters["achievement_text"] = library.achievement_text
templates.env.globals["days_until"] = days_until
templates.env.globals["STATUSES"] = applications.STATUSES
templates.env.globals["copy_label"] = config.COPY_LABEL


# --------------------------------------------------------------- dashboard


@app.get("/")
def dashboard(request: Request) -> Any:
    apps = applications.list_all()
    soon = date.today() + timedelta(days=14)
    upcoming = [
        a for a in apps
        if a["status"] == "Saved" and a["deadline"] and date.fromisoformat(a["deadline"]) <= soon
    ]
    checks = setup_checks()
    return page(
        request,
        "dashboard.html",
        nav="dashboard",
        counts=applications.counts(),
        total=len(apps),
        upcoming=upcoming,
        open_jobs=[j for j in jobs.list_open() if j["stage"] != "skipped"],
        lib=library.stats(),
        checks=checks,
        recent=db.query("SELECT * FROM tasks ORDER BY id DESC LIMIT 6"),
    )


def setup_checks() -> list[dict[str, Any]]:
    try:
        claude = ai_engine.find_claude(db.get_setting("claude_path"))
        claude_ok, claude_detail = True, claude
    except ai_engine.AIError as exc:
        claude_ok, claude_detail = False, str(exc)
    tmpl = documents.template_status()
    lib = library.stats()
    test = ai_check.last()
    if test is None:
        test_ok, test_detail = False, "Not tested yet: Settings → Test AI connection"
    elif test["status"] == "done":
        test_ok, test_detail = True, test["progress"]
    elif test["status"] == "error":
        test_ok, test_detail = False, test["error"]
    else:
        test_ok, test_detail = False, "Testing now…"
    return [
        {"label": "Claude Code CLI found", "ok": claude_ok, "detail": claude_detail, "link": "/settings#ai"},
        {"label": "AI connection works", "ok": test_ok, "detail": test_detail, "link": "/settings#ai"},
        {"label": "Base resume found", "ok": tmpl["base_exists"], "detail": tmpl["base"], "link": "/settings"},
        {"label": "Library has confirmed entries", "ok": lib["confirmed"] > 0,
         "detail": f"{lib['confirmed']} of {lib['total']} confirmed", "link": "/library"},
        {"label": "Resume template built", "ok": tmpl["exists"], "detail": "Built from the base resume on first use",
         "link": "/settings"},
        {"label": "Microsoft Word (for PDF export)", "ok": resume_doc.word_available(), "detail": "", "link": "/settings"},
        {"label": "Lark Wiki connected", "ok": lark.is_configured(), "detail": "Optional until you add your wiki",
         "link": "/settings"},
    ]


# ------------------------------------------------------------------ library


def _pending(docs: list[dict[str, Any]]) -> set[int]:
    """Entries that a re-import wants to change."""
    return {p["entry_id"] for d in docs for p in d["proposals"] if p["entry_id"]}


@app.get("/library")
def library_page(request: Request) -> Any:
    projects.warm_chooser()  # so "Choose folder…" opens at once
    docs = library.list_docs()
    return page(
        request,
        "library.html",
        nav="library",
        docs=docs,
        entries=library.list_entries(),
        pending=_pending(docs),
        stats=library.stats(),
        profile=library.profile(),
        personal=library.personal_notes(),
        profile_task=tasks.latest_for("profile", 0),
        lark_ready=lark.is_configured(),
        lark_task=tasks.latest_for("lark", 0),
    )


@app.get("/library/docs/{doc_id}")
def source_page(request: Request, doc_id: int) -> Any:
    doc = library.doc_details(doc_id)
    if doc is None:
        raise HTTPException(404)
    return page(request, "source.html", nav="library", d=doc, entries=library.list_entries(doc_id), pending=_pending([doc]))


@app.get("/library/profile")
def profile_page(request: Request) -> Any:
    return page(
        request,
        "profile.html",
        nav="library",
        profile=library.profile(),
        personal=library.personal_notes(),
        profile_task=tasks.latest_for("profile", 0),
        stats=library.stats(),
    )


@app.post("/library/sync")
def library_sync() -> Any:
    parts = []
    if library.import_base_resume() is not None:
        parts.append("base resume checked")
    queued = projects.check_all()
    parts.append(f"{queued} project folder(s) changed")
    if lark.is_configured():
        tasks.enqueue("lark_sync", "Sync Lark Wiki", "lark", 0)
        parts.append("Lark sync started")
    else:
        parts.append("Lark isn't set up yet (Settings)")
    return go("/library", msg="Sync: " + ", ".join(parts) + ".")


@app.post("/library/lark-sync")
def lark_sync() -> Any:
    if not lark.is_configured():
        return go("/settings#lark", err="Add your Lark app details first.")
    tasks.enqueue("lark_sync", "Sync Lark Wiki", "lark", 0)
    return go("/library", msg="Lark sync started.")


@app.post("/library/choose-folder")
def choose_folder() -> Any:
    """Open the macOS folder chooser for the Add a source box (blocks until the user picks or cancels)."""
    try:
        return JSONResponse({"path": projects.choose_folder()})
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)})


@app.post("/library/projects")
async def add_project(request: Request) -> Any:
    data = await form(request)
    if data.get("kind") == "course":  # no AI read until the course setup is saved
        return go("/library/course-setup?path=" + quote(data.get("path", "").strip()))
    try:
        projects.add_folder(data.get("path", ""))
    except ValueError as exc:
        return go("/library", err=str(exc))
    return go("/library", msg="Project folder added. The AI is reading it now.")


def _setup_page(request: Request, folder: Path, doc: dict[str, Any] | None, values: dict[str, str] | None = None,
                ticked: list[str] | None = None, err: str = "") -> Any:
    tree = courses.subfolders(folder)
    setup = library.setup_of(doc) if doc else {}
    if values is None:
        values = {"name": setup.get("name") or folder.name, "school": setup.get("school") or courses.last_school(),
                  "term": setup.get("term", "")}
    if ticked is None:  # a saved setup, or else the folders that hold a tailorbird.md
        ticked = setup.get("projects") if setup else [
            row["path"] for top in tree for row in [top, *top["children"]] if row["marker"]]
    return page(request, "course_setup.html", nav="library", folder=folder, doc=doc, values=values,
                ticked=set(ticked), tree=tree, busy=bool(doc and tasks.active_for("source_doc", doc["id"])),
                err=err)


async def _save_course(request: Request, folder: Path, doc: dict[str, Any] | None) -> Any:
    raw = await request.form()
    data = {k: str(v) for k, v in raw.items()}
    ticked = [str(t) for t in raw.getlist("projects")]
    try:
        setup = courses.parse_setup(folder, data, ticked)
        if doc is None:
            doc = library.get_doc(projects.add_folder(str(folder), read=False))
        courses.save_setup(doc["id"], setup)
    except ValueError as exc:
        return _setup_page(request, folder, doc, data, ticked, str(exc))
    count = len(setup["projects"])
    reads = f"{count} project{'' if count == 1 else 's'}, then the course" if count else "the course"
    return go(f"/library/docs/{doc['id']}", msg=f"Course saved. The AI is reading {reads}. "
              "The new entries will wait here for your review.")


def _course_folder(path: str) -> Path | None:
    folder = Path(path.strip()).expanduser()
    return folder.resolve() if path.strip() and folder.is_dir() else None


@app.get("/library/course-setup")
def new_course_page(request: Request, path: str = "") -> Any:
    folder = _course_folder(path)
    if folder is None:
        return go("/library#add", err=f"Folder not found: {path}. Check the path and try again.")
    known = db.one("SELECT id FROM source_docs WHERE ref = ?", (str(folder),))
    if known:
        return go(f"/library/docs/{known['id']}/setup")
    return _setup_page(request, folder, None)


@app.post("/library/course-setup")
async def new_course(request: Request) -> Any:
    path = str((await request.form()).get("path", ""))
    folder = _course_folder(path)
    if folder is None:
        return go("/library#add", err=f"Folder not found: {path}. Check the path and try again.")
    known = db.one("SELECT * FROM source_docs WHERE ref = ?", (str(folder),))
    return await _save_course(request, folder, known)


@app.get("/library/docs/{doc_id}/setup")
def course_setup_page(request: Request, doc_id: int) -> Any:
    doc = library.get_doc(doc_id)
    if doc is None or doc["kind"] != "project":
        raise HTTPException(404)
    folder = _course_folder(doc["ref"])
    if folder is None:
        return go(f"/library/docs/{doc_id}", err=f"Folder not found: {doc['ref']}. Was it moved or renamed?")
    return _setup_page(request, folder, doc)


@app.post("/library/docs/{doc_id}/setup")
async def save_course_setup(request: Request, doc_id: int) -> Any:
    doc = library.get_doc(doc_id)
    if doc is None or doc["kind"] != "project":
        raise HTTPException(404)
    folder = _course_folder(doc["ref"])
    if folder is None:
        return go(f"/library/docs/{doc_id}", err=f"Folder not found: {doc['ref']}. Was it moved or renamed?")
    return await _save_course(request, folder, doc)


@app.post("/library/manual")
async def add_manual(request: Request) -> Any:
    data = await form(request)
    if len(data.get("text", "").strip()) < 20:
        return go("/library", err="Paste a bit more text.")
    library.add_manual(data.get("title", ""), data["text"])
    return go("/library", msg="Notes added. The AI is organizing them.")


@app.post("/library/docs/{doc_id}/process")
def reprocess_doc(doc_id: int) -> Any:
    doc = library.get_doc(doc_id)
    if doc is None:
        raise HTTPException(404)
    if doc["kind"] == "project":
        projects.refresh(Path(doc["ref"]), force=True)
    elif doc["kind"] == "resume":
        library.upsert_doc("resume", doc["ref"], doc["title"], library.docx_text(Path(doc["ref"])))
        library.queue_processing(doc_id)
    else:
        library.queue_processing(doc_id)
    return go(f"/library/docs/{doc_id}", msg=f"Re-reading {doc['title']}.")


@app.post("/library/docs/{doc_id}/confirm")
def confirm_doc(doc_id: int) -> Any:
    library.confirm_doc(doc_id)
    return go(f"/library/docs/{doc_id}", msg="All entries from this source are confirmed.")


@app.post("/library/docs/{doc_id}/delete")
def delete_doc(doc_id: int) -> Any:
    projects.remove_folder(doc_id)
    return go("/library", msg="Source removed. Its entries stay in your library.")


@app.post("/library/profile")
def refresh_profile() -> Any:
    library.queue_profile()
    return go("/library/profile", msg="Updating the profile summary.")


def _entry_form(request: Request, values: dict[str, Any], entry: dict[str, Any] | None = None,
                errors: dict[str, str] | None = None) -> Any:
    return page(request, "entry_form.html", nav="library", v=values, entry=entry, errors=errors or {},
                types=library.ENTRY_TYPES, seen_by=entry_form.SEEN_BY,
                err="Nothing is saved yet. Fix the parts marked in red." if errors else "")


@app.get("/library/entries/new")
def new_entry_page(request: Request) -> Any:
    return _entry_form(request, entry_form.blank())


@app.post("/library/entries")
async def create_entry(request: Request) -> Any:
    values = entry_form.from_form(await request.form())
    errors = entry_form.problems(values)
    if errors:
        return _entry_form(request, values, errors=errors)
    return go(f"/library/entries/{entry_form.save(values)}", msg="Entry saved.")


@app.get("/library/entries/{entry_id}")
def entry_page(request: Request, entry_id: int) -> Any:
    entry = library.get_entry(entry_id)
    if entry is None:
        raise HTTPException(404)
    order = [e["id"] for e in library.list_entries()]  # same order as the list page
    at = order.index(entry_id)
    # The source is extra information: an entry may have none.
    source = library.get_doc(entry["source_doc_id"]) if entry["source_doc_id"] else None
    related = []  # in a course folder: a ticked project links to its course, the course to its ticked projects
    if source and library.setup_of(source) and (entry["type"] == "course" or entry["folder"]):
        others = library.list_entries(source["id"])
        if entry["type"] == "course":
            related = [e for e in others if e["type"] != "course" and e["folder"]]
        else:
            related = [e for e in others if e["type"] == "course"]
    return page(
        request,
        "entry.html",
        nav="library",
        entry=entry,
        source=source,
        seen_by=entry_form.SEEN_BY,
        prev_id=order[at - 1] if at > 0 else None,
        next_id=order[at + 1] if at + 1 < len(order) else None,
        position=(at + 1, len(order)),
        pending=bool(source) and any(p["entry_id"] == entry_id for p in library.proposals(source["id"])),
        related=related,
    )


@app.get("/library/entries/{entry_id}/edit")
def edit_entry_page(request: Request, entry_id: int) -> Any:
    entry = library.get_entry(entry_id)
    if entry is None:
        raise HTTPException(404)
    return _entry_form(request, entry_form.from_entry(entry), entry)


@app.post("/library/entries/{entry_id}")
async def save_entry(request: Request, entry_id: int) -> Any:
    entry = library.get_entry(entry_id)
    if entry is None:
        raise HTTPException(404)
    values = entry_form.from_form(await request.form(), entry)
    errors = entry_form.problems(values)
    if errors:
        return _entry_form(request, values, entry, errors)
    if entry_form.save(values, entry_id) is None:
        raise HTTPException(404)
    return go(f"/library/entries/{entry_id}", msg="Entry saved.")


@app.post("/library/entries/{entry_id}/confirm")
async def toggle_entry(request: Request, entry_id: int) -> Any:
    data = await form(request)
    confirmed = data.get("value") == "1"
    library.set_confirmed(entry_id, confirmed)
    if library.get_entry(entry_id) is None:
        return go("/library")
    return go(f"/library/entries/{entry_id}",
              msg="Entry confirmed. The AI can use it now." if confirmed else "Entry set back to not confirmed.")


@app.post("/library/entries/{entry_id}/delete")
def delete_entry(entry_id: int) -> Any:
    library.delete_entry(entry_id)
    return go("/library", msg="Entry removed.")


# --------------------------------------------------------------------- jobs


@app.get("/jobs")
def jobs_page(request: Request) -> Any:
    return page(request, "jobs.html", nav="jobs", jobs=jobs.list_open())


@app.get("/jobs/new")
def new_job_page(request: Request) -> Any:
    return page(request, "job_new.html", nav="new", sources=jobs.SOURCES, lib=library.stats())


@app.post("/jobs")
async def create_job(request: Request) -> Any:
    data = await form(request)
    try:
        job_id = jobs.create(data.get("description", ""), data.get("url", ""), data.get("source", ""))
    except ValueError as exc:
        return page(request, "job_new.html", nav="new", sources=jobs.SOURCES, lib=library.stats(), err=str(exc), form=data)
    return go(f"/jobs/{job_id}")


def job_view(request: Request, job_id: int, editing: bool = False, problems: list[str] | None = None,
             submitted: dict[str, str] | None = None) -> Any:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404)
    if submitted:  # show what was typed, not what is saved, when the form has problems
        job.update({k: submitted.get(k, "") for k in jobs.REVIEW_FIELDS})
    app_row = db.one("SELECT id FROM applications WHERE job_id = ?", (job_id,))
    relevant = []
    if job["match_data"]:
        by_id = {e["id"]: e for e in library.list_entries()}
        relevant = [by_id[i] for i in job["match_data"].get("relevant_entry_ids", []) if i in by_id]
    task = tasks.latest_for("job", job_id)
    return page(
        request,
        "job.html",
        nav="jobs",
        job=job,
        task=task,
        task_active=bool(task and task["status"] in tasks.ACTIVE),
        duplicates=jobs.find_duplicates(job) if job["stage"] in ("review", "analyzed", "analyzing") else [],
        sources=jobs.SOURCES,
        job_types=jobs.JOB_TYPES,
        requirement_fields=jobs.requirement_fields(job, submitted),
        application_id=app_row["id"] if app_row else None,
        relevant=relevant,
        editing=editing,
        problems=problems or [],
        lib=library.stats(),
    )


@app.get("/jobs/{job_id}")
def job_page(request: Request, job_id: int) -> Any:
    return job_view(request, job_id, editing=request.query_params.get("edit") == "1")


@app.post("/jobs/{job_id}/review")
async def review_job(request: Request, job_id: int) -> Any:
    data = await form(request)
    analyze = data.get("analyze", "1") != "0"
    had_match = bool((jobs.get(job_id) or {}).get("match_data"))
    problems = jobs.save_review(job_id, data, analyze=analyze)
    if problems:
        return job_view(request, job_id, editing=True, problems=problems, submitted=data)
    if analyze or not had_match:
        return go(f"/jobs/{job_id}", msg="Details saved. Analyzing the match…")
    return go(f"/jobs/{job_id}", msg="Details saved. The match analysis is unchanged.")


@app.post("/jobs/{job_id}/track")
def track_job(job_id: int) -> Any:
    app_id = applications.create_for_job(job_id)
    return go(f"/applications/{app_id}", msg="Added to the tracker.")


@app.post("/jobs/{job_id}/{action}")
def job_action(job_id: int, action: str) -> Any:
    if action == "skip":
        jobs.skip(job_id)
        return go("/jobs", msg="Job skipped.")
    if action == "restore":
        jobs.restore(job_id)
    elif action == "reanalyze":
        jobs.reanalyze(job_id)
    elif action == "retry":
        jobs.retry_extraction(job_id)
    elif action == "delete":
        jobs.delete(job_id)
        return go("/jobs", msg="Job deleted.")
    else:
        raise HTTPException(404)
    return go(f"/jobs/{job_id}")


# ------------------------------------------------------------------ tracker


@app.get("/tracker")
def tracker_page(request: Request) -> Any:
    status = request.query_params.get("status", "")
    sort = request.query_params.get("sort", "deadline")
    return page(
        request,
        "tracker.html",
        nav="tracker",
        apps=applications.list_all(status, sort),
        status=status,
        sort=sort,
        counts=applications.counts(),
    )


@app.get("/applications/{app_id}")
def application_page(request: Request, app_id: int) -> Any:
    app_row = applications.get(app_id)
    if app_row is None:
        raise HTTPException(404)
    resume = documents.get(app_id, "resume")
    cover = documents.get(app_id, "cover_letter")
    return page(
        request,
        "application.html",
        nav="tracker",
        app=app_row,
        resume=resume,
        work=reviews.workspace(app_row, resume, cover),
        cover=cover,
        keywords=documents.keyword_report(app_row, resume["content_data"]) if resume else None,
        resume_task=tasks.latest_for("application", app_id, "tailor_resume"),
        cover_task=tasks.latest_for("application", app_id, "cover_letter"),
        suggest_task=tasks.latest_for("application", app_id, "suggest_questions"),
        files=applications.files(app_row),
        links=interview.links(app_id),
        questions=interview.questions(app_id),
        rounds=interview.rounds(app_id),
        kinds=interview.KINDS,
    )


@app.post("/applications/{app_id}/status")
async def set_status(request: Request, app_id: int) -> Any:
    data = await form(request)
    try:
        applications.set_status(app_id, data.get("status", ""))
    except ValueError as exc:
        return go(f"/applications/{app_id}", err=str(exc))
    msg = "Status updated."
    if data.get("status") == "Applied":
        msg += " A copy of the current resume and cover letter was saved in the 'Sent' folder."
    return go(f"/applications/{app_id}", msg=msg)


@app.post("/applications/{app_id}/delete")
def delete_application(app_id: int) -> Any:
    applications.delete(app_id)
    return go("/tracker", msg="Removed from the tracker (the job is still under Jobs; files were kept).")


@app.post("/applications/{app_id}/resume/generate")
def generate_resume(app_id: int) -> Any:
    try:
        documents.queue_resume(app_id)
    except ValueError as exc:
        return go(f"/applications/{app_id}#resume", err=str(exc))
    return go(f"/applications/{app_id}#resume", msg="Tailoring the resume. This can take a few minutes.")


@app.post("/applications/{app_id}/resume/save")
async def save_resume(request: Request, app_id: int) -> Any:
    raw = await request.form()
    data = {k: str(v) for k, v in raw.items()}
    content: dict[str, Any] = {"summary": data.get("summary", ""), "skills": [], "projects": [], "experience": []}
    for line in data.get("skills", "").splitlines():
        if ":" in line:
            cat, items = line.split(":", 1)
            content["skills"].append({"category": cat.strip(), "items": items.strip()})
        elif line.strip():
            content["skills"].append({"category": "", "items": line.strip()})
    for prefix, key, fields in (
        ("proj", "projects", ("name", "role", "tech")),
        ("exp", "experience", ("title", "company", "location", "dates")),
    ):
        i = 0
        while f"{prefix}-{i}-bullets" in data:
            if data.get(f"{prefix}-{i}-remove") != "on":
                item = {f: data.get(f"{prefix}-{i}-{f}", "") for f in fields}
                item["bullets"] = library.lines(data.get(f"{prefix}-{i}-bullets", ""))
                content[key].append(item)
            i += 1
    try:
        documents.save_resume_edits(app_id, content)
    except Exception as exc:  # noqa: BLE001
        return go(f"/applications/{app_id}#resume", err=f"Couldn't save: {exc}")
    return go(f"/applications/{app_id}#resume", msg="Resume saved and exported.")


@app.post("/applications/{app_id}/cover/generate")
def generate_cover(app_id: int) -> Any:
    try:
        documents.queue_cover_letter(app_id)
    except ValueError as exc:
        return go(f"/applications/{app_id}#cover", err=str(exc))
    return go(f"/applications/{app_id}#cover", msg="Writing the cover letter.")


@app.post("/applications/{app_id}/cover/save")
async def save_cover(request: Request, app_id: int) -> Any:
    data = await form(request)
    paragraphs = [p.strip() for p in data.get("body", "").replace("\r\n", "\n").split("\n\n") if p.strip()]
    letter = {"greeting": data.get("greeting", ""), "paragraphs": paragraphs, "closing": data.get("closing", "")}
    try:
        documents.save_cover_edits(app_id, letter)
    except Exception as exc:  # noqa: BLE001
        return go(f"/applications/{app_id}#cover", err=f"Couldn't save: {exc}")
    return go(f"/applications/{app_id}#cover", msg="Cover letter saved and exported.")


def _app_file(app_id: int, name: str) -> Path:
    app_row = applications.get(app_id)
    if app_row is None:
        raise HTTPException(404)
    folder = applications.folder_for(app_row).resolve()
    path = (folder / name).resolve()
    if folder not in path.parents or not path.is_file():
        raise HTTPException(404)
    return path


@app.get("/applications/{app_id}/file")
def download_file(app_id: int, name: str) -> Any:
    path = _app_file(app_id, name)
    return FileResponse(path, filename=path.name, content_disposition_type="inline" if path.suffix == ".pdf" else "attachment")


@app.post("/applications/{app_id}/open")
async def open_in_finder(request: Request, app_id: int) -> Any:
    data = await form(request)
    app_row = applications.get(app_id)
    if app_row is None:
        raise HTTPException(404)
    if data.get("name"):
        target = _app_file(app_id, data["name"])
        cmd = ["open", "-a", "Microsoft Word", str(target)] if target.suffix == ".docx" else ["open", str(target)]
    else:
        folder = applications.folder_for(app_row)
        folder.mkdir(parents=True, exist_ok=True)
        cmd = ["open", str(folder)]
    subprocess.run(cmd, check=False)
    return go(f"/applications/{app_id}#files")


# ---------------------------------------------------------------- interview


@app.post("/applications/{app_id}/links")
async def add_link(request: Request, app_id: int) -> Any:
    data = await form(request)
    interview.add_link(app_id, data.get("url", ""), data.get("title", ""), data.get("notes", ""))
    return go(f"/applications/{app_id}#interview")


@app.post("/applications/{app_id}/questions")
async def add_question(request: Request, app_id: int) -> Any:
    data = await form(request)
    if data.get("question", "").strip():
        q_id = interview.add_question(app_id, data["question"], data.get("kind", "behavioral"))
        if data.get("draft") == "on":
            interview.queue_draft(q_id)
    return go(f"/applications/{app_id}#interview")


@app.post("/applications/{app_id}/questions/suggest")
def suggest_questions(app_id: int) -> Any:
    interview.queue_suggestions(app_id)
    return go(f"/applications/{app_id}#interview", msg="Finding likely questions.")


@app.post("/questions/{q_id}")
async def save_question(request: Request, q_id: int) -> Any:
    data = await form(request)
    interview.update_question(q_id, data.get("answer", ""), data.get("notes", ""))
    row = db.one("SELECT application_id FROM interview_questions WHERE id = ?", (q_id,))
    return go(f"/applications/{row['application_id']}#q-{q_id}" if row else "/tracker", msg="Saved.")


@app.post("/questions/{q_id}/draft")
def draft_question(q_id: int) -> Any:
    interview.queue_draft(q_id)
    row = db.one("SELECT application_id FROM interview_questions WHERE id = ?", (q_id,))
    return go(f"/applications/{row['application_id']}#q-{q_id}" if row else "/tracker")


@app.post("/applications/{app_id}/rounds")
async def add_round(request: Request, app_id: int) -> Any:
    data = await form(request)
    interview.add_round(app_id, data.get("name", ""), data.get("date", ""), data.get("notes", ""))
    return go(f"/applications/{app_id}#interview")


@app.post("/interview/{table}/{row_id}/delete")
def delete_interview_row(table: str, row_id: int) -> Any:
    mapping = {"links": "interview_links", "questions": "interview_questions", "rounds": "interview_rounds"}
    if table not in mapping:
        raise HTTPException(404)
    app_id = interview.delete(mapping[table], row_id)
    return go(f"/applications/{app_id}#interview" if app_id else "/tracker")


# --------------------------------------------------------- guide & settings


def _guide_page(request: Request, draft: dict[str, str] | None = None, err: str = "") -> Any:
    rows = prompts.overview()
    for row in rows:
        if draft and row["key"] == draft["key"]:
            row["text"], row["open"] = draft["text"], True
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["group_label"], []).append(row)
    used = workflows.usage()
    for row in rows:
        row["used"] = used.get(row["key"], [])
    ctx = {"err": err} if err else {}
    return page(request, "guide.html", nav="guide", groups=groups, prompt_count=len(rows),
                flows=workflows.flows(), **ctx)


@app.get("/guide")
def guide_page(request: Request) -> Any:
    return _guide_page(request)


@app.post("/guide/prompts/{key}")
async def save_prompt(request: Request, key: str) -> Any:
    if key not in prompts.PROMPTS:
        raise HTTPException(404)
    data = await form(request)
    title = prompts.PROMPTS[key].title
    if data.get("action") == "restore":
        prompts.restore(key)
        return go(f"/guide#prompt-{key}", msg=f'"{title}" restored to the default prompt.')
    try:
        prompts.save(key, data.get("content", ""))
    except ValueError as exc:
        # Show the page again with the text the user typed, so nothing is lost.
        return _guide_page(request, draft={"key": key, "text": data.get("content", "")},
                           err=f'"{title}" was not saved. {exc}')
    return go(f"/guide#prompt-{key}", msg=f'"{title}" saved. The next AI call uses it.')


SETTING_KEYS = [
    "base_resume_path", "applications_dir", "claude_path", "model", "effort",
    "lark_domain", "lark_app_id", "lark_space", "lark_wiki_url",
]


@app.get("/settings")
def settings_page(request: Request) -> Any:
    values = {k: db.get_setting(k) for k in SETTING_KEYS}
    return page(
        request,
        "settings.html",
        nav="settings",
        values=values,
        layout=db.loads(db.get_setting("resume_layout"), {}),
        has_secret=bool(db.get_setting("lark_app_secret")),
        template=documents.template_status(),
        pdf_task=tasks.latest_for("pdf_test", 0),
        ai_task=ai_check.last(),
        word=resume_doc.word_available(),
        extension_dir=EXTENSION_DIR,
    )


@app.post("/settings")
async def save_settings(request: Request) -> Any:
    data = await form(request)
    for key in SETTING_KEYS:
        if key in data:
            db.set_setting(key, data[key].strip())
    if "first" in data:
        db.set_setting("resume_layout", db.dumps(_layout(data)))
    if data.get("lark_app_secret", "").strip():
        db.set_setting("lark_app_secret", data["lark_app_secret"].strip())
    return go("/settings", msg="Settings saved.")


@app.post("/settings/template")
def rebuild_template() -> Any:
    try:
        info = documents.build_template()
    except Exception as exc:  # noqa: BLE001
        return go("/settings#resume", err=str(exc))
    return go("/settings#resume", msg=f"Template rebuilt. Found sections: {', '.join(info['sections'])}.")


@app.post("/settings/ai-test")
def ai_test() -> Any:
    ai_check.queue()
    return go("/settings#ai", msg="Testing the AI connection. This takes a few seconds.")


@app.post("/settings/pdf-test")
def pdf_test() -> Any:
    tasks.enqueue("pdf_test", "Test PDF export with Word", "pdf_test", 0)
    return go("/settings#resume", msg="Testing PDF export. If Word asks for file access, grant it to the applications folder.")


@tasks.register("pdf_test")
def _pdf_test(task: dict[str, Any]) -> None:
    template = documents.ensure_template()
    folder = Path(db.get_setting("applications_dir")).expanduser() / "_PDF export test"
    docx = folder / "Template preview.docx"
    resume_doc.render(
        template,
        {
            "summary": "This is a **test page** made by Tailorbird to check PDF export.",
            "skills": [{"category": "Test", "items": "Word, PDF"}],
            "projects": [{"name": "Test project", "role": "", "tech": "", "bullets": ["A **sample** bullet."]}],
            "experience": [{"title": "Test role", "company": "Test company", "location": "", "dates": "2026", "bullets": ["A sample bullet."]}],
        },
        docx,
    )
    tasks.set_progress(task["id"], "Waiting for Word…")
    resume_doc.to_pdf(docx, folder / "Template preview.pdf", timeout=240, force=True)
    tasks.set_progress(task["id"], f"PDF made: {folder / 'Template preview.pdf'}")


# --------------------------------------------------------------------- tasks


@app.get("/tasks")
def tasks_page(request: Request) -> Any:
    rows = db.query("SELECT * FROM tasks ORDER BY id DESC LIMIT 100")
    total = db.one("SELECT COALESCE(SUM(cost_usd), 0) AS cost, COUNT(*) AS n FROM tasks") or {}
    return page(request, "tasks.html", nav="tasks", rows=rows, total=total)


@app.post("/tasks/{task_id}/retry")
async def retry_task(request: Request, task_id: int) -> Any:
    tasks.retry_now(task_id)
    back = request.headers.get("referer") or "/tasks"
    return RedirectResponse(back, status_code=303)


@app.get("/api/tasks/{task_id}")
def task_api(task_id: int) -> Any:
    task = tasks.get(task_id)
    if task is None:
        raise HTTPException(404)
    return JSONResponse(
        {k: task[k] for k in ("id", "kind", "label", "status", "progress", "error", "retry_at", "created_at", "updated_at")}
    )


@app.get("/api/ping")
def ping() -> Any:
    """Lets the Chrome extension check that Job Desk is running."""
    return JSONResponse({"app": "Job Desk", "ok": True})


@app.post("/api/jobs")
async def api_add_job(request: Request) -> Any:
    """Add a job from the Chrome extension: {description, url, source?, force?}."""
    try:
        data = await request.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return JSONResponse({"error": "Send the job as JSON."}, status_code=400)
    description, url = str(data.get("description") or ""), str(data.get("url") or "")
    try:
        jobs.check_new(description, url)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    base = str(request.base_url).rstrip("/")
    if not data.get("force"):
        same = jobs.find_by_url(url)
        if same:
            existing = [
                {"title": j["title"] or "(details not checked yet)", "company": j["company"], "stage": j["stage_label"],
                 "page": f"{base}/jobs/{j['id']}"}
                for j in same
            ]
            return JSONResponse({"error": "You already saved a job with this link.", "existing": existing}, status_code=409)
    job_id = jobs.create(description, url, str(data.get("source") or ""))
    return JSONResponse({"id": job_id, "page": f"{base}/jobs/{job_id}"}, status_code=201)


@app.get("/api/tasks")
def active_tasks_api() -> Any:
    return JSONResponse([{"id": t["id"], "label": t["label"], "status": t["status"]} for t in tasks.active_all()])


@app.post("/library/personal")
async def personal_note(request: Request):
    try:
        library.save_personal(await form(request))
    except ValueError as exc:
        return go("/library/profile#personal", err=str(exc))
    return go("/library/profile#personal", msg="Personal profile updated.")


@app.post("/library/proposals/{ident}")
async def resolve_proposal(ident: int, request: Request):
    doc_id = library.proposal_doc(ident)
    data = await form(request)
    library.resolve(ident, data)
    messages = {"accept": "Saved. Confirm the entry before the AI uses it.", "remove": "Entry removed.",
                "keep": "Entry kept as it is.", "reject": "Skipped. Nothing changed."}
    return go(f"/library/docs/{doc_id}" if doc_id else "/library",
              msg=messages.get(data.get("action", ""), "Import reviewed. Confirm any changed entries before use."))


@app.post("/library/docs/{doc_id}/excerpt")
async def save_excerpt(doc_id: int, request: Request):
    excerpt = (await form(request)).get("excerpt", "").strip()
    db.execute("UPDATE source_docs SET excerpt=? WHERE id=? AND kind='project'", (excerpt, doc_id))
    return go(f"/library/docs/{doc_id}", msg="Excerpt saved. Re-read to include it in the next project import.")


def _layout(data):
    return {"first": data.get("first") if data.get("first") in ("experience", "education") else "original",
            "limit": min(12, int(data.get("limit") or 0)) if str(data.get("limit")).isdigit() else 0,
            "summary": "off" if data.get("summary") == "off" else "on",
            "links": "on" if data.get("links") == "on" else "off"}


@app.post("/applications/{app_id}/preferences")
async def preferences(app_id: int, request: Request):
    raw = await request.form()
    row = applications.get(app_id)
    if not row:
        raise HTTPException(404)
    prefs = documents.preferences(row)
    section = raw.get("section")
    if section == "resume":
        prefs["layout"] = {} if raw.get("inherit") else _layout(raw)
        prefs["courses"] = raw.getlist("courses")
    else:
        section = "cover"
        url = str(raw.get("url", "")).strip()
        excerpt = str(raw.get("excerpt", "")).strip()
        if bool(url) != bool(excerpt) or (url and not jobs.clean_url(url)):
            return go(f"/applications/{app_id}#cover", err="Provide both an employer URL and its excerpt, or leave both empty.")
        company = {"url": jobs.clean_url(url), "excerpt": excerpt}
        if excerpt:
            old = prefs.get("company", {})
            company["retrieved"] = (old.get("retrieved") if all(old.get(k) == v for k, v in company.items())
                                    else db.today())
        prefs.update(company=company, notes=raw.getlist("notes"), motivation=str(raw.get("motivation", "")).strip())
    db.execute("UPDATE applications SET preferences=? WHERE id=?", (db.dumps(prefs), app_id))
    return go(f"/applications/{app_id}#{section}", msg="Saved for the next draft.")


@app.get("/applications/{app_id}/versions/{ident}")
def version_page(request: Request, app_id: int, ident: int, compare: int = 0, file: str = ""):
    try:
        row, diff, report = reviews.comparison(app_id, ident, compare)
    except ValueError as exc:
        raise HTTPException(404) from exc
    if file in ("pdf", "docx") and row[file]:
        return Response(row[file], media_type="application/pdf" if file == "pdf" else "application/octet-stream",
                        headers={"Content-Disposition": f'inline; filename="Version-{ident}.{file}"'})
    return page(request, "version.html", nav="tracker", version=row, diff=diff, compare=compare, report=report,
                history=versions.history(app_id, row["kind"]), content=db.loads(row["content"], {}))


@app.post("/applications/{app_id}/workflow/{action}")
async def workflow(app_id: int, action: str, request: Request):
    row = applications.get(app_id)
    if not row:
        raise HTTPException(404)
    raw = await request.form()
    kind = "cover_letter" if raw.get("kind") == "cover_letter" else "resume"
    url = f"/applications/{app_id}#" + ("cover" if kind == "cover_letter" else "resume")
    try:
        ident = int(raw.get("version") or 0)
        if action == "capture":
            versions.capture(app_id, kind)
            return go(url, msg="Working files saved to version history.")
        if action == "restore":
            versions.restore(row, ident)
            return go(url, msg="Restored a copy. Prior drafts remain in version history.")
        if not ident or versions.capture(app_id, kind) != ident:
            raise ValueError("The working file changed. Review the latest version first.")
        if action == "pdf":
            try:
                documents.rebuild_pdf(row, kind, ident)
            except Exception as exc:
                return go(url, err=f"Could not regenerate the PDF: {exc}")
            return go(url, msg="PDF rebuilt from the saved Word file.")
        if action == "approve":
            if kind == "cover_letter":
                resume = versions.approved_resume(app_id)
                report = reviews.latest(ident)
                if report.get("resume_id") != resume["id"] or reviews.workspace(
                        row, documents.get(app_id, "resume"), documents.get(app_id, kind))[kind]["stale"]:
                    raise ValueError("Review the letter against the current approved resume and sources first.")
                db.execute("UPDATE versions SET resume_id=? WHERE id=? AND application_id=?", (resume["id"], ident, app_id))
            versions.approve(app_id, kind, ident)
            return go(url, msg="Version approved.")
        options = {"version": ident}
        if action == "review":
            if kind == "cover_letter":
                versions.approved_resume(app_id)
                task_kind, label = "review_letter", "Review cover letter"
            else:
                task_kind, label = "review_resume", "Compare resume with original"
        elif action == "revise" and kind == "resume":
            report = reviews.latest(ident)
            if raw.get("review_id") and str(report.get("review_id")) != raw["review_id"]:
                raise ValueError("The suggestions changed. Select edits from the latest review.")
            choices = reviews.suggestions(report)
            chosen = [v for n, v in enumerate(choices) if str(n) in raw.getlist("changes")]
            if not chosen:
                raise ValueError("Select at least one suggested edit.")
            options.update(chosen=chosen, review_id=report["review_id"])
            task_kind, label = "revise_resume", "Revise and review resume"
        else:
            raise HTTPException(404)
        tasks.enqueue(task_kind, label, "application", app_id, options=options)
        return go(url, msg=label + " queued.")
    except ValueError as exc:
        return go(url, err=str(exc))
