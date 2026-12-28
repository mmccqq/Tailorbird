"""Paths, default settings and the built-in types of library entries.

Everything the app stores lives in DATA_DIR (the SQLite database and the
resume template). Generated application files go to the folder set in
Settings, which defaults to an `applications` folder next to this project.
"""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
APP_DIR = PACKAGE_DIR.parent  # .../Job_hunting/jobdesk
WORKSPACE_DIR = APP_DIR.parent  # .../Job_hunting

DATA_DIR = Path(os.environ.get("JOBDESK_DATA_DIR", APP_DIR / "data"))
HOST = "127.0.0.1"
PORT = int(os.environ.get("JOBDESK_PORT", "8765"))
COPY_LABEL = os.environ.get("JOBDESK_LABEL", "").strip()  # tells a second copy, such as "dev", from the real app


def db_path() -> Path:
    return DATA_DIR / "jobdesk.db"


def template_path() -> Path:
    return DATA_DIR / "resume_template.docx"


def scratch_dir() -> Path:
    """Empty working folder for AI calls that don't read any project."""
    path = DATA_DIR / "ai-scratch"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _default_base_resume() -> str:
    docs = sorted(WORKSPACE_DIR.glob("*.docx"))
    return str(docs[0]) if docs else ""


def default_settings() -> dict[str, str]:
    return {
        "applications_dir": str(WORKSPACE_DIR / "applications"),
        "base_resume_path": _default_base_resume(),
        "claude_path": "",
        "model": "claude-opus-5-5",
        "effort": "high",
        "lark_domain": "https://open.larksuite.com",
        "lark_app_id": "",
        "lark_app_secret": "",
        "profile_summary": "",
        "profile_gaps": "[]",
    }


PER_LINE = ("results", "courses")  # fields that hold one item per line


def _field(ident: str, name: str, field_type: str = "text", seen_by: str = "all") -> dict[str, str]:
    return {"id": ident, "field_type": field_type, "name": name, "seen_by": seen_by}


def built_in_types() -> list[dict]:
    """The types a new library starts with (see services/entry_types.py). A field's id never changes: the app knows
    the field by it, so the user can rename "University" and it is still the organization."""
    title, location, dates = _field("title", "Title"), _field("location", "Location"), _field("dates", "Dates")
    organization, university = _field("organization", "Organization"), _field("organization", "University")
    summary, gpa = _field("summary", "Summary"), _field("gpa", "GPA")
    skills, achievements = _field("skills", "Skills", "skills"), _field("achievements", "Achievements", "achievements")
    return [
        {"key": "work", "name": "Work", "section": "experience", "show": True,
         "fields": [title, organization, location, dates, summary, skills, achievements]},
        {"key": "project", "name": "Project", "section": "projects", "show": True,
         "fields": [_field("title", "Name"), organization, summary, _field("background", "Project background"),
                    _field("results", "Results"), skills, achievements,
                    _field("lessons", "Lessons learned", "lessons", "letter"), _field("link", "Link", "link", "me")]},
        {"key": "course", "name": "Course", "section": "coursework", "show": True,
         "fields": [_field("title", "Course name"), university, dates, _field("topics", "Topics"), skills, achievements, gpa]},
        {"key": "education", "name": "Education", "section": "education", "show": True,
         "fields": [_field("title", "Major"), university, dates, gpa, _field("courses", "Courses")]},
        {"key": "other", "name": "Other", "section": "backs", "show": False, "fields": [title, summary, skills]},
    ]
