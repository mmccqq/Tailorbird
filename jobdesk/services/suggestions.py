"""Read on an entry: what is new in the places of its Source. The AI only suggests, Python checks each suggestion before
the user sees it, and nothing in the entry changes until the user chooses."""

from __future__ import annotations

import re
import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from .. import config, db, tasks
from ..ai import prompts, schemas
from . import courses, entry_form, entry_types, lark, library, projects, sources

STORY, GAP = "story", "gap"  # not fields of the entry, but a suggestion can add one
MORE = {STORY: "Behavioral story", GAP: "Missing information"}
ONE_VALUE = ("location", "dates", "gpa")  # an empty one can be filled in, but nothing can be added to a filled one
WHY_LEFT_OUT = {
    "have": "your entry already has", "skipped": "you skipped before", "words": "for words that aren’t in your entry",
    "field": "for a field that your entry doesn’t have or that is filled in", "empty": "without text",
}


def _same(text: str) -> str:
    return " ".join(text.split()).casefold()


# ------------------------------------------------------------------ the entry, as a suggestion sees it


def open_fields(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The fields a suggestion can be for: the ones this AI step may see, and the empty ones of the entry's type. Never
    the title or the organization, which are the user's."""
    there = {f["id"] for f in entry["fields_list"]}
    empty = [{**f, "value": "" if f["field_type"] == "text" else []}
             for f in entry_types.get(entry["type"])["fields"] if f["id"] not in there and f["id"] != "title"]
    fields = prompts.visible_fields({"fields_list": [*entry["fields_list"], *empty]})
    return [f for f in fields if f["id"] != "organization"]


def items(field: dict[str, Any]) -> list[str]:
    """A field's texts, one for each item of a list."""
    value = field["value"]
    if field["field_type"] == "achievements":
        return [a["text"] for a in value]
    if field["field_type"] == "skills":
        return list(value)
    return [x for x in value.splitlines() if x.strip()] if field["id"] in config.PER_LINE else [value] if value else []


def _for_ai(entry: dict[str, Any]) -> list[dict[str, Any]]:
    organization = [f["value"] for f in prompts.visible_fields(entry) if f["id"] == "organization"]
    head = {"title": entry["title"], "type": entry["type_name"], **({"organization": organization[0]} if organization else {})}
    fields = [{"field": f["id"], "name": f["name"],
               "value": f["value"] if f["field_type"] == "text" and f["id"] not in config.PER_LINE else items(f)}
              for f in open_fields(entry)]
    stories = [{"title": s["title"], "text": s["text"]} for s in entry["stories_list"]]
    return [head, *fields, {"field": STORY, "name": MORE[STORY], "value": stories},
            {"field": GAP, "name": MORE[GAP], "value": entry["gaps_list"]}]


def problem(s: dict[str, Any], entry: dict[str, Any]) -> str:
    """Why this suggestion can't be used in the entry as it is now, as a key of WHY_LEFT_OUT. Empty when it can."""
    if not s["text"] or (s["field"] == STORY and not s["title"]):
        return "empty"
    new = _same(s["text"])
    if s["field"] in MORE:
        if s["action"] != "add":
            return "field"
        there = entry["gaps_list"] if s["field"] == GAP else [x["text"] for x in entry["stories_list"]]
        return "have" if new in map(_same, there) else ""
    field = next((f for f in open_fields(entry) if f["id"] == s["field"]), None)
    if field is None:
        return "field"
    texts = items(field)
    whole = field["field_type"] == "skills"  # "Java" isn't in "JavaScript"
    if s["action"] == "add":
        if any(new == _same(t) if whole else new in _same(t) for t in texts):
            return "have"
        return "field" if texts and field["id"] in ONE_VALUE else ""
    times = texts.count(s["old"]) if whole else sum(t.count(s["old"]) for t in texts) if s["old"] else 0
    if times != 1:
        return "words"
    return "have" if new == _same(s["old"]) or (whole and new in map(_same, texts)) else ""


# ------------------------------------------------------------------ saved suggestions


def _rows(entry_id: int) -> list[dict[str, Any]]:
    return db.query("SELECT * FROM suggestions WHERE entry_id = ? ORDER BY id", (entry_id,))


def waiting(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The ones the user hasn't decided on. One that doesn't fit any more, because the entry was edited, isn't shown."""
    return [s for s in _rows(entry["id"]) if not s["skipped_at"] and not problem(s, entry)]


def skipped(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The ones the user didn't tick, newest first. They stay here, so a read doesn't bring them back."""
    names = {f["id"]: f["name"] for f in [*entry_types.get(entry["type"])["fields"], *entry["fields_list"]]} | MORE
    return [{**s, "name": names.get(s["field"], s["field"]), "fits": not problem(s, entry)}
            for s in reversed(_rows(entry["id"])) if s["skipped_at"]]


def _marked(before: str, after: str) -> tuple[dict[str, str], dict[str, str]]:
    """Both texts cut in three: the same start, the words that differ, and the same end."""
    a, b = re.split(r"(\s+)", before), re.split(r"(\s+)", after)
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    end = 0
    while end < min(len(a), len(b)) - start and a[-1 - end] == b[-1 - end]:
        end += 1

    def cut(words: list[str]) -> dict[str, str]:
        return {"start": "".join(words[:start]), "mark": "".join(words[start:len(words) - end]),
                "end": "".join(words[len(words) - end:])}

    return cut(a), cut(b)


def shown(s: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """A suggestion next to what the entry has now."""
    if s["field"] in MORE:
        now = entry["gaps_list"] if s["field"] == GAP else [f"{x['title']}: {x['text']}" for x in entry["stories_list"]]
        return {**s, "name": MORE[s["field"]], "now": now}
    field = next(f for f in open_fields(entry) if f["id"] == s["field"])
    row = {**s, "name": field["name"], "now": items(field)}
    if field["field_type"] == "skills":
        row["now"] = [", ".join(row["now"])] if row["now"] else []
    if s["action"] == "change":
        text = next(t for t in items(field) if s["old"] in t)
        row["before"], row["after"] = _marked(text, text.replace(s["old"], s["text"], 1))
    return row


def _use(s: dict[str, Any], entry: dict[str, Any], stories: list[tuple[str, str]]) -> None:
    """Put one checked suggestion into the entry. A tick means "this is true", so nothing of it is a draft."""
    if s["field"] == STORY:
        stories.append((s["title"], s["text"]))
        return
    if s["field"] == GAP:
        entry["gaps_list"].append(s["text"])
        return
    field = next(f for f in open_fields(entry) if f["id"] == s["field"])
    add, old, new, kind = s["action"] == "add", s["old"], s["text"], field["field_type"]
    if kind == "skills":
        value = [*field["value"], new] if add else [new if x == old else x for x in field["value"]]
        field["value"] = entry_form.split_skills(",".join(value))
    elif kind == "achievements" and add:
        field["value"] = [*field["value"], {"id": uuid.uuid4().hex[:12], "text": new, "confirmed": True}]
    elif kind == "achievements":
        field["value"] = [{**a, "text": a["text"].replace(old, new, 1)} for a in field["value"]]
    elif add:
        field["value"] = (field["value"] + ("\n" if field["id"] in config.PER_LINE else " ") + new).strip()
    else:
        field["value"] = field["value"].replace(old, new, 1)
    entry["fields_list"] = [f for f in entry["fields_list"] if f["id"] != field["id"]] + [field]


def decide(entry_id: int, seen: set[int], ticked: set[int]) -> dict[str, int] | None:
    """Use the ticked suggestions and skip the others the page showed. Returns how many of each (None: no such entry).
    "changed too": ticked, but the entry was edited in the meantime and it doesn't fit any more."""
    count = Counter()
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        entry = library.get_entry(entry_id)
        if entry is None:
            return None
        stories: list[tuple[str, str]] = []
        for s in [s for s in _rows(entry_id) if s["id"] in seen]:
            if s["id"] not in ticked:
                conn.execute("UPDATE suggestions SET skipped_at = ? WHERE id = ?", (db.now(), s["id"]))
                count["skipped"] += 1
                continue
            if problem(s, entry):
                count["unused"] += 1
            else:
                _use(s, entry, stories)
                count["added" if s["action"] == "add" else "changed"] += 1
            conn.execute("DELETE FROM suggestions WHERE id = ?", (s["id"],))
        if count["added"] or count["changed"]:
            fields = entry_types.fit(entry["fields_list"], entry_types.get(entry["type"]))
            conn.execute("UPDATE library_entries SET fields = ?, gaps = ?, updated_at = ? WHERE id = ?",
                         (db.dumps(fields), db.dumps(entry["gaps_list"]), db.now(), entry_id))
            conn.executemany("INSERT INTO stories (title, text, entry_id) VALUES (?, ?, ?)", [(*s, entry_id) for s in stories])
    return count


# ------------------------------------------------------------------ the read


def _plain(text: str) -> str:
    """Text without what a copied quote often changes: line breaks, Markdown signs and the kind of quotation marks."""
    text = text.translate(str.maketrans("“”„’‘–—", "\"\"\"''--"))
    return _same(re.sub(r"[*_`#>|]", "", text))


class _Quotes:
    """Finds a suggestion's quote in what was read. The entry's own text is never looked at, so it can't be the proof."""

    def __init__(self, found: dict[str, Any]) -> None:
        self.found, self.texts = found, {}

    def _text(self, file: str) -> str:
        if self.found["folder"] is None:
            file = ""
        if file not in self.texts:
            text = courses.file_text(self.found["folder"] / file) if file else self.found["text"]
            self.texts[file] = _plain(text or "")
        return self.texts[file]

    def look(self, quote: str, file: str) -> tuple[bool, str]:
        """(whether the quote is there, the place as the page shows it)"""
        title, file = self.found["title"], file.strip().removeprefix("./")
        known = file in self.found["files" if self.found["folder"] is None else "readable"]
        place = f"{title}/{file}" if file and (known or self.found["folder"]) and file != title else title
        there = bool(quote.strip()) and (known or not self.found["folder"]) and _plain(quote) in self._text(file)
        return there, place


def left_out(entry_id: int) -> str:
    """How many suggestions of the last read aren't on the page, and why."""
    task = tasks.latest_for("entry", entry_id, "read_entry")
    return _why(db.loads(task["options"], {}).get("left_out", {})) if task else ""


def _why(count: dict[str, int]) -> str:
    n = sum(count.values())
    reasons = ", ".join(f"{count[why]} {text}" for why, text in WHY_LEFT_OUT.items() if why in count)
    return f"{n} suggestion{' was' if n == 1 else 's were'} left out: {reasons}." if n else ""


def queue(entry: dict[str, Any]) -> int:
    return tasks.enqueue("read_entry", f"Read the Source of {entry['title']}", "entry", entry["id"])


@tasks.register("read_entry")
def _read_entry(task: dict[str, Any]) -> None:
    """Read every line of the entry's Source that changed. Each finished line is saved with its fingerprint, so after a
    pause or an error only the other lines are read."""
    entry = library.get_entry(task["ref_id"])
    if entry is None:
        return
    result = {"read": 0, "new": 0, "left_out": {}, "unclear": [], **db.loads(task["options"], {})}
    errors, last = [], ""
    for line in [s for s in entry["sources_list"] if sources.can_read(s["ref"])]:
        try:
            found = sources.load(line["ref"], course=entry["section"] == "coursework", entry_id=entry["id"])
        except (sources.SourceError, lark.LarkError) as exc:
            errors.append(str(exc))
            continue
        if line.get("fingerprint") == found["fingerprint"]:
            last = max(last, line["read_at"])
            continue
        answer = _ask(task, library.get_entry(entry["id"]) or entry, found)
        _keep(entry["id"], line["ref"], found, answer, result)
        db.execute("UPDATE tasks SET options = ? WHERE id = ?", (db.dumps(result), task["id"]))
    tasks.set_progress(task["id"], _result(result, last))
    if errors:
        raise sources.SourceError(" ".join(errors) + " Your entry hasn’t changed.")


def _ask(task: dict[str, Any], entry: dict[str, Any], found: dict[str, Any]) -> dict[str, Any]:
    before = [{"field": s["field"], "text": s["text"]} for s in _rows(entry["id"])]
    if found["folder"]:
        return projects.read_folder(task, found, prompts.suggest_from_folder(found["title"], _for_ai(entry), before),
                                    schemas.SUGGESTIONS, "suggest_from_folder")
    if not found["text"]:
        return {"unclear": "", "suggestions": []}  # a course's folder without documents
    tasks.set_progress(task["id"], f"reading {found['title']}")
    return tasks.ai_call(task, prompts.suggest_from_text(found["title"], _for_ai(entry), before, found["text"]),
                         schemas.SUGGESTIONS, call_kind="suggest_from_text")


def _keep(entry_id: int, ref: str, found: dict[str, Any], answer: dict[str, Any], result: dict[str, Any]) -> None:
    """Check the suggestions against the entry as it is now, and save the good ones and when this line was read."""
    unclear = bool(answer["unclear"].strip())
    quotes, good = _Quotes(found), []
    with db.tx() as conn:
        conn.execute("BEGIN IMMEDIATE")
        entry = library.get_entry(entry_id)
        if entry is None:
            return
        rows = _rows(entry_id)
        for s in rows:  # a waiting one that this place doesn't say any more, or that the entry has now
            if not s["skipped_at"] and (problem(s, entry) or (
                    s["ref"] == ref and s["found"] and not quotes.look(s["quote"], s["place"].partition("/")[2])[0])):
                conn.execute("DELETE FROM suggestions WHERE id = ?", (s["id"],))
        before = {(s["field"], _same(s["text"])) for s in rows}
        for item in [] if unclear else answer["suggestions"]:
            s = {key: item[key].strip() for key in ("action", "field", "title", "text", "quote")}
            s["old"] = item["old"].strip() if s["action"] == "change" else ""
            key = (s["field"], _same(s["text"]))
            why = problem(s, entry) or ("skipped" if key in before else "")
            if why:
                result["left_out"][why] = result["left_out"].get(why, 0) + 1
            elif key not in {(g["field"], _same(g["text"])) for g in good}:
                there, place = quotes.look(s["quote"], item["file"])
                good.append({**s, "found": int(there), "place": place})
        conn.executemany(
            "INSERT INTO suggestions (entry_id, ref, action, field, old, title, text, quote, place, found) "
            "VALUES (:entry_id, :ref, :action, :field, :old, :title, :text, :quote, :place, :found)",
            [{**g, "entry_id": entry_id, "ref": ref} for g in good])
        read = sources.saved(ref, found, answer.get("files_consulted") if found["folder"] else None)
        if unclear:  # so it can be read again after the user has made the entry clearer
            read["fingerprint"] = ""
        conn.execute("UPDATE library_entries SET sources = ? WHERE id = ?",
                     (db.dumps([read if s["ref"] == ref else s for s in entry["sources_list"]]), entry_id))
    result["read"] += 1
    result["new"] += len(good)
    result["unclear"] += [found["title"]] if unclear else []


def _result(result: dict[str, Any], last: str) -> str:
    """What the entry page says when the read is done."""
    if result["new"]:
        return ""  # the page shows how many suggestions wait
    if not result["read"]:
        return f"Nothing changed there since {datetime.fromisoformat(last):%b %-d, %Y}, so no AI step ran." if last else ""
    if result["unclear"]:
        return (f"It isn’t clear which part of {' and '.join(result['unclear'])} is about this entry, so nothing is suggested. "
                "Write more in this entry’s summary, or use another Source.")
    if set(result["left_out"]) - {"have", "skipped"}:
        return f"Nothing you can use. {_why(result['left_out'])}"
    return "Nothing new. Your entry already has what the AI found, or you skipped it before."
