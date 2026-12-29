"""Application preparation: paste a job, extract details, check duplicates, analyze the match."""

from __future__ import annotations

import re
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .. import db, tasks
from ..ai import prompts, schemas
from . import library, scoring

SOURCES = ["LinkedIn", "Company website", "Co-op portal", "Other"]
JOB_TYPES = ["co-op", "internship", "full-time", "part-time", "contract", "unknown"]
STAGE_LABELS = {
    "extracting": "Reading the posting",
    "review": "Check the details",
    "analyzing": "Analyzing the match",
    "analyzed": "Match ready",
    "tracked": "In tracker",
    "skipped": "Skipped",
    "error": "Needs attention",
}
RECOMMENDATION_LABELS = {"apply": "Apply", "apply_after_tailoring": "Apply after tailoring", "skip": "Skip"}


def clean_url(url: str) -> str:
    """The job link as a full http(s) address, or "" when it isn't a usable link.

    LinkedIn search pages (``/jobs/search/?currentJobId=123``) become the job's own page.
    """
    url = url.strip()
    if not url:
        return ""
    if "://" not in url:
        url = f"https://{url}"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or "." not in (parts.hostname or "") or " " in url:
        return ""
    if (parts.hostname or "").endswith("linkedin.com"):
        job_id = dict(parse_qsl(parts.query)).get("currentJobId", "")
        if job_id.isdigit():
            return f"https://www.linkedin.com/jobs/view/{job_id}/"
    return url


