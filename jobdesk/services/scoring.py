"""Shared evidence scale. The model supplies reasons and quotes, never the total."""
from __future__ import annotations

import re
from collections import Counter
from statistics import mean

from .. import tasks
from ..ai import schemas

GROUPS = {"required": ("Required qualifications", 30), "preferred": ("Preferred qualifications", 10)}


PUNCTUATION = str.maketrans({
    **dict.fromkeys("‘’ʼ＇", "'"),
    **dict.fromkeys("‐‑‒–—−", "-"),
    **dict.fromkeys("“”", '"'),
})


def normalize(text):
    return re.sub(r"\s+", " ", text.translate(PUNCTUATION)).strip().casefold()


def _posting_quote(text, posting):
    # Preserve the original substring. Only tolerate optional commas before conjunctions.
    words = text.translate(PUNCTUATION).split()
    parts = []
    for word in words:
        if parts and word.casefold() in {"or", "and"}:
            parts[-1] = parts[-1].removesuffix(",") + ",?"
        parts.append(re.escape(word))
    pattern = r"\s+".join(parts)
    # A skill such as Java must not match the start of JavaScript.
    if text[0].isalnum():
        pattern = r"(?<!\w)" + pattern
    if text[-1].isalnum():
        pattern += r"(?!\w)"
    found = re.search(pattern, posting.translate(PUNCTUATION), re.I)
    return posting[found.start():found.end()] if found else ""


def requirements(items, posting, *, warnings=None):
    result = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            item = {}
        text = str(item.get("text") or "").strip()
        importance = item.get("importance")
        quote = _posting_quote(text, posting) if text else ""
        if not quote or importance not in (*GROUPS, "eligibility"):
            if warnings is not None:
                warnings.append({"text": text or "(empty quotation)", "importance": str(importance or "unknown")})
            continue
        key = normalize(quote)
        if key in seen:
            continue
        result.append({"id": f"R{len(result)+1}", "text": quote, "importance": importance})
        seen.add(key)
    return result


def evidence_ids(entries):
    return {e["id"]: {a["id"] for a in e["achievements_list"] if a["confirmed"]} for e in entries}


def valid_sources(item, entries, requirements):
    known = evidence_ids(entries)
    ids = [i for i in item.get("entries", []) if i in known]
    allowed = {a for i in ids for a in known[i]}
    return {**item, "entries": ids, "achievements": [a for a in item.get("achievements", []) if a in allowed],
            "requirements": [r["id"] for r in requirements if r["id"] in item.get("requirements", [])]}


def _rating(row):
    if type(row.get("rating")) is not int or not 0 <= row["rating"] <= 4 or not row["reason"].strip():
        raise ValueError("The reviewer returned an invalid rating or missing reason.")
    return row["rating"]


def _rows(items, expected):
    rows = {x["id"]: x for x in items}
    if len(rows) != len(items) or set(rows) != expected:
        raise ValueError("Each requirement must be rated exactly once. Retry the review.")
    return rows


def rated_call(task, prompt, schema, requirements, text, mode):
    """Repair one malformed rating set once. Never infer a zero for a missing row."""
    kind = "match_job" if mode == "candidate" else "review_resume"
    data = tasks.ai_call(task, prompt, schema, call_kind=kind)
    expected = {
        "ratings": [r["id"] for r in requirements if r["importance"] in GROUPS],
        "eligibility": [r["id"] for r in requirements if r["importance"] == "eligibility"],
    }
    problems = []
    for field, ids in expected.items():
        counts = Counter(row.get("id") for row in data.get(field, []))
        missing = [i for i in ids if not counts[i]]
        repeated = [i for i, count in counts.items() if count > 1]
        extra = [i for i in counts if i not in ids]
        if missing or repeated or extra:
            problems.append(f"{field}: missing {missing}, duplicated {repeated}, unexpected {extra}.")
    if problems:
        tasks.set_progress(task["id"], "Repairing missing or duplicate ratings once…")
        repair = (prompt + "\n\nCorrect these validation errors from your first response:\n"
                  + "\n".join(problems) + f"\nRequired IDs by field: {expected}. "
                  "Return the complete result with exactly one row per listed ID in its assigned field.")
        data = tasks.ai_call(task, repair, schema, call_kind=kind)
    return score(data, requirements, text, mode)


def score(data, requirements, text, mode):
    weights = {"candidate": {}, "resume": schemas.RESUME_DIMENSIONS, "letter": schemas.LETTER_DIMENSIONS}[mode]
    dimensions = {}
    rows = _rows(data.get("ratings", []), {r["id"] for r in requirements if r["importance"] in GROUPS})
    gates = _rows(data.get("eligibility", []), {r["id"] for r in requirements if r["importance"] == "eligibility"})
    for req in requirements:
        if req["importance"] == "eligibility":
            gate = gates[req["id"]]
            gate.update(req)
            if gate["status"] not in ("confirmed", "conflict", "unknown"):
                raise ValueError("Invalid eligibility result.")
            continue
        row = rows[req["id"]]
        row.update(req)
        if _rating(row) and (not normalize(row["quote"]) or normalize(row["quote"]) not in normalize(text)):
            row.update(rating=0, reason="Could not verify the quoted evidence. Review manually.", quote="")
    for key, (name, weight) in GROUPS.items():
        values = [r["rating"] for r in rows.values() if r["importance"] == key]
        if values:
            dimensions[name] = {"weight": weight, "rating": mean(values), "reason": f"{len(values)} requirements"}
    for name, weight in weights.items():
        row = data["dimensions"][name]
        dimensions[name] = {"weight": weight, "rating": _rating(row), "reason": row["reason"]}
    total = sum(d["weight"] for d in dimensions.values())
    points = sum(d["rating"] * d["weight"] for d in dimensions.values())
    data["score"] = round(25 * points / total) if total and (rows or mode == "letter") else None
    data["breakdown"] = dimensions
    return data
