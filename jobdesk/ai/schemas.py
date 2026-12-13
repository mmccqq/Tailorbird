"""JSON schemas for each AI task's structured result."""

from __future__ import annotations

STR = {"type": "string"}
STR_LIST = {"type": "array", "items": STR}
INT_LIST = {"type": "array", "items": {"type": "integer"}}
NULLABLE_DATE = {"type": ["string", "null"], "description": "ISO date YYYY-MM-DD, or null"}


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required if required is not None else list(properties),
        "additionalProperties": False,
    }


STORY = _obj({"title": STR, "situation": STR, "task": STR, "action": STR, "result": STR})

ENTRY = _obj(
    {
        "type": {"type": "string", "enum": ["work", "project", "course", "education", "other"]},
        "title": STR,
        "organization": STR,
        "location": STR,
        "dates": STR,
        "what_i_did": STR,
        "results": STR_LIST,
        "skills": STR_LIST,
        "stories": {"type": "array", "items": STORY},
        "summary": STR,
        "gaps": STR_LIST,
    }
)

STRUCTURE_DOC = _obj({"entries": {"type": "array", "items": ENTRY}})

PROJECT = _obj({"entry": ENTRY, "files_consulted": STR_LIST})

PROFILE = _obj({"summary": STR, "gaps": STR_LIST})

EXTRACT_JOB = _obj(
    {
        "company": STR,
        "title": STR,
        "location": STR,
        "job_type": {
            "type": "string",
            "enum": ["co-op", "internship", "full-time", "part-time", "contract", "unknown"],
        },
        "posting_date": _obj({"date": NULLABLE_DATE, "evidence": STR}),
        "deadline": _obj({"date": NULLABLE_DATE, "evidence": STR}),
        "keywords": STR_LIST,
    }
)

MATCH = _obj(
    {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "summary": STR_LIST,
        "met": {"type": "array", "items": _obj({"requirement": STR, "evidence": STR})},
        "partial": {"type": "array", "items": _obj({"requirement": STR, "gap": STR})},
        "missing": {
            "type": "array",
            "items": _obj(
                {
                    "requirement": STR,
                    "importance": {"type": "string", "enum": ["required", "preferred"]},
                    "how_to_address": STR,
                }
            ),
        },
        "deal_breakers": STR_LIST,
        "recommendation": {"type": "string", "enum": ["apply", "apply_after_tailoring", "skip"]},
        "relevant_entry_ids": INT_LIST,
    }
)

RESUME = _obj(
    {
        "summary": STR,
        "skills": {"type": "array", "items": _obj({"category": STR, "items": STR})},
        "projects": {
            "type": "array",
            "items": _obj({"name": STR, "role": STR, "tech": STR, "bullets": STR_LIST}),
        },
        "experience": {
            "type": "array",
            "items": _obj({"title": STR, "company": STR, "location": STR, "dates": STR, "bullets": STR_LIST}),
        },
        "used_entry_ids": INT_LIST,
        "notes": STR,
    }
)

COVER_LETTER = _obj({"greeting": STR, "paragraphs": STR_LIST, "closing": STR})

ANSWER = _obj({"answer": STR, "used_entry_ids": INT_LIST, "notes": STR})

QUESTIONS = _obj(
    {
        "questions": {
            "type": "array",
            "items": _obj(
                {
                    "question": STR,
                    "kind": {"type": "string", "enum": ["behavioral", "technical", "other"]},
                    "why": STR,
                }
            ),
        }
    }
)

CONNECTION_TEST = _obj({"reply": STR})
