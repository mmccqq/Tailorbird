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

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import Response, FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import config, db, tasks, workflows
from .ai import engine as ai_engine
from .ai import prompts
from .services import (ai_check, applications, basics, courses, documents, entry_form, entry_types, imports, interview, jobs,
                       lark, library, projects, resume_doc, reviews, skills, sources, suggestions, versions)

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
    ctx["err"] = ctx.get("err") or request.query_params.get("err", "")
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
templates.env.globals["days_until"] = days_until
templates.env.globals["STATUSES"] = applications.STATUSES
templates.env.globals["SEEN_BY"] = entry_types.SEEN_BY
templates.env.globals["SEEN_HELP"] = entry_types.SEEN_HELP
templates.env.globals["PER_LINE"] = config.PER_LINE
templates.env.globals["ROWS"] = entry_form.ROWS
templates.env.tests["readable"] = sources.can_read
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
        {"label": "Lark login saved", "ok": lark.is_configured(), "detail": "Optional: only for reading Lark pages",
         "link": "/settings#lark"},
    ]


# ------------------------------------------------------------------ library

NOT_SAVED = "Nothing is saved yet. Fix the parts marked in red."
NOT_STARTED = "Nothing was read yet. Fix the parts marked in red."


@app.get("/library")
def library_page(request: Request) -> Any:
    entries = library.list_entries()
    lines, checked = basics.lines()
    found = skills.all_skills([e for e in entries if e["confirmed"]])
    return page(
        request,
        "library.html",
        nav="library",
        entries=entries,
        by_id={e["id"]: e for e in entries},
        stats=library.stats(),
        skills=sorted(found, key=lambda s: -len(s["entries"])),  # the ones in most entries first
        stories=library.list_stories(),
        basics=lines,
        basics_checked=checked,
        importing=imports.current(),
    )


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


@app.post("/library/profile")
def refresh_profile() -> Any:
    library.queue_profile()
    return go("/library/profile", msg="Updating the profile summary.")


@app.post("/library/choose-folder")
def choose_folder() -> Any:
    """Open the macOS folder chooser for a Source or an import (blocks until the user picks or cancels)."""
    try:
        return JSONResponse({"path": projects.choose_folder()})
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)})


@app.post("/library/choose-file")
def choose_file() -> Any:
    """The same for one file to import: only the kinds of file that the app can read."""
    try:
        return JSONResponse({"path": projects.choose_file(courses.DOC_TYPES)})
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)})


# Every form below follows the same steps. With "redraw", the page shows what was typed again, because a choice such as
# the entry's type changes which fields the form has. With a problem, nothing is saved and what was typed stays.


def _types(*used: str) -> dict[str, dict[str, Any]]:
    """The types to choose from: the ones that aren't hidden, and the ones in use here."""
    return {key: t for key, t in entry_types.all_types().items() if t["show"] or key in used}


def _entry_form(request: Request, values: dict[str, Any], errors: dict[str, str] | None = None, typed: bool = False) -> Any:
    projects.warm_chooser()  # so "Choose folder…" opens at once
    return page(request, "entry_form.html", nav="library", v=values, types=_types(values["type"]),
                fields=entry_form.layout(values, None), errors=errors or {}, typed=typed or bool(errors),
                err=NOT_SAVED if errors else "")


@app.get("/library/entries/new")
def new_entry_page(request: Request) -> Any:
    return _entry_form(request, entry_form.blank())


@app.post("/library/entries")
async def create_entry(request: Request) -> Any:
    data = await request.form()
    values = entry_form.from_form(data)
    if data.get("redraw"):
        return _entry_form(request, values, typed=True)
    errors = entry_form.problems(values)
    if errors:
        return _entry_form(request, values, errors)
    return go(f"/library/entries/{entry_form.save(values)}", msg="Entry saved.")


