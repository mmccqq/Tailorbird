"""AI prompts: loaded from text files, editable on the Guide page, filled with data here.

The wording of every prompt lives outside the code:
- jobdesk/prompts/<key>.txt holds the default text (shipped with the app).
- The `prompts` table in the database holds the user's edited copy, if any.
  Restoring the default deletes that copy.

A prompt marks the data it needs with placeholders such as {{job}} or {{library}}.
This module fills them in. Shared parts ({{truth_rules}} and friends) are prompts
of their own, so editing one changes every prompt that includes it.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from .. import config, db
from . import schemas

DEFAULTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")


@dataclass(frozen=True)
class Prompt:
    key: str
    title: str
    group: str
    when: str
    variables: tuple[str, ...] = ()
    output: dict[str, Any] | None = None  # the JSON schema of the answer; a shared part and rating_repair have none of their own


# Groups follow the five workflows on the Guide page (see jobdesk/workflows.py).
GROUPS = {
    "setup": "Set up, once",
    "library": "Build and keep the library",
    "evaluate": "Evaluate a job",
    "make": "Make the application",
    "apply": "Apply and prepare",
    "shared": "Shared parts (included in other prompts)",
}

PROMPTS = {p.key: p for p in [
    Prompt("connection_test", "Test the AI connection", "setup", "You click Test AI connection in Settings.", output=schemas.CONNECTION_TEST),
    Prompt("structure_document", "Organize a document", "library",
           "You import a file, a Lark page or pasted text. Writes new entries, which wait for you to confirm them.",
           ("where", "title", "document"), output=schemas.STRUCTURE_DOC),
    Prompt("read_project", "Read a project folder", "library",
           "You import a project folder. The AI opens its files (read-only) and writes one new entry.", ("folder",), output=schemas.PROJECT),
    Prompt("read_course", "Read a course folder", "library",
           "You import a course folder. Writes the course's entry from its documents; no file tools.",
           ("course", "projects", "documents"), output=schemas.COURSE),
    Prompt("suggest_from_text", "Suggest from a page or file", "library",
           "You click Read on an entry whose Source is a file, a Lark page or a course folder. Only suggests; you choose.",
           ("title", "entry", "before", "document"), output=schemas.SUGGESTIONS),
    Prompt("suggest_from_folder", "Suggest from a project folder", "library",
           "You click Read on an entry whose Source is a folder. The AI opens its files (read-only). Only suggests; you choose.",
           ("folder", "entry", "before"), output=schemas.SUGGESTIONS),
    Prompt("profile_summary", "Write the profile summary", "library",
           "You click Update on the profile page.", ("library",), output=schemas.PROFILE),
    Prompt("extract_job", "Read a job posting", "evaluate",
           "You add a job or click Analyze again. Pulls out company, dates, requirements and key terms.",
           ("today", "source", "link", "posting"), output=schemas.EXTRACT_JOB),
    Prompt("match_job", "Match you to a job", "evaluate",
           "Right after the posting is read. Rates your evidence for each requirement and plans the resume.",
           ("profile", "library", "job"), output=schemas.MATCH),
    Prompt("rating_repair", "Fix missing ratings (retry)", "evaluate",
           "Only when a match or resume review returns missing or duplicate ratings. Sent once, after the original prompt.",
           ("prompt", "problems", "expected")),
    Prompt("tailor_resume", "Write the resume", "make",
           "You generate a resume, and again for each revision.",
           ("words", "bullets", "skill_lines", "layout", "plan", "revision", "library", "job"), output=schemas.RESUME),
    Prompt("shorten_resume", "Shorten the resume to one page", "make",
           "You click Shorten with AI, after an exported PDF has more than one page.",
           ("pages", "job", "plan", "target_words", "content"), output=schemas.RESUME),
    Prompt("review_resume", "Review the resume", "make",
           "You review a resume. Independent of your library; also scores your base resume, to compare.",
           ("job", "resume"), output=schemas.REVIEW),
    Prompt("verify_resume", "Check resume claims", "make",
           "Part of every resume review. Checks each claim against your confirmed library.",
           ("library", "citations", "resume"), output=schemas.VERIFY),
    Prompt("cover_letter", "Write the cover letter", "make",
           "You generate a cover letter (after the resume is approved).",
           ("name", "today", "job", "resume", "library", "context"), output=schemas.COVER_LETTER),
    Prompt("review_letter", "Review the cover letter", "make",
           "You review a cover letter.", ("job", "resume", "library", "context", "letter"), output=schemas.LETTER_REVIEW),
    Prompt("suggest_questions", "Suggest interview questions", "apply",
           "You ask for likely interview questions.", ("library", "job"), output=schemas.QUESTIONS),
    Prompt("draft_answer", "Draft an interview answer", "apply",
           "You ask the AI to draft an answer to one question.", ("kind", "question", "library", "job"), output=schemas.ANSWER),
    Prompt("truth_rules", "Truth rules", "shared", "Included wherever {{truth_rules}} appears."),
    Prompt("extract_evidence", "How to write achievements", "shared", "Included wherever {{extract_evidence}} appears."),
    Prompt("suggestion_rules", "What to suggest for an entry", "shared", "Included wherever {{suggestion_rules}} appears."),
    Prompt("evidence_scale", "Evidence rating scale (0–4)", "shared", "Included wherever {{evidence_scale}} appears."),
]}
SHARED = tuple(k for k, p in PROMPTS.items() if p.group == "shared")

VARIABLES = {
    "where": "What kind of document it is, for example \"a page from the user's Lark Wiki\".",
    "title": "The title of the document or page.",
    "document": "The document's full text.",
    "folder": "The project folder's name.",
    "entry": "This entry, field by field (JSON). Without the fields for the letter and interview only or for you only.",
    "before": "Suggestions this entry already had: the ones you skipped and the ones that still wait (JSON).",
    "course": "The course name, school and term from the course setup.",
    "projects": "The ticked project folders, which are read separately.",
    "documents": "The course's documents outside the ticked folders: .md, .txt, .pdf and .docx text, at most 60,000 characters.",
    "library": "Your confirmed library entries, with their IDs and stories. Only fields that this step may see.",
    "today": "Today's date.",
    "source": "Where you found the job, or \"unknown\".",
    "link": "The job's link, or \"none\".",
    "posting": "The job posting text.",
    "profile": "Your profile summary, or \"(none yet)\".",
    "job": "The job: company, title, location, type, key terms, requirements and the full posting.",
    "prompt": "The original prompt that returned faulty ratings.",
    "problems": "What was wrong: missing, duplicated or unexpected IDs.",
    "expected": "The IDs each field must contain.",
    "words": "Word budget measured from your base resume.",
    "bullets": "Bullet budget measured from your base resume.",
    "skill_lines": "Number of skill lines in your base resume.",
    "layout": "This application's layout choices (JSON).",
    "plan": "The resume plan from the match (JSON).",
    "revision": "What to change in a revision (JSON; empty for a first draft).",
    "pages": "How many pages the resume fills now.",
    "target_words": "85% of the word budget.",
    "content": "The current resume content (JSON).",
    "resume": "The resume text (for letters: your approved resume).",
    "citations": "Which entries and requirements each resume bullet says it uses (JSON).",
    "name": "Your name, from the top of your resume.",
    "context": "Personal notes and employer material you chose for this application (JSON).",
    "letter": "The cover letter text.",
    "kind": "The question type, for example behavioral or technical.",
    "question": "The interview question.",
}

class PromptError(RuntimeError):
    """A saved prompt can't be filled in (for example, it has an unknown placeholder)."""


