"""Paths and default settings.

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
        "lark_space": "",
        "lark_wiki_url": "",
        "project_folders": "[]",
        "profile_summary": "",
        "profile_gaps": "[]",
    }