def _entry_page(request: Request, entry: dict[str, Any], edit: str = "", sent: dict[str, Any] | None = None,
                errors: dict[str, str] | None = None, **ctx: Any) -> Any:
    """One entry, with at most one part open. edit: that part, such as "summary" or "achievement:<id>". sent: what was
    typed in it."""
    entry_id = entry["id"]
    importing = imports.current()
    new = [e["id"] for e in importing["entries"]] if importing and importing["open"] else []
    order = new if entry_id in new else [e["id"] for e in library.list_entries()]  # same order as the list page
    at = order.index(entry_id)
    task = tasks.latest_for("entry", entry_id, "read_entry")
    if task and task["status"] == "error" and task["updated_at"] < entry["updated_at"]:
        task = None  # the entry was saved after the read failed, maybe with another Source
    if edit == "source":
        projects.warm_chooser()  # so "Choose folder…" opens at once
    if ctx.pop("read", False) and task and task["status"] == "done":
        ctx["msg"] = task["progress"]
    values = entry_form.for_page(entry, sent)
    return page(
        request,
        "entry.html",
        nav="library",
        entry=entry,
        v=values,
        types=_types(entry["type"], values["type"]),
        edit=edit,
        typed=sent is not None,
        errors=errors or {},
        new=entry_id in new,
        prev_id=order[at - 1] if at > 0 else None,
        next_id=order[at + 1] if at + 1 < len(order) else None,
        position=(at + 1, len(order)),
        read_task=task if task and task["status"] != "done" else None,
        waiting=len(suggestions.waiting(entry)),
        skipped=len(suggestions.skipped(entry)),
        **ctx,
    )


@app.get("/library/entries/{entry_id}")
def entry_page(request: Request, entry_id: int, read: bool = False, edit: str = "", at: str = "", saved: bool = False) -> Any:
    """at: the part that was just closed, which gets the focus back."""
    entry = library.get_entry(entry_id)
    if entry is None:  # an old resume can still name it
        return go("/library", err=f"Entry #{entry_id} is not in your library any more.")
    return _entry_page(request, entry, edit, read=read, at=at, saved=saved)


def _saved_part(part: str, before: dict[str, Any], after: dict[str, Any]) -> str:
    """The part to go back to after a save. A new row has its ID now, and an own field with the name of a field of the
    type has become that field (see entry_types.fit)."""
    kind = part.partition(":")[0]
    rows = {"achievement": "achievements_list", "lesson": "lessons_list", "story": "stories_list", "own": "fields_list"}.get(kind)
    old = {row["id"] for row in before[rows]} if rows else set()
    for row in after[rows] if rows else []:
        if row["id"] not in old:
            if kind != "own" or library.is_own(row):
                return f"{kind}:{row['id']}"
            if row["id"] == "lessons":
                return f"lesson:{row['value'][0]['id']}"
            return "head" if row["id"] in entry_form.FACTS else row["id"]
    return part


@app.post("/library/entries/{entry_id}")
async def save_entry(request: Request, entry_id: int, part: str = "") -> Any:
    """Save one part of an entry, or remove one of its achievements, lessons, own fields or stories."""
    entry = library.get_entry(entry_id)
    if entry is None:
        raise HTTPException(404)
    data = await request.form()
    values = entry_form.from_form(data, entry)
    if data.get("redraw"):
        return _entry_page(request, entry, part, values)
    errors = entry_form.problems(values, entry)
    if errors:
        return _entry_page(request, entry, part, values, errors)
    kind, _, ident = part.partition(":")
    if kind == "story":  # it has its own table, and can also be changed on its own page
        if ident != "new" and ident not in {str(s["id"]) for s in entry["stories_list"]}:
            raise HTTPException(404)
        for s in values["stories"]:
            library.save_story(s["title"], s["text"], entry_id, None if ident == "new" else int(ident))
        if values["removed"]:
            library.delete_story(int(ident))
    elif entry_form.save(values, entry_id) is None:
        raise HTTPException(404)
    url = f"/library/entries/{entry_id}?at="
    if values["removed"]:
        name, rows = {"achievement": ("Achievement", "achievements_list"), "lesson": ("Lesson", "lessons_list"),
                      "story": ("Story", "stories_list")}.get(kind, ("Field", "own_list"))
        ids = [str(row["id"]) for row in entry[rows]]
        after = ids[ids.index(ident) + 1:] if ident in ids else []  # the next one moves up into its place
        return go(url + quote(f"{kind}:{after[0] if after else 'new'}"), msg=f"{name} removed.")
    return go(f"{url}{quote(_saved_part(part, entry, library.get_entry(entry_id)))}&saved=1")


