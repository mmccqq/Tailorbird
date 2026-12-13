"""Prompt builders. Each returns the full text sent to `claude -p` on stdin."""

from __future__ import annotations

import json
from typing import Any

from .. import db

TRUTH_RULES = """Rules you must follow:
- Use only facts that appear in the material below. Never invent employers, job titles, dates, degrees, skills, tools, numbers or results.
- If a fact is missing, leave that field empty (or say so in the notes). Do not guess.
- Write in clear, plain English."""


def format_entries(entries: list[dict[str, Any]]) -> str:
    """Render library entries as text the AI can cite by id."""
    if not entries:
        return "(The library has no confirmed entries yet.)"
    blocks = []
    for e in entries:
        head = f"[Entry {e['id']}] {e['type']}: {e['title']}"
        if e.get("organization"):
            head += f" — {e['organization']}"
        if e.get("location"):
            head += f" ({e['location']})"
        if e.get("dates"):
            head += f", {e['dates']}"
        lines = [head]
        if e.get("what_i_did"):
            lines.append(f"What I did: {e['what_i_did']}")
        results = db.loads(e.get("results"), [])
        if results:
            lines.append("Results:\n" + "\n".join(f"- {r}" for r in results))
        skills = db.loads(e.get("skills"), [])
        if skills:
            lines.append("Skills and tools: " + ", ".join(skills))
        for story in db.loads(e.get("stories"), []):
            lines.append(
                f"Story — {story.get('title', '')}: Situation: {story.get('situation', '')} "
                f"Task: {story.get('task', '')} Action: {story.get('action', '')} Result: {story.get('result', '')}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _job_block(job: dict[str, Any]) -> str:
    keywords = db.loads(job.get("keywords"), [])
    return (
        f"Company: {job.get('company') or '(unknown)'}\n"
        f"Job title: {job.get('title') or '(unknown)'}\n"
        f"Location: {job.get('location') or '(unknown)'}\n"
        f"Job type: {job.get('job_type') or '(unknown)'}\n"
        f"Key terms from the posting: {', '.join(keywords) if keywords else '(none extracted)'}\n\n"
        f"Job description:\n<<<\n{job['description']}\n>>>"
    )


def structure_document(kind: str, title: str, text: str) -> str:
    where = {"lark": "a page from the user's Lark Wiki", "resume": "the user's current resume", "manual": "notes the user pasted"}.get(
        kind, "a document about the user"
    )
    return f"""You are building a personal library of one job seeker's experience. Below is {where}, titled "{title}".

Turn it into library entries. One document may describe one item or several (for example, a resume lists several jobs, projects and degrees). Make one entry per job, project, course, degree or other experience. If the document lists general skills that aren't tied to one item (for example a "Skills" section), also add one entry of type "other" titled "Skills" whose skills list contains every one of them, keeping their exact names.

For each entry:
- type: work, project, course, education or other.
- title: the role, project name, course name or degree. organization: the company, school or context. location and dates exactly as written.
- what_i_did: a factual description in the user's first-person voice ("I built…"), using only what the document says.
- results: outcomes, keeping every number exactly as written. Empty list if none are stated.
- skills: skills, tools and technologies the document connects to this item.
- stories: STAR stories (situation, task, action, result) only when the document actually describes one. Otherwise an empty list.
- summary: one or two sentences.
- gaps: what is missing and worth adding, for example "no dates", "results have no numbers", "no STAR story", "role in the project is unclear".

{TRUTH_RULES}

Document:
<<<
{text}
>>>"""


def read_project(folder_name: str) -> str:
    return f"""You are in the folder of one of the user's projects ("{folder_name}"). Read it and write one library entry about the project.

How to read:
- Start with the most informative files: README files, docs, notes, reports, then the main source files and configuration (package.json, pyproject.toml, Dockerfile, etc.). Use Glob to see the structure first.
- Skip dependencies and build output (node_modules, .venv, dist, build, .git). Never read secret files (.env, keys, credentials); those reads are blocked anyway.
- Stop when you understand the project well; you do not need to read every file.

The entry:
- type must be "project". title: the project's name. organization: the context if stated (personal project, a course, a company).
- what_i_did: what the project does and how it is built, in the user's first-person voice ("I built…"). If the files don't say who did what, describe the project without claiming a specific role, and add a gap "role in the project is not stated".
- results: only outcomes stated in the files (test counts, metrics, users, performance numbers). Keep numbers exactly.
- skills: the languages, frameworks, services and tools the project really uses.
- stories: a STAR story only if the files describe a problem and how it was solved.
- dates: only if a file states them.
- gaps: what is missing that would help a resume (results, dates, role, a STAR story).
- files_consulted: the relative paths of the files you read.

{TRUTH_RULES}"""


def profile_summary(entries: list[dict[str, Any]]) -> str:
    return f"""Below is a job seeker's confirmed library of experience. Write:
- summary: a 3-4 sentence profile of the person (background, strongest skills, what kinds of roles fit).
- gaps: the most useful things missing from the library overall (for example missing results with numbers, missing STAR stories, unclear dates), at most 8.

{TRUTH_RULES}

Library:
{format_entries(entries)}"""


def extract_job(description: str, source: str, url: str, today: str) -> str:
    return f"""Extract the details of this job posting. Today's date is {today}.

Fields:
- company, title (the exact job title as written), location (city/region and on-site/hybrid/remote if stated).
- job_type: co-op, internship, full-time, part-time, contract, or unknown.
- posting_date: when the job was posted. Use a date only if the text states one, or a relative phrase such as "posted 2 weeks ago" (convert it to an ISO date using today's date and say so in the evidence). Otherwise date must be null. Never use today's date as a guess.
- deadline: the application deadline only if the text states it. Work terms, start dates and "apply by end of term" without a date are not deadlines. Otherwise null.
- evidence: quote the words you used, or say "not stated".
- keywords: 10-25 of the most important skills, tools, qualifications and phrases, written exactly as they appear in the posting, most important first.

Source: {source or 'unknown'}
Link: {url or 'none'}

Posting:
<<<
{description}
>>>"""


def match_job(job: dict[str, Any], entries: list[dict[str, Any]], profile: str) -> str:
    return f"""Act as an experienced technical recruiter. Judge how well this candidate fits the job, using only the candidate's library below.

Scoring guide (0-100):
- 80-100: strong fit, very likely to get an interview.
- 65-79: good fit, worth applying.
- 50-64: partial fit; apply only with a carefully tailored resume.
- 35-49: weak fit; important gaps.
- under 35: poor fit.
Most candidates land between 40 and 65. Weight required qualifications more than nice-to-haves, credit transferable experience, and don't penalize skills the job doesn't ask for.

Return:
- score.
- summary: 3-4 bullet points, one short sentence each, without bullet characters: the overall fit, the biggest strength, the main gap, and what to do about it.
- met: requirements the candidate meets, with evidence that names the library entry (e.g. "Entry 12: …").
- partial: requirements only partly met, and what is lacking.
- missing: requirements not met, whether each is required or preferred, and how to address it honestly (a course, a project, wording in the resume).
- deal_breakers: requirements that could disqualify the candidate on their own (degree level, work authorization, location or on-site rules, co-op term dates, a mandatory certification) where the library shows a conflict or no evidence. Empty list if none.
- recommendation: apply, apply_after_tailoring, or skip.
- relevant_entry_ids: the library entries most useful for this job, most relevant first.

{TRUTH_RULES}

Candidate profile: {profile or '(none yet)'}

Candidate library:
{format_entries(entries)}

Job:
{_job_block(job)}"""


def tailor_resume(
    job: dict[str, Any], entries: list[dict[str, Any]], guide: str, budget: dict[str, int]
) -> str:
    return f"""Write the content of a one-page resume tailored to this job. The layout is fixed (it comes from the user's own Word resume); you only provide the text.

Sections you fill:
- summary: 2-3 sentences.
- skills: lines of {{category, items}}; short category names (one word if possible) and comma-separated items. Each line must fit on one printed line: at most about 60 characters of items (roughly 6-8 short items). Put the skills this job asks for first, but only skills that appear in the library.
- projects: name, role (e.g. "Full-Stack Developer | Personal Project"), tech (the 4-6 technologies most relevant to this job, comma-separated, so the header fits on one line), bullets.
- experience: title, company, location, dates, bullets. Copy title, company, location and dates exactly as the library states them. List jobs most recent first.
- In bullets, wrap one short key phrase in **double asterisks** to make it bold.
- used_entry_ids: the library entries you used. notes: anything the user should know (for example, a requirement you could not support with the library).

Length budget (the original resume fills exactly one page with this much): about {budget['words']} words in total across summary, skills and bullets, about {budget['bullets']} bullets, {budget['skill_lines']} skill lines. Stay at or under this budget.

The user's resume rules:
{guide}

{TRUTH_RULES}

Library:
{format_entries(entries)}

Job:
{_job_block(job)}"""


def shorten_resume(content: dict[str, Any], pages: int, budget: dict[str, int]) -> str:
    return f"""This resume content renders to {pages} pages, but it must fit on one page. Shorten it.

- Remove the least relevant bullets first, then tighten wording. Aim for about {int(budget['words'] * 0.85)} words in total.
- Keep every fact exactly as it is; don't add anything new.
- Keep the same structure and the **bold** markers.

Current content (JSON):
{json.dumps(content, ensure_ascii=False, indent=1)}"""


def cover_letter(
    job: dict[str, Any], entries: list[dict[str, Any]], guide: str, name: str, today: str
) -> str:
    return f"""Write a cover letter from {name or 'the candidate'} for this job. Today's date is {today}.

Return the greeting (e.g. "Dear Hiring Manager," unless the posting names a person), the body paragraphs, and the closing line (e.g. "Sincerely,"). Do not include the address header, date or signature name; the app adds those.

The user's cover letter rules:
{guide}

{TRUTH_RULES}

Library:
{format_entries(entries)}

Job:
{_job_block(job)}"""


def draft_answer(question: str, kind: str, job: dict[str, Any], entries: list[dict[str, Any]], guide: str) -> str:
    return f"""Draft the candidate's answer to this {kind} interview question, in the candidate's first-person voice, for an interview for the job below.

Question: {question}

Pick the best matching example from the library. Put which entries you used in used_entry_ids. If the library has no good example, write the best honest answer you can and explain what is missing in the notes.

The user's interview answer rules:
{guide}

{TRUTH_RULES}

Library:
{format_entries(entries)}

Job:
{_job_block(job)}"""


def suggest_questions(job: dict[str, Any], entries: list[dict[str, Any]]) -> str:
    return f"""List 8 interview questions this candidate is likely to be asked for the job below: a mix of behavioral questions and technical questions based on the posting's requirements, plus questions about gaps in the candidate's background. For each, give the kind and one sentence on why it is likely.

Library:
{format_entries(entries)}

Job:
{_job_block(job)}"""
