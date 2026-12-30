"""JSON schemas for each AI task's structured result."""

from __future__ import annotations

from .. import config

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


def array(item: dict) -> dict:
    return {"type": "array", "items": item}


def choice(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


def outline(schema: dict, indent: str = "") -> str:
    """An object's fields in plain words, one per line, for the Guide."""
    lines = []
    for name, field in schema["properties"].items():
        many = field.get("type") == "array"
        item = field["items"] if many else field
        shapes = item.get("anyOf") or [item] * ("properties" in item)
        if shapes:
            lines.append(f"{indent}{name}:" + (" a list of" if many else "") + (" any of these" if len(shapes) > 1 else ""))
            lines.append(f"\n{indent}  or\n".join(outline(shape, indent + "  ") for shape in shapes))
        else:
            lines.append(f"{indent}{name}: " + (f"a list of {_in_words(item)}s" if many else _in_words(item)))
    return "\n".join(lines)


def _in_words(field: dict) -> str:
    if "enum" in field:
        *first, last = field["enum"]
        return f"{', '.join(first)} or {last}" if first else last
    if "maximum" in field:
        return f"{field['minimum']} to {field['maximum']}"
    return field.get("description") or {"string": "text", "integer": "number"}[field["type"]]


REQUIREMENTS = array(_obj({"text": STR, "importance": choice("required", "preferred", "eligibility")}))
RATING = {"type": "integer", "minimum": 0, "maximum": 4}
EVIDENCE = array(_obj({"id": STR, "rating": RATING, "quote": STR, "reason": STR}))
ELIGIBILITY = array(_obj({"id": STR, "status": choice("confirmed", "unknown", "conflict"), "reason": STR}))
PLAN = array(_obj({"strength": STR, "section": STR, "requirements": STR_LIST, "entries": INT_LIST,
                   "achievements": STR_LIST, "words": {"type": "integer"}}))
CITATIONS = array(_obj({"bullet": STR, "entries": INT_LIST, "achievements": STR_LIST, "requirements": STR_LIST}))



def _entry(entry_type: dict) -> dict:
    """A new library entry of a built-in type: exactly its fields, but no link, because no AI step handles those."""
    fields = {f["id"]: STR_LIST if f["field_type"] != "text" or f["id"] in config.PER_LINE else STR
              for f in entry_type["fields"] if f["field_type"] != "link"}
    return _obj({"type": choice(entry_type["key"]), **fields, "stories": array(_obj({"title": STR, "text": STR})), "gaps": STR_LIST})


_ENTRIES = {t["key"]: _entry(t) for t in config.built_in_types()}

STRUCTURE_DOC = _obj({"entries": array({"anyOf": list(_ENTRIES.values())})})
PROJECT = _obj({"entry": _ENTRIES["project"], "files_consulted": STR_LIST})
COURSE = _obj({"entry": _ENTRIES["course"]})

SUGGESTIONS = _obj({
    "unclear": STR,
    "suggestions": array(_obj({"action": choice("add", "change"), "field": STR, "old": STR, "title": STR, "text": STR,
                               "quote": STR, "file": STR})),
    "files_consulted": STR_LIST,
})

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
        "requirements": REQUIREMENTS,
    }
)

MATCH = _obj(
    {
        "ratings": EVIDENCE,
        "eligibility": ELIGIBILITY,
        "plan": PLAN,
        "exclusion": STR,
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
        "citations": CITATIONS,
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

RESUME_DIMENSIONS = {"Technical depth": 15, "Achievements and impact": 15, "Relevance": 10,
                     "Clarity and readability": 10, "Professional positioning": 5, "Skill demonstration": 5}
LETTER_DIMENSIONS = {"Authenticity and motivation": 20, "Employer and role specificity": 20,
                     "Relevant achievement": 20, "Narrative coherence": 15, "Added context": 10,
                     "Clarity and voice": 10, "Mechanics": 5}


def dimensions(weights: dict) -> dict:
    return _obj({name: _obj({"rating": RATING, "reason": STR}) for name in weights})


PART = {"part": {"type": "string", "description": "where it is in the resume: Summary, Skills, Projects, Experience, Education, "
                 "the name of one project, the title and company of one job, or General for several of these"}}
TIPS = array(_obj({**PART, "text": STR}))
REVIEW = _obj({"ratings": EVIDENCE, "eligibility": ELIGIBILITY, "dimensions": dimensions(RESUME_DIMENSIONS),
               "suggestions": TIPS})
ISSUE = {"claim": STR, "source": STR, "problem": STR, "correction": STR}
ISSUES = array(_obj(ISSUE))
VERIFY = _obj({"issues": array(_obj({**PART, **ISSUE})), "opportunities": TIPS})
LETTER_REVIEW = _obj({"dimensions": dimensions(LETTER_DIMENSIONS), "strongest": STR, "generic": STR,
                      "revision": STR, "issues": ISSUES})