@app.post("/library/entries/{entry_id}/confirm")
async def toggle_entry(request: Request, entry_id: int) -> Any:
    data = await form(request)
    confirmed = data.get("value") == "1"
    library.set_confirmed(entry_id, confirmed)
    entry = library.get_entry(entry_id)
    if entry is None:
        return go("/library")
    if data.get("list"):
        return go(NEW_ENTRIES, msg=f"{entry['title']} confirmed. The AI can use it now.")
    return go(f"/library/entries/{entry_id}",
              msg="Entry confirmed. The AI can use it now." if confirmed else "Entry set back to not confirmed.")


@app.post("/library/entries/{entry_id}/delete")
async def delete_entry(request: Request, entry_id: int) -> Any:
    data = await form(request)
    library.delete_entry(entry_id)
    return go(NEW_ENTRIES if data.get("list") else "/library", msg="Entry removed.")


# Read on an entry: suggestions from its Source


@app.post("/library/entries/{entry_id}/read")
def read_entry(entry_id: int) -> Any:
    entry = library.get_entry(entry_id)
    if entry is None:
        raise HTTPException(404)
    suggestions.queue(entry)
    return go(f"/library/entries/{entry_id}")


@app.get("/library/entries/{entry_id}/suggestions")
def suggestions_page(request: Request, entry_id: int) -> Any:
    entry = library.get_entry(entry_id)
    if entry is None:
        return go("/library", err=f"Entry #{entry_id} is not in your library any more.")
    return page(request, "suggestions.html", nav="library", entry=entry, left_out=suggestions.left_out(entry_id),
                waiting=[suggestions.shown(s, entry) for s in suggestions.waiting(entry)], skipped=suggestions.skipped(entry))


def _decided(count: dict[str, int] | None) -> str:
    if count is None:
        raise HTTPException(404)
    text = ", ".join(f"{what} {count[what]}" for what in ("added", "changed", "skipped") if count[what])
    unused = count["unused"]
    return " ".join(filter(None, (text and f"{text[0].upper()}{text[1:]}.", unused and
                                  f"{unused} no longer {'fits' if unused == 1 else 'fit'} your entry, so nothing was changed there.")))


@app.post("/library/entries/{entry_id}/suggestions")
async def decide_suggestions(request: Request, entry_id: int) -> Any:
    data = await request.form()
    seen, ticked = ({int(x) for x in data.getlist(key) if x.isdigit()} for key in ("seen", "tick"))
    return go(f"/library/entries/{entry_id}", msg=_decided(suggestions.decide(entry_id, seen, ticked & seen)))


@app.post("/library/entries/{entry_id}/suggestions/{ident}/use")
def use_skipped_suggestion(entry_id: int, ident: int) -> Any:
    return go(f"/library/entries/{entry_id}/suggestions", msg=_decided(suggestions.decide(entry_id, {ident}, {ident})))


# Import: new entries from folders, links, files and pasted text

NEW_ENTRIES = "/library/import/entries"


def _import_form(request: Request, lines: str = "", text: str = "", error: str = "") -> Any:
    projects.warm_chooser()  # so "Choose folder…" opens at once
    return page(request, "import.html", nav="library", lines=lines, text=text, errors={"lines": error} if error else {},
                importing=imports.current(), err=NOT_STARTED if error else "")


@app.get("/library/import")
def import_page(request: Request) -> Any:
    return _import_form(request)


@app.post("/library/import")
async def import_entries(request: Request) -> Any:
    data = await form(request)
    if "folder" in data:  # the page has two forms: a project folder that was chosen, and links, files or text
        error = imports.problem(data["folder"], "") if data["folder"] else "Choose a folder first."
        if error:
            return go("/library/import", err=error)
        imports.start(data["folder"], "")
        return go(NEW_ENTRIES)
    lines, text = data.get("lines", ""), data.get("text", "")
    error = imports.problem(lines, text)
    if error:
        return _import_form(request, lines, text, error)
    imports.start(lines, text)
    return go(NEW_ENTRIES)