# ------------------------------------------------------------------ storage


@cache
def default(key: str) -> str:
    text = (DEFAULTS_DIR / f"{key}.txt").read_text(encoding="utf-8")
    return text[:-1] if text.endswith("\n") else text


def text(key: str) -> str:
    """The text in use: the user's edited copy, or the default."""
    row = db.one("SELECT content FROM prompts WHERE key = ?", (key,))
    return row["content"] if row else default(key)


def problems(key: str, content: str) -> list[str]:
    """Why this text can't be saved for this prompt (empty when it can)."""
    p = PROMPTS[key]
    found = set(PLACEHOLDER.findall(content))
    allowed = set(p.variables) | (set() if p.group == "shared" else set(SHARED))
    errors = []
    if not content.strip():
        errors.append("The prompt is empty.")
    unknown = sorted(found - allowed)
    if unknown:
        errors.append("Unknown placeholder: " + ", ".join("{{%s}}" % u for u in unknown) + ".")
    missing = [v for v in p.variables if v not in found]
    if missing:
        errors.append("Keep " + ", ".join("{{%s}}" % m for m in missing) + ": the AI needs this data.")
    return errors


def save(key: str, content: str) -> None:
    if key not in PROMPTS:
        raise ValueError("Unknown prompt.")
    content = content.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    errors = problems(key, content)
    if errors:
        raise ValueError(" ".join(errors))
    if content == default(key):
        restore(key)
        return
    db.execute(
        "INSERT INTO prompts (key, content, default_hash, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET content = excluded.content, default_hash = excluded.default_hash, "
        "updated_at = excluded.updated_at",
        (key, content, _hash(default(key)), db.now()),
    )