def guess_source(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host.endswith("linkedin.com"):
        return "LinkedIn"
    if any(part in host for part in ("symplicity", "12twenty", "joinhandshake", "orbiscommunications", "nuworks")):
        return "Co-op portal"
    return "Company website" if host else "Other"


def normalize_url(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    parts = urlsplit(url if "://" in url else f"https://{url}")
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(("utm_", "ref", "trk", "src"))]
    path = parts.path.rstrip("/")
    return urlunsplit(("https", parts.netloc.lower().removeprefix("www."), path, urlencode(query), ""))


def _norm_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def summary_points(summary: Any) -> list[str]:
    """The match summary as bullet points. Older analyses stored one paragraph; split it into sentences."""
    if isinstance(summary, list):
        return [str(s).strip() for s in summary if str(s).strip()]
    text = str(summary or "").strip()
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", text) if s] if text else []


def decorate_match(match: dict[str, Any] | None) -> dict[str, Any] | None:
    if match:
        match["summary"] = summary_points(match.get("summary"))
        match["recommendation_label"] = RECOMMENDATION_LABELS.get(match.get("recommendation", ""), "")
    return match


def decorate(job: dict[str, Any]) -> dict[str, Any]:
    job["unmatched"] = db.loads(job.get("requirement_warnings"), [])
    job["requirements_list"] = db.loads(job.get("requirements"), []) or []
    job["keywords_list"] = db.loads(job["keywords"], [])
    job["match_data"] = decorate_match(db.loads(job["match"], None))
    job["stage_label"] = STAGE_LABELS.get(job["stage"], job["stage"])
    return job


def get(job_id: int) -> dict[str, Any] | None:
    job = db.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    return decorate(job) if job else None


def list_open() -> list[dict[str, Any]]:
    """Jobs not yet in the tracker (being prepared, or skipped)."""
    rows = db.query("SELECT * FROM jobs WHERE stage != 'tracked' ORDER BY id DESC")
    return [decorate(r) for r in rows]


def check_new(description: str, url: str) -> tuple[str, str]:
    """The cleaned description and link of a new job; ValueError says what's wrong."""
    description = description.strip()
    if len(description) < 100:
        raise ValueError("Paste the full job description (at least a few sentences).")
    link = clean_url(url)
    if not link:
        raise ValueError("Add the job link: the web address of the posting, starting with https://.")
    return description, link


def create(description: str, url: str, source: str = "") -> int:
    description, link = check_new(description, url)
    stamp = db.now()
    job_id = db.execute(
        "INSERT INTO jobs (stage, description, url, source, created_at, updated_at) VALUES ('extracting', ?, ?, ?, ?, ?)",
        (description, link, source if source in SOURCES else guess_source(link), stamp, stamp),
    )
    tasks.enqueue("extract_job", "Read job posting", "job", job_id)
    return job_id


def find_by_url(url: str) -> list[dict[str, Any]]:
    """Saved jobs with the same link (ignoring tracking parameters)."""
    target = normalize_url(clean_url(url))
    if not target:
        return []
    return [decorate(r) for r in db.query("SELECT * FROM jobs ORDER BY id DESC") if normalize_url(r["url"]) == target]


def find_duplicates(job: dict[str, Any]) -> list[dict[str, Any]]:
    """Other saved jobs with the same link, or the same company and title."""
    dupes = []
    url = normalize_url(job.get("url") or "")
    company, title = _norm_text(job.get("company") or ""), _norm_text(job.get("title") or "")
    for other in db.query("SELECT * FROM jobs WHERE id != ? AND stage != 'extracting'", (job["id"],)):
        same_url = bool(url) and normalize_url(other["url"]) == url
        same_role = bool(company and title) and _norm_text(other["company"]) == company and _norm_text(other["title"]) == title
        if same_url or same_role:
            other = decorate(other)
            other["reason"] = "same link" if same_url else "same company and title"
            dupes.append(other)
    return dupes


def _valid_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


REVIEW_FIELDS = ("company", "title", "location", "job_type", "source", "url", "posting_date", "deadline")


def requirement_fields(job, form=None):
    form = form or {}
    return {kind: form.get("requirements_" + kind, "\n".join(
        " ".join(r["text"].split()) for r in job["requirements_list"] if r["importance"] == kind)).replace("\r\n", "\n")
        for kind in ("required", "preferred", "eligibility")}


def save_review(job_id: int, form: dict[str, str], analyze: bool = True) -> list[str]:
    """Save the checked details. Returns a list of problems (nothing is saved when there are any).

    The match analysis runs again only when asked, or when the job has none yet.
    """
    job = get(job_id)
    if job is None:
        return ["This job no longer exists."]
    company, title = form.get("company", "").strip(), form.get("title", "").strip()
    url = clean_url(form.get("url", ""))
    posting_date = _valid_date(form.get("posting_date"))
    deadline = _valid_date(form.get("deadline"))
    problems = []
    if not company:
        problems.append("Company is required.")
    if not title:
        problems.append("Job title is required.")
    if not url:
        problems.append("Job link is required: the web address of the posting, starting with https://.")
    if not posting_date:
        problems.append("Posting date is required. If the posting doesn't say, enter the date you found it.")
    if form.get("deadline", "").strip() and not deadline:
        problems.append("The deadline isn't a valid date. Leave it empty if there is none.")
    fields = requirement_fields(job, form)
    requirements = job["requirements"]
    warnings = job["requirement_warnings"]
    if fields != requirement_fields(job):
        items = [{"text": line.strip(), "importance": kind}
                 for kind, value in fields.items() for line in value.splitlines() if line.strip()]
        invalid = []
        requirements = db.dumps(scoring.requirements(items, job["description"], warnings=invalid))
        if invalid:
            problems.append("Copy each requirement from the posting on its own line. Could not locate: "
                            + " · ".join(item["text"] for item in invalid))
        if job["match_data"] and not analyze:
            problems.append("Use Save and analyze again when changing requirements.")
    if form.get("dismiss_unmatched") == "on":
        warnings = "[]"
    if problems:
        return problems
    source = form.get("source", "")
    db.execute(
        "UPDATE jobs SET company = ?, title = ?, location = ?, job_type = ?, source = ?, url = ?, posting_date = ?, "
        "deadline = ?, no_deadline = 0, requirements = ?, requirement_warnings = ?, updated_at = ? WHERE id = ?",
        (
            company,
            title,
            form.get("location", "").strip(),
            form.get("job_type", "unknown") if form.get("job_type") in JOB_TYPES else "unknown",
            source if source in SOURCES else guess_source(url),
            url,
            posting_date,
            deadline,
            requirements,
            warnings,
            db.now(),
            job_id,
        ),
    )
    if analyze or not job["match_data"]:
        reanalyze(job_id)
    return []


def reanalyze(job_id: int) -> None:
    """Queue the match analysis. A job already in the tracker stays there while it runs."""
    db.execute(
        "UPDATE jobs SET stage = CASE WHEN stage = 'tracked' THEN 'tracked' ELSE 'analyzing' END, error = '', "
        "updated_at = ? WHERE id = ?",
        (db.now(), job_id),
    )
    tasks.enqueue("match_job", "Analyze match", "job", job_id)


def retry_extraction(job_id: int) -> None:
    db.execute("UPDATE jobs SET stage = 'extracting', error = '' WHERE id = ?", (job_id,))
    tasks.enqueue("extract_job", "Read job posting", "job", job_id)


def skip(job_id: int) -> None:
    db.execute("UPDATE jobs SET stage = 'skipped', updated_at = ? WHERE id = ?", (db.now(), job_id))


def restore(job_id: int) -> None:
    job = get(job_id)
    if job:
        stage = "analyzed" if job["match_data"] else "review"
        db.execute("UPDATE jobs SET stage = ?, updated_at = ? WHERE id = ?", (stage, db.now(), job_id))


def why_kept(job_id: int) -> str:
    """Why a job can't be removed now, or "". Removing it would also remove its application."""
    if db.one("SELECT id FROM applications WHERE job_id = ?", (job_id,)):
        return "This job is in your tracker, so it was not removed."
    return "The AI is working on this job. Remove it when that is done." if tasks.active_for("job", job_id) else ""


def delete(job_id: int) -> None:
    if problem := why_kept(job_id):
        raise ValueError(problem)
    db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


def _job_failed(task: dict[str, Any], message: str) -> None:
    if task["kind"] == "extract_job":
        stage_sql = "'error'"
    else:  # keep a tracked job tracked, and keep showing an earlier analysis
        stage_sql = "CASE WHEN stage = 'tracked' THEN 'tracked' WHEN match IS NOT NULL THEN 'analyzed' ELSE 'review' END"
    db.execute(
        f"UPDATE jobs SET stage = {stage_sql}, error = ?, updated_at = ? WHERE id = ?", (message, db.now(), task["ref_id"])
    )


@tasks.register("extract_job", on_failure=_job_failed)
def _extract_job(task: dict[str, Any]) -> None:
    job = get(task["ref_id"])
    if job is None:
        return
    data = tasks.ai_call(
        task, prompts.extract_job(job["description"], job["source"], job["url"], db.today()), schemas.EXTRACT_JOB
    )
    warnings = []
    requirements = scoring.requirements(data.get("requirements", []), job["description"], warnings=warnings)
    posting, deadline = data.get("posting_date") or {}, data.get("deadline") or {}
    db.execute(
        "UPDATE jobs SET stage = 'review', company = ?, title = ?, location = ?, job_type = ?, posting_date = ?, "
        "posting_date_evidence = ?, deadline = ?, deadline_evidence = ?, keywords = ?, requirements = ?, requirement_warnings = ?, error = '', updated_at = ? WHERE id = ?",
        (
            data.get("company", ""),
            data.get("title", ""),
            data.get("location", ""),
            data.get("job_type", "unknown"),
            _valid_date(posting.get("date")),
            posting.get("evidence", ""),
            _valid_date(deadline.get("date")),
            deadline.get("evidence", ""),
            db.dumps(data.get("keywords", [])),
            db.dumps(requirements),
            db.dumps(warnings),
            db.now(),
            job["id"],
        ),
    )


@tasks.register("match_job", on_failure=_job_failed)
def _match_job(task: dict[str, Any]) -> None:
    job = get(task["ref_id"])
    if job is None:
        return
    entries = library.confirmed_entries()
    if not entries:
        raise ValueError("The library has no confirmed entries yet. Confirm entries on the Library page, then analyze again.")
    if job["requirements"] == "null":
        extracted = tasks.ai_call(task, prompts.extract_job(job["description"], job["source"], job["url"], db.today()),
                                  schemas.EXTRACT_JOB, call_kind="extract_job")
        warnings = []
        job["requirements_list"] = scoring.requirements(extracted.get("requirements", []), job["description"],
                                                       warnings=warnings)
        db.execute("UPDATE jobs SET requirements=?, requirement_warnings=? WHERE id=?",
                   (db.dumps(job["requirements_list"]), db.dumps(warnings), job["id"]))
    data = scoring.rated_call(task, prompts.match_job(job, entries, ""), schemas.MATCH,
                               job["requirements_list"], prompts.format_entries(entries), "candidate")
    data["plan"] = [scoring.valid_sources(item, entries, job["requirements_list"]) for item in data.get("plan", [])]
    data["posting_hash"] = library.content_hash(prompts._job_block(job))
    data["evidence_hash"] = library.content_hash(prompts.format_entries(entries))
    known = {e["id"] for e in entries}
    data["relevant_entry_ids"] = [i for i in data.get("relevant_entry_ids", []) if i in known]
    db.execute(
        "UPDATE jobs SET stage = CASE WHEN stage = 'tracked' THEN 'tracked' ELSE 'analyzed' END, match = ?, error = '', "
        "updated_at = ? WHERE id = ?",
        (db.dumps(data), db.now(), job["id"]),
    )