def _course_form(request: Request, values: dict[str, str], ticked: list[str] | None = None,
                 errors: dict[str, str] | None = None) -> Any:
    """ticked: None for a folder that was just chosen. Then the folders with a tailorbird.md file are ticked."""
    projects.warm_chooser()
    root = Path(values.get("folder", "")).expanduser() if values.get("folder", "").startswith(("/", "~")) else None
    tree = courses.subfolders(root) if root and root.is_dir() else None
    rows = [row for top in tree or [] for row in (top, *top["children"])]
    if ticked is None:
        ticked = [row["path"] for row in rows if row["marker"]]
    return page(request, "import_course.html", nav="library", v=values, tree=tree, errors=errors or {},
                ticked=[row["path"] for row in rows if row["path"] in ticked], err=NOT_STARTED if errors else "")


@app.get("/library/import/course")
def course_page(request: Request) -> Any:
    return _course_form(request, {})


@app.post("/library/import/course")
async def import_course(request: Request) -> Any:
    data = await request.form()
    values = {key: str(data.get(key, "")).strip() for key in ("folder", "name", "school", "dates")}
    folder = Path(values["folder"]).expanduser()
    there = values["folder"].startswith(("/", "~")) and folder.is_dir()
    ticked = data.getlist("projects") if data.get("shown") == values["folder"] else None
    if data.get("redraw"):
        if ticked is None and there and values["name"] in ("", Path(str(data.get("shown", ""))).name):
            values["name"] = folder.name
        return _course_form(request, values, ticked)
    errors = {}
    if not there:
        errors["folder"] = f"This folder isn’t there: {values['folder']}. Check the path." if values["folder"] else "Choose the course’s folder."
    if not values["name"]:
        errors["name"] = "Write the course’s name."
    if not errors:
        if ticked is None:  # the folder was typed and sent at once, so its subfolders were never shown
            errors["projects"] = "These are the subfolders of this folder. Tick the projects."
        else:
            try:
                imports.start_course(folder, courses.parse_setup(folder, values, ticked))
                return go(NEW_ENTRIES)
            except ValueError as exc:
                errors["projects"] = str(exc)
    return _course_form(request, values, ticked, errors)


@app.get("/library/import/entries")
def new_entries_page(request: Request) -> Any:
    importing = imports.current()
    return page(request, "import_entries.html", nav="library", importing=importing) if importing else go("/library/import")


@app.post("/library/import/confirm")
async def confirm_new_entries(request: Request) -> Any:
    """Confirm all: only the ones the page showed, not one that a read added since."""
    data = await request.form()
    seen = {int(x) for x in data.getlist("entry") if x.isdigit()}
    now = imports.current()
    chosen = [ident for ident in (now["waiting"] if now else []) if ident in seen]
    for ident in chosen:
        library.set_confirmed(ident, True)
    return go(NEW_ENTRIES, msg=f"{_count(chosen)} confirmed. The AI can use them now.")


def _count(entries: list[Any] | int) -> str:
    n = entries if isinstance(entries, int) else len(entries)
    return f"{n} entr{'y' if n == 1 else 'ies'}"


def _skills_page(request: Request, errors: dict[str, str] | None = None, **ctx: Any) -> Any:
    """The skills, with at most one form open: add, or the row of the skill in edit."""
    if ctx.get("add"):
        ctx["choices"] = skills.choices()
    return page(request, "skills.html", nav="library", skills=skills.all_skills(), errors=errors or {}, **ctx)


def _skills_list(at: str, msg: str = "", err: str = "") -> Any:
    """Back to the list. at: the skill whose Edit button gets the keyboard focus, or + for the Add button."""
    return go(f"/library/skills?at={quote(at, safe='')}", msg=msg, err=err)


def _skill_gone(name: str) -> Any:
    return _skills_list("+", err=f"{name} isn’t in your list any more.")


@app.get("/library/skills")
def skills_page(request: Request, add: bool = False, edit: str = "", at: str = "") -> Any:
    if not edit:
        return _skills_page(request, add=add, at=at)
    skill = skills.find(edit)
    return _skills_page(request, edit=skill["name"], to=skill["name"]) if skill else _skill_gone(edit)