def restore(key: str) -> None:
    db.execute("DELETE FROM prompts WHERE key = ?", (key,))


def overview() -> list[dict[str, Any]]:
    """Every prompt with its text, default and status, in Guide-page order."""
    edits = {r["key"]: r for r in db.query("SELECT * FROM prompts")}
    rows = []
    for key, p in PROMPTS.items():
        edit = edits.get(key)
        current = edit["content"] if edit else default(key)
        rows.append({
            "key": key, "title": p.title, "group": p.group, "group_label": GROUPS[p.group], "when": p.when,
            "text": current, "default": default(key), "edited": bool(edit),
            "updated_at": edit["updated_at"] if edit else "",
            "newer_default": bool(edit) and edit["default_hash"] != _hash(default(key)),
            "variables": [(v, VARIABLES[v]) for v in p.variables],
            "words": len(current.split()),
            "output": schemas.outline(p.output) if p.output else "",
            "output_fields": len(p.output["properties"]) if p.output else 0,
        })
    for row in rows:
        if row["group"] == "shared":
            row["used_in"] = [r["title"] for r in rows
                              if r["group"] != "shared" and row["key"] in PLACEHOLDER.findall(r["text"])]
    return rows


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- rendering


def render(key: str, **values: Any) -> str:
    """Fill the prompt's placeholders. Data is inserted once and never scanned again."""
    p = PROMPTS[key]
    if set(values) != set(p.variables):
        raise TypeError(f"{key} needs {sorted(p.variables)}, got {sorted(values)}")
    data = {name: str(value) for name, value in values.items()}

    def fill(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in data:
            return data[name]
        if name in SHARED and p.group != "shared":
            return text(name)
        raise PromptError(f'The prompt "{p.title}" has an unknown placeholder {{{{{name}}}}}. '
                          "Fix it or restore the default on the Guide page.")

    return PLACEHOLDER.sub(fill, text(key))


# ------------------------------------------------------- data shown to the AI


# The first word of an entry's line follows its resume section, so a rule about courses holds for the user's own types too.
SECTION_WORD = {"experience": "work", "projects": "project", "coursework": "course", "education": "education", "backs": "other"}


def visible_fields(entry: dict[str, Any], letter: bool = False) -> list[dict[str, Any]]:
    """The only place that decides who sees which field. letter: the cover letter and interview steps, which also get
    the fields marked "letter". A field marked "me" and a link are never in any prompt."""
    allowed = ("all", "letter") if letter else ("all",)
    return [f for f in entry["fields_list"] if f["seen_by"] in allowed and f["field_type"] != "link"]


def format_entries(entries: list[dict[str, Any]], letter: bool = False) -> str:
    """Render library entries as text the AI can cite by id, with the fields that this step may see.

    letter: also the stories about no entry. Missing information, sources and achievements that aren't confirmed are in
    none of these prompts.
    """
    blocks = []
    for e in entries:
        fields = {f["id"]: f for f in visible_fields(e, letter)}
        head = {key: fields.pop(key)["value"] for key in ("organization", "location", "dates") if key in fields}
        word = SECTION_WORD[e["section"]] + ("" if e["built_in"] else f" ({e['type_name']})")
        line = f"[Entry {e['id']}] {word}: {e['title']}"
        if "organization" in head:
            line += f" — {head['organization']}"
        if "location" in head:
            line += f" ({head['location']})"
        if "dates" in head:
            line += f", {head['dates']}"
        lines = [line]
        for f in fields.values():
            if f["field_type"] == "skills":
                lines.append("Skills and tools: " + ", ".join(f["value"]))
            elif f["field_type"] == "achievements":  # on one line, so a quote across two lines can still be found
                lines += ["Achievement " + db.dumps({**a, "text": " ".join(a["text"].split())})
                          for a in f["value"] if a["confirmed"]]
            elif f["field_type"] == "lessons":
                lines += [f"{f['name']}: {x['text']}" for x in f["value"]]
            elif f["id"] in config.PER_LINE:
                lines.append(f"{f['name']}:\n" + "\n".join(f"- {x}" for x in f["value"].splitlines() if x.strip()))
            else:
                lines.append(f"{f['name']}: {f['value']}")
        lines += [f"Story — {s['title']}: {s['text']}" for s in e["stories_list"]]
        blocks.append("\n".join(lines))
    if letter:
        blocks += [f"[Story about no entry] {s['title']}: {s['text']}"
                   for s in db.query("SELECT title, text FROM stories WHERE entry_id IS NULL ORDER BY id")]
    return "\n\n".join(blocks) or "(The library has no confirmed entries yet.)"


def _job_block(job: dict[str, Any]) -> str:
    keywords = db.loads(job.get("keywords"), [])
    return (
        f"Company: {job.get('company') or '(unknown)'}\n"
        f"Job title: {job.get('title') or '(unknown)'}\n"
        f"Location: {job.get('location') or '(unknown)'}\n"
        f"Job type: {job.get('job_type') or '(unknown)'}\n"
        f"Key terms from the posting: {', '.join(keywords) if keywords else '(none extracted)'}\n\n"
        f"Requirements: {db.dumps(job.get('requirements_list', []))}\n"
        f"Job description:\n<<<\n{job['description']}\n>>>"
    )


# ------------------------------------------------------------ prompt builders


def structure_document(where: str, title: str, text: str) -> str:
    return render("structure_document", where=where, title=title, document=text)


def read_project(folder_name: str) -> str:
    return render("read_project", folder=folder_name)


def read_course(course: str, projects: list[str], documents: str) -> str:
    return render("read_course", course=course, projects=", ".join(f"{p}/" for p in projects) or "none",
                  documents=documents)


def _lines(values: list[dict[str, Any]]) -> str:
    """One JSON object per line, so the AI sees each text exactly as it is saved."""
    return "\n".join(db.dumps(v) for v in values) or "(nothing)"


def suggest_from_text(title: str, entry: list[dict[str, Any]], before: list[dict[str, Any]], text: str) -> str:
    return render("suggest_from_text", title=title, entry=_lines(entry), before=_lines(before), document=text)


def suggest_from_folder(folder_name: str, entry: list[dict[str, Any]], before: list[dict[str, Any]]) -> str:
    return render("suggest_from_folder", folder=folder_name, entry=_lines(entry), before=_lines(before))


def profile_summary(entries: list[dict[str, Any]]) -> str:
    return render("profile_summary", library=format_entries(entries))


def extract_job(description: str, source: str, url: str, today: str) -> str:
    return render("extract_job", today=today, source=source or "unknown", link=url or "none", posting=description)


def match_job(job: dict[str, Any], entries: list[dict[str, Any]], profile: str) -> str:
    return render("match_job", profile=profile or "(none yet)", library=format_entries(entries), job=_job_block(job))


def rating_repair(prompt: str, problems: list[str], expected: dict[str, list[str]]) -> str:
    return render("rating_repair", prompt=prompt, problems="\n".join(problems), expected=expected)


def tailor_resume(job: dict[str, Any], entries: list[dict[str, Any]], budget: dict[str, int]) -> str:
    return render(
        "tailor_resume",
        words=budget["words"], bullets=budget["bullets"], skill_lines=budget["skill_lines"],
        layout=db.dumps(job.get("layout", {})), plan=db.dumps(job.get("plan", [])),
        revision=db.dumps(job.get("revision", {})), library=format_entries(entries), job=_job_block(job),
    )


def shorten_resume(content: dict[str, Any], pages: int, budget: dict[str, int], job: dict) -> str:
    return render("shorten_resume", pages=pages, job=_job_block(job), plan=db.dumps(job.get("plan", [])),
                  target_words=int(budget["words"] * 0.85), content=json.dumps(content, ensure_ascii=False, indent=1))


def cover_letter(job, entries, name, today, approved, context):
    return render("cover_letter", name=name, today=today, job=_job_block(job), resume=approved,
                  library=format_entries(entries, letter=True), context=db.dumps(context))


def review_resume(job, text):
    return render("review_resume", job=_job_block(job), resume=text)


def verify_resume(text, entries, citations):
    return render("verify_resume", library=format_entries(entries), citations=db.dumps(citations), resume=text)


def review_letter(job, text, resume, context, entries):
    return render("review_letter", job=_job_block(job), resume=resume, library=format_entries(entries, letter=True),
                  context=db.dumps(context), letter=text)


def draft_answer(question: str, kind: str, job: dict[str, Any], entries: list[dict[str, Any]]) -> str:
    return render("draft_answer", kind=kind, question=question, library=format_entries(entries, letter=True),
                  job=_job_block(job))


def suggest_questions(job: dict[str, Any], entries: list[dict[str, Any]]) -> str:
    return render("suggest_questions", library=format_entries(entries, letter=True), job=_job_block(job))


def connection_test() -> str:
    return render("connection_test")