@app.post("/library/skills")
async def add_skill(request: Request) -> Any:
    data = await form(request)
    name, chosen = " ".join(data.get("name", "").split()), data.get("entry", "")
    entry = next((e for e in skills.choices() if str(e["id"]) == chosen), None)
    errors = {}
    if problem := skills.check_name(name):
        errors["name"] = problem
    if entry is None:
        errors["entry"] = "Choose the entry that shows it."
    elif name.casefold() in {s.casefold() for s in entry["skills_list"]}:
        errors["name"] = "This entry already has that skill."
    if errors:
        return _skills_page(request, errors, add=True, typed=name, entry=chosen)
    skills.add(name, entry)
    return _skills_list("+", f"{name} added to {entry['title']}."
                        + ("" if entry["confirmed"] else " It shows here when you confirm that entry."))


# A skill's name can hold any sign, such as / or #, so it is a parameter and not part of the path.


@app.post("/library/skills/rename")
async def rename_skill(request: Request, name: str = "") -> Any:
    skill, data = skills.find(name), await form(request)
    if skill is None:
        return _skill_gone(name)
    to = " ".join(data.get("to", "").split())
    if problem := skills.check_name(to):
        return _skills_page(request, {"to": problem}, edit=skill["name"], to=to)
    if to == skill["name"]:
        return _skills_list(to)
    other = skills.find(to)
    if other and other["name"] != skill["name"]:
        if data.get("join") != other["name"]:  # it can't be undone, so ask first
            return _skills_page(request, edit=skill["name"], join=other["name"])
        to = other["name"]
    skills.rename(skill, to)
    return _skills_list(to, f"{skill['name']} is now {to} in {_count(skill['entries'])}.")


@app.post("/library/skills/remove")
def remove_skill(name: str = "") -> Any:
    skill = skills.find(name)
    if skill is None:
        return _skill_gone(name)
    names = [s["name"] for s in skills.all_skills()]
    i = names.index(skill["name"])
    skills.remove(skill)
    return _skills_list((names[i + 1:] + names[:i][-1:] + ["+"])[0], f"{skill['name']} removed from {_count(skill['entries'])}.")


def _story_form(request: Request, values: dict[str, str], story: dict[str, Any] | None = None,
                errors: dict[str, str] | None = None) -> Any:
    return page(request, "story.html", nav="library", v=values, story=story, entries=library.list_entries(),
                errors=errors or {}, err=NOT_SAVED if errors else "")


async def _save_story(request: Request, story: dict[str, Any] | None = None) -> Any:
    data = await form(request)
    values = {"title": " ".join(data.get("title", "").split()), "text": entry_form.clean(data.get("text")),
              "entry": data.get("entry", "")}
    errors = {}
    if not values["title"]:
        errors["title"] = entry_form.STORY_TITLE
    if values["entry"] and values["entry"] not in {str(e["id"]) for e in library.list_entries()}:
        errors["entry"] = "This entry is gone. Choose another one, or No entry."
    if errors:
        return _story_form(request, values, story, errors)
    ident = library.save_story(values["title"], values["text"], int(values["entry"]) if values["entry"] else None,
                               story["id"] if story else None)
    return go(f"/library/stories/{ident}", msg="Story saved.")


def _story(story_id: int) -> dict[str, Any]:
    story = library.get_story(story_id)
    if story is None:
        raise HTTPException(404)
    return story


@app.get("/library/stories/new")
def new_story_page(request: Request) -> Any:
    return _story_form(request, {"title": "", "text": "", "entry": ""})


@app.post("/library/stories/new")
async def create_story(request: Request) -> Any:
    return await _save_story(request)


@app.get("/library/stories/{story_id}")
def story_page(request: Request, story_id: int) -> Any:
    story = _story(story_id)
    return _story_form(request, {**story, "entry": str(story["entry_id"] or "")}, story)


@app.post("/library/stories/{story_id}")
async def save_story(request: Request, story_id: int) -> Any:
    return await _save_story(request, _story(story_id))


@app.post("/library/stories/{story_id}/delete")
def delete_story(story_id: int) -> Any:
    library.delete_story(story_id)
    return go("/library#stories", msg="Story removed.")


def _basics_form(request: Request, lines: list[dict[str, Any]], checked: bool, removed: list[str] | None = None,
                 errors: dict[str, str] | None = None) -> Any:
    return page(request, "basics.html", nav="library", lines=lines, checked=checked, removed=removed or [],
                found=any(x["value"] for x in basics.lines()[0]), fixed=basics.LINES, errors=errors or {},
                err=NOT_SAVED if errors else "")


@app.get("/library/basics")
def basics_page(request: Request) -> Any:
    return _basics_form(request, *basics.lines())


@app.post("/library/basics")
async def save_basics(request: Request) -> Any:
    data = await request.form()
    typed = basics.from_form(data)
    errors = basics.problems(typed)
    if errors:
        return _basics_form(request, typed, basics.lines()[1], data.getlist("removed"), errors)
    basics.save(typed)
    return go("/library", msg="Basic information saved.")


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
        removable=not jobs.why_kept(job_id),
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
        try:
            jobs.delete(job_id)
        except ValueError as exc:
            return go(f"/jobs/{job_id}", err=str(exc))
        return go("/jobs", msg="Job removed.")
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


def _section(app_id: int, kind: str) -> str:
    return f"/applications/{app_id}#" + ("cover" if kind == "cover_letter" else "resume")


def _place(app_id: int, kind: str) -> str:
    """Where the user works on the text of a document: the resume has its own page."""
    return _section(app_id, kind) if kind == "cover_letter" else f"/applications/{app_id}/resume"


@app.get("/applications/{app_id}")
def application_page(request: Request, app_id: int) -> Any:
    app_row = applications.get(app_id)
    if app_row is None:
        raise HTTPException(404)
    resume = documents.get(app_id, "resume")
    cover = documents.get(app_id, "cover_letter")
    work = reviews.workspace(app_row, resume, cover)
    written = tasks.latest_for("application", app_id, "tailor_resume")
    return page(
        request,
        "application.html",
        nav="tracker",
        app=app_row,
        resume=resume,
        preview=documents.preview(app_id, "resume") if resume else None,
        resume_tasks=[t for t in (written, *work["review_tasks"][:2]) if t and t["status"] != "done"],
        work=work,
        cover=cover,
        cover_task=tasks.latest_for("application", app_id, "cover_letter"),
        suggest_task=tasks.latest_for("application", app_id, "suggest_questions"),
        files=applications.files(app_row),
        links=interview.links(app_id),
        questions=interview.questions(app_id),
        rounds=interview.rounds(app_id),
        kinds=interview.KINDS,
    )


@app.get("/applications/{app_id}/resume")
def resume_page(request: Request, app_id: int) -> Any:
    app_row = applications.get(app_id)
    if app_row is None:
        raise HTTPException(404)
    resume = documents.get(app_id, "resume")
    return page(
        request,
        "resume.html",
        nav="tracker",
        app=app_row,
        resume=resume,
        preview=documents.preview(app_id, "resume") if resume else None,
        work=reviews.workspace(app_row, resume, documents.get(app_id, "cover_letter")),
        keywords=documents.keyword_report(app_row, resume["content_data"]) if resume else None,
        resume_task=tasks.latest_for("application", app_id, "tailor_resume"),
    )


@app.post("/applications/{app_id}/status")
async def set_status(request: Request, app_id: int) -> Any:
    data = await form(request)
    try:
        copied = applications.set_status(app_id, data.get("status", ""))
    except ValueError as exc:
        return go(f"/applications/{app_id}", err=str(exc))
    msg = "Status updated."
    if copied:
        msg += f" Copied to the 'Sent' folder: {', '.join(copied)}."
    elif copied is not None:
        msg += " No exported files, so nothing was copied to the 'Sent' folder."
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
        return go(f"/applications/{app_id}/resume", err=str(exc))
    return go(f"/applications/{app_id}/resume", msg="Tailoring the resume. This can take a few minutes.")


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
        return go(f"/applications/{app_id}/resume", err=f"Couldn't save: {exc}")
    return go(f"/applications/{app_id}/resume", msg="Resume saved.")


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
    return go(f"/applications/{app_id}#cover", msg="Cover letter saved.")


@app.post("/applications/{app_id}/export")
def export_file(app_id: int, kind: str = Form("resume"), file: str = Form("docx")) -> Any:  # not async: Word can take a minute
    app_row = applications.get(app_id)
    if app_row is None or kind not in versions.NAMES:
        raise HTTPException(404)
    url = _section(app_id, kind)
    if file == "docx":
        try:
            versions.write_word(app_id, kind)
        except (ValueError, OSError) as exc:
            return go(url, err=f"Couldn't export the Word file: {exc}")
        return go(url, msg=f"{versions.NAMES[kind]}.docx exported.")
    try:
        pages = documents.export_pdf(app_row, kind)
    except Exception as exc:  # noqa: BLE001 - the page keeps showing the reason
        return go(url, err=f"Couldn't export the PDF: {exc}")
    return go(url, msg=f"{versions.NAMES[kind]}.pdf exported: {pages} page{'s' if pages != 1 else ''}.")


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
        cmd = ["open", "-R", str(target)] if data.get("reveal") else \
            ["open", "-a", "Microsoft Word", str(target)] if target.suffix == ".docx" else ["open", str(target)]
    else:
        folder = applications.folder_for(app_row)
        folder.mkdir(parents=True, exist_ok=True)
        cmd = ["open", str(folder)]
    subprocess.run(cmd, check=False)
    return go(_section(app_id, data["back"]) if data.get("back") else f"/applications/{app_id}#files")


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
    "lark_domain", "lark_app_id",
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


@app.get("/settings/types")
def types_page(request: Request) -> Any:
    types = [{**t, "entries": len(entry_types.entries_of(key))} for key, t in entry_types.all_types().items()]
    return page(request, "types.html", nav="settings", types=types, sections=entry_types.SECTIONS)


def _type_form(request: Request, values: dict[str, Any], entry_type: dict[str, Any] | None = None,
               errors: dict[str, str] | None = None, typed: bool = False, opened: dict[str, Any] | None = None) -> Any:
    entries = entry_types.entries_of(entry_type["key"]) if entry_type else []
    built_in = {f["id"] for f in values["fields"] if entry_types.is_built_in(entry_type["key"] if entry_type else None, f["id"])}
    return page(request, "type.html", nav="settings", v=values, type=entry_type, entries=entries,
                filled=entry_types.filled(entries), built_in=built_in, field_types=entry_types.FIELD_TYPES,
                sections=entry_types.SECTIONS, own_sections=entry_types.OWN_SECTIONS, opened=opened, errors=errors or {},
                typed=typed or bool(errors or opened), err=NOT_SAVED if errors else "")


async def _save_type(request: Request, entry_type: dict[str, Any] | None = None) -> Any:
    data = await request.form()
    values = entry_types.from_form(data, entry_type)
    if data.get("redraw"):
        return _type_form(request, values, entry_type, typed=True)
    errors = entry_types.problems(values, entry_type)
    if errors:
        return _type_form(request, values, entry_type, errors)
    key, opened = entry_types.save(values, entry_type["key"] if entry_type else None, sure=set(data.getlist("sure")))
    if key is None:  # more AI steps would see saved text, so ask first
        return _type_form(request, values, entry_type, opened=opened)
    return go("/settings/types", msg="Type saved." + (" You can choose it in New entry." if values["show"] and not entry_type else ""))


def _type(key: str) -> dict[str, Any]:
    entry_type = entry_types.get(key)
    if entry_type is None:
        raise HTTPException(404)
    return entry_type


@app.get("/settings/types/new")
def new_type_page(request: Request) -> Any:
    return _type_form(request, entry_types.blank())


@app.post("/settings/types/new")
async def create_type(request: Request) -> Any:
    return await _save_type(request)


@app.get("/settings/types/{key}")
def type_page(request: Request, key: str) -> Any:
    entry_type = _type(key)
    return _type_form(request, entry_types.from_type(entry_type), entry_type)


@app.post("/settings/types/{key}")
async def save_type(request: Request, key: str) -> Any:
    return await _save_type(request, _type(key))


@app.post("/settings/types/{key}/delete")
def delete_type(key: str) -> Any:
    try:
        entry_types.remove(_type(key)["key"])
    except ValueError as exc:
        return go(f"/settings/types/{key}", err=str(exc))
    return go("/settings/types", msg="Type removed.")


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
    resume_doc.to_pdf(docx, folder / "Template preview.pdf", timeout=240)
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
    return go(_place(app_id, "resume" if section == "resume" else "cover_letter"), msg="Saved for the next draft.")


@app.get("/applications/{app_id}/versions/{ident}")
def version_page(request: Request, app_id: int, ident: int, compare: int = 0, file: str = ""):
    try:
        row, diff, report = reviews.comparison(app_id, ident, compare)
    except ValueError as exc:
        raise HTTPException(404) from exc
    if file in ("pdf", "docx") and row[file]:
        return Response(row[file], media_type="application/pdf" if file == "pdf" else "application/octet-stream",
                        headers={"Content-Disposition": f'inline; filename="{versions.NAMES[row["kind"]]}-{row["number"]}.{file}"'})
    names = library.achievement_names()
    return page(request, "version.html", nav="tracker", version=row, diff=diff, compare=compare,
                report=library.with_names(report, names),
                inspection=reviews.inspection(applications.get(app_id), row) if report else None,
                history=versions.history(app_id, row["kind"]),
                content=library.with_names(db.loads(row["content"], {}), names))


@app.post("/applications/{app_id}/workflow/{action}")
async def workflow(app_id: int, action: str, request: Request):
    row = applications.get(app_id)
    if not row:
        raise HTTPException(404)
    raw = await request.form()
    kind = "cover_letter" if raw.get("kind") == "cover_letter" else "resume"
    url = _section(app_id, kind) if action == "shorten" else _place(app_id, kind)  # its button is beside Export
    try:
        ident = int(raw.get("version") or 0)
        if action == "capture":
            versions.capture(app_id, kind)
            return go(url, msg="Word file saved to the version history.")
        if action == "restore":
            versions.restore(row, ident)
            return go(url, msg="Restored a copy. Prior drafts remain in version history.")
        if action == "discard":
            reviews.discard(app_id, raw.get("review_id"), raw.get("point"))
            return go(url)
        if not ident or versions.capture(app_id, kind) != ident:
            raise ValueError("The working file changed. Review the latest version first.")
        if action == "shorten":
            documents.queue_shorten(app_id)
            return go(url, msg="Shortening the resume. This can take a few minutes.")
        if action == "approve":
            if kind == "cover_letter":
                resume = versions.approved_resume(app_id)
                report = reviews.latest(ident)
                if report.get("resume_id") != resume["id"] or reviews.workspace(
                        row, documents.get(app_id, "resume"), documents.get(app_id, kind))[kind]["stale"]:
                    raise ValueError("Review the letter against the current approved resume and library first.")
                db.execute("UPDATE versions SET resume_id=? WHERE id=? AND application_id=?", (resume["id"], ident, app_id))
            versions.approve(app_id, kind, ident)
            return go(url, msg="Version approved.")
        options = {"version": ident}
        if action == "review":
            if kind == "cover_letter":
                versions.approved_resume(app_id)
                task_kind, label = "review_letter", "Review cover letter"
            else:
                task_kind, label = "review_resume", "Review resume"
        elif action == "revise" and kind == "resume":
            report, _ = reviews.shown(app_id)
            note = str(raw.get("note", "")).replace("\r\n", "\n").strip()
            if raw.get("changes") and raw.get("review_id") and str(report.get("review_id")) != raw["review_id"]:
                raise ValueError("The suggestions changed. Select edits from the latest review.")
            chosen = [{key: p[key] for key in ("part", "text", "claim", "correction") if p.get(key)}
                      for p in reviews.points(report) if str(p["n"]) in raw.getlist("changes")]
            if not chosen and not note:
                raise ValueError("Tick at least one point, or write a note for the AI.")
            options.update(chosen=chosen, note=note, review_id=report["review_id"] if chosen else None)
            task_kind, label = "revise_resume", "Revise resume"
        else:
            raise HTTPException(404)
        tasks.enqueue(task_kind, label, "application", app_id, options=options)
        return go(url, msg=label + " queued.")
    except ValueError as exc:
        return go(url, err=str(exc))
