"""The new library: its empty start, entry types, skills, stories and basic information. Fake AI, made-up data."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from jobdesk import config, db
from jobdesk.ai import prompts
from jobdesk.main import app
from jobdesk.services import basics, documents, entry_types, library, skills
from conftest import add_entry, add_two_entries, entry_form_data, save_part


@pytest.fixture
def client(env):
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


# ------------------------------------------------------------------ the empty start

# The library's tables as the released app has them.
OLD_TABLES = """
DROP TABLE stories; DROP TABLE library_entries; DROP TABLE entry_types;
CREATE TABLE source_docs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', raw_text TEXT NOT NULL DEFAULT '', content_hash TEXT NOT NULL DEFAULT '',
  processed_hash TEXT NOT NULL DEFAULT '', files_read TEXT NOT NULL DEFAULT '[]', files_skipped TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'new', error TEXT NOT NULL DEFAULT '', last_read TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  excerpt TEXT NOT NULL DEFAULT '', setup TEXT NOT NULL DEFAULT '');
CREATE TABLE library_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, source_doc_id INTEGER NOT NULL REFERENCES source_docs(id) ON DELETE CASCADE,
  type TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', organization TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '',
  dates TEXT NOT NULL DEFAULT '', what_i_did TEXT NOT NULL DEFAULT '', results TEXT NOT NULL DEFAULT '[]', skills TEXT NOT NULL DEFAULT '[]',
  stories TEXT NOT NULL DEFAULT '[]', summary TEXT NOT NULL DEFAULT '', gaps TEXT NOT NULL DEFAULT '[]', confirmed INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, achievements TEXT NOT NULL DEFAULT '[]', links TEXT NOT NULL DEFAULT '{}',
  folder TEXT NOT NULL DEFAULT '');
CREATE TABLE import_proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, source_doc_id INTEGER NOT NULL REFERENCES source_docs(id) ON DELETE CASCADE,
  entry_id INTEGER REFERENCES library_entries(id) ON DELETE CASCADE, data TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def rows(table: str) -> list[dict]:
    return db.query(f"SELECT * FROM {table}")


@pytest.fixture
def old_app(env):
    """A database of the released app: a library with every kind of text, and something in the other tables."""
    stamp = db.now()
    with closing(sqlite3.connect(db.config.db_path())) as conn:
        conn.executescript(OLD_TABLES)
        conn.execute("INSERT INTO source_docs (kind, ref, title, raw_text, excerpt, created_at, updated_at) VALUES "
                     "('manual', 'm', 'My notes', 'PASTED-NOTES', '', ?, ?), "
                     "('project', '/Users/you/clock', 'clock', 'from the folder', 'PASTED-TALK', ?, ?)", (stamp,) * 4)
        entry = {
            "source_doc_id": 2, "type": "project", "title": "TITLE", "organization": "ORG", "location": "PLACE", "dates": "DATES",
            "what_i_did": "DID\nTWO LINES", "results": db.dumps(["RESULT"]), "skills": db.dumps(["SKILL"]), "summary": "SUMMARY",
            "stories": db.dumps([{"title": "STORY", "situation": "SIT", "task": "TASK", "action": "ACTION", "result": "END"}]),
            "gaps": db.dumps(["GAP"]), "links": db.dumps({"repository": "https://example.org/code", "public": True}),
            "achievements": db.dumps([{"id": "a1", "action": "DRAFTED", "result": "FASTER", "confirmed": False}]),
            "confirmed": 1, "created_at": stamp, "updated_at": stamp}
        for title in ("TITLE", "UNCONFIRMED", "Newest"):
            values = {**entry, "title": title, "confirmed": int(title == "TITLE")}
            conn.execute(f"INSERT INTO library_entries ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
        conn.execute("DELETE FROM library_entries WHERE title = 'Newest'")  # so the last number is higher than the last entry's
        conn.execute("INSERT INTO import_proposals (source_doc_id, entry_id, data, created_at) VALUES (2, 1, '{}', ?)", (stamp,))
        conn.execute("INSERT INTO jobs (description, company, created_at, updated_at) VALUES ('Posting', 'Example Company', ?, ?)", (stamp, stamp))
        conn.execute("INSERT INTO personal_notes (topic, body, sharing) VALUES ('Why', 'I like clocks', 'context')")
        conn.execute("INSERT INTO prompts (key, content, default_hash, updated_at) VALUES ('read_project', 'mine', 'x', ?)", (stamp,))
        for kind, ref_type, status in (("read_project", "source_doc", "error"), ("read_project", "source_doc", "done"), ("match_job", "job", "error")):
            conn.execute("INSERT INTO tasks (kind, label, ref_type, ref_id, status, created_at, updated_at) VALUES (?, 'x', ?, 1, ?, ?, ?)",
                         (kind, ref_type, status, stamp, stamp))
        conn.executemany("INSERT INTO settings (key, value) VALUES (?, 'x')", [("lark_space",), ("project_folders",)])
        conn.commit()
    return env


KEPT = ("jobs", "applications", "documents", "versions", "personal_notes", "prompts", "status_history")


def test_the_new_library_starts_empty_and_keeps_the_rest(old_app):
    before = {table: rows(table) for table in KEPT}
    old_settings = {r["key"]: r["value"] for r in rows("settings")}
    db.init_db()
    assert library.list_entries() == [] and rows("stories") == []
    tables = {r["name"] for r in db.query("SELECT name FROM sqlite_master")}
    assert not {"source_docs", "import_proposals"} & tables
    assert {table: rows(table) for table in KEPT} == before
    assert {r["key"]: r["value"] for r in rows("settings")} == {k: v for k, v in old_settings.items() if k not in ("lark_space", "project_folders")}
    assert [(t["ref_type"], t["status"]) for t in rows("tasks")] == [("source_doc", "done"), ("job", "error")]
    assert add_entry() == 4  # an old resume's "#3" must never open a new entry
    # Every text of the old library is in one readable file.
    [saved] = config.DATA_DIR.glob("old-library-*.txt")
    text = saved.read_text()
    for part in ("TITLE", "UNCONFIRMED", "ORG", "PLACE", "DATES", "DID\nTWO LINES", "- RESULT", "- SKILL", "SUMMARY", "STORY", "SIT", "TASK",
                 "ACTION", "END", "- GAP", "https://example.org/code", "DRAFTED", "FASTER", "PASTED-NOTES", "PASTED-TALK", "/Users/you/clock"):
        assert part in text, part
    assert "not confirmed" in text and "from the folder" not in text
    # A second start empties nothing.
    db.init_db()
    assert [e["id"] for e in library.list_entries()] == [4] and len(list(config.DATA_DIR.glob("old-library-*.txt"))) == 1
    assert not db.query("PRAGMA foreign_key_check")


def test_going_back_to_the_old_version_once_keeps_the_new_library(env):
    ident = add_entry()
    library.save_story("The outage", "I fixed it.", ident)
    before = rows("library_entries"), rows("stories")
    with closing(sqlite3.connect(config.db_path())) as conn:  # what the old version does when it starts
        conn.executescript(re.sub(r"DROP TABLE \w+;", "", OLD_TABLES).replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS"))
        for column in ("achievements", "links", "folder"):
            conn.execute(f"ALTER TABLE library_entries ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        conn.commit()
    db.init_db()
    [entry] = rows("library_entries")
    assert {k: entry[k] for k in before[0][0]} == before[0][0] and rows("stories") == before[1]
    assert not list(config.DATA_DIR.glob("old-library-*.txt"))
    assert library.get_entry(add_entry("project", "Word Counter"))["title"] == "Word Counter"  # and it still takes new ones


@pytest.mark.parametrize("problem", ["file", "check"])
def test_a_failed_start_of_the_new_library_changes_nothing(old_app, monkeypatch, problem):
    before = {table: rows(table) for table in (*KEPT, "library_entries", "source_docs", "import_proposals", "tasks", "settings")}
    if problem == "file":
        def full(*args, **kwargs):
            raise OSError("No space left")
        monkeypatch.setattr(Path, "write_text", full)
    else:
        counts = iter([{"jobs": 1}, {"jobs": 0}])
        monkeypatch.setattr(db, "_rows_outside_library", lambda conn: next(counts))
    with pytest.raises(RuntimeError, match="Your data is as it was, and nothing was removed. Reason: "):
        db.init_db()
    assert {table: rows(table) for table in before} == before


def test_one_text_with_lessons_becomes_the_first_lesson(env):
    """A library from before an entry could have several. The user renamed the field, and only they may see one text."""
    project, other = add_entry("project", "Clock", summary="I built it", skills="Rust"), add_entry()
    old = {"id": "lessons", "field_type": "text", "name": "What I learned", "seen_by": "letter"}
    text = "1. Order early\n\n2. Ask “first”"
    entry = db.loads(rows("library_entries")[0]["fields"], [])
    db.execute("UPDATE library_entries SET fields = ? WHERE id = ?", (db.dumps([*entry, {**old, "value": text, "seen_by": "me"}]), project))
    fields = [old if f["id"] == "lessons" else f for f in entry_types.get("project")["fields"]]
    db.execute("UPDATE entry_types SET fields = ? WHERE key = 'project'", (db.dumps(fields),))
    before = rows("library_entries"), rows("entry_types")
    db.init_db()
    after = rows("library_entries"), rows("entry_types")
    [lesson] = library.get_entry(project)["lessons_list"]
    assert lesson == {"id": lesson["id"], "text": text} and lesson["id"]
    assert db.loads(after[0][0]["fields"], []) == [*entry, {**old, "field_type": "lessons", "value": [lesson], "seen_by": "me"}]
    assert entry_types.get("project")["fields"] == [{**f, "field_type": "lessons"} if f["id"] == "lessons" else f for f in fields]
    # Nothing else changes, and a second start changes nothing.
    for one, two in zip((*before[0], *before[1]), (*after[0], *after[1]), strict=True):
        assert {k for k in one if one[k] != two[k]} == ({"fields"} if one.get("id") == project or one.get("key") == "project" else set())
    db.init_db()
    assert (rows("library_entries"), rows("entry_types")) == after and library.get_entry(other)["lessons_list"] == []


def test_a_failed_change_of_the_lessons_changes_nothing(env, monkeypatch):
    add_entry("project", "One"), add_entry("project", "Two")
    old = [{"id": "lessons", "field_type": "text", "name": "Lessons learned", "seen_by": "letter", "value": "Order early"}]
    db.execute("UPDATE library_entries SET fields = ?", (db.dumps(old),))
    before, dumps, calls = rows("library_entries"), db.dumps, []

    def full(value):
        calls.append(value)
        if len(calls) > len(config.built_in_types()) + 1:  # the types, then the first entry
            raise OSError("No space left")
        return dumps(value)
    monkeypatch.setattr(db, "dumps", full)
    with pytest.raises(OSError):
        db.init_db()
    assert rows("library_entries") == before


def test_nothing_speaks_of_a_list_of_sources(client):
    add_entry()
    for url in ("/", "/library", "/library/entries/new", "/library/entries/1", "/library/entries/1?edit=source", "/settings", "/guide"):
        page = client.get(url).text.lower()
        for old in ("a source", "all sources", "your sources", "sync", "re-read", "wiki space id", "/library/docs"):
            assert old not in page, (url, old)
    for url in ("/library/docs/1", "/library/course-setup"):
        assert client.get(url).status_code == 404


# ------------------------------------------------------------------ types


def type_form(client, key: str = "new") -> dict[str, list[str]]:
    return entry_form_data(client.get(f"/settings/types/{key}").text)


def save_type(client, key: str, data: dict):
    return client.post(f"/settings/types/{key}", data=data)


def with_field(data: dict, name: str, kind: str = "text", seen_by: str = "all") -> dict:
    return {**data, "field_id": [*data["field_id"], ""], "field_type": [*data["field_type"], kind],
            "field_name": [*data["field_name"], name], "field_seen_by": [*data["field_seen_by"], seen_by]}


def without_field(data: dict, name: str) -> dict:
    at = data["field_name"].index(name)
    cut = {k: [x for i, x in enumerate(data[k]) if i != at] for k in ("field_id", "field_type", "field_name", "field_seen_by")}
    return {**data, **cut, "removed": [*data.get("removed", []), data["field_id"][at]]}


def test_make_a_type_and_use_it(client):
    page = client.get("/settings/types").text
    assert re.findall(r"<strong>(\w+)</strong></a>", page) == ["Work", "Project", "Course", "Education", "Other"]
    data = with_field(with_field(type_form(client), "Achievements", "achievements"), "Hours per week", seen_by="letter")
    r = save_type(client, "new", data)
    assert "Choose where it goes on the resume." in r.text and "Give this type a name." in r.text and "Hours per week" in r.text
    r = save_type(client, "new", {**data, "name": "Volunteer work", "section": "experience"})
    assert "You can choose it in New entry." in r.text and "Your own type" in r.text
    assert '<option value="volunteer-work" >Volunteer work' in client.get("/library/entries/new").text
    page = client.post("/library/entries", data={"type": "volunteer-work", "redraw": "1"}).text
    assert "Hours per week" in page and "Only the cover letter and interview steps get this." in page
    # Names are used once, and a section or a field type must exist.
    r = save_type(client, "new", {**data, "name": "volunteer WORK", "section": "education"})
    assert "There is already a type with this name." in r.text and "Choose where it goes" in r.text
    r = save_type(client, "new", {**with_field(with_field(data, "title"), "Second", "achievements"), "name": "X", "section": "backs"})
    assert "already has a field with this name" in r.text and "already has a field of the type Achievements" in r.text
    assert len(entry_types.all_types()) == 6


def test_a_known_name_gives_the_known_field(client):
    data = with_field(with_field(type_form(client), "Organization"), "My links", "link")
    save_type(client, "new", {**data, "name": "Research", "section": "projects"})
    fields = {f["name"]: f for f in entry_types.get("research")["fields"]}
    assert fields["Organization"]["id"] == "organization"  # so it shows in lists and in the entry's first line
    assert fields["My links"]["id"] == "link" and fields["My links"]["seen_by"] == "me"  # no AI step gets a link


def test_built_in_fields_can_be_renamed_but_not_removed(client):
    add_entry("project", "Clock", background="A lab needed it")
    data = type_form(client, "project")
    at = data["field_name"].index("Project background")
    page = client.get("/settings/types/project").text
    assert page.split("<template")[0].count("Built-in") == 9 and "Remove type" not in page
    names = [*data["field_name"]]
    names[at] = "Why it existed"
    kinds = [*data["field_type"]]
    kinds[at] = "link"  # not possible on the page
    r = save_type(client, "project", {**data, "name": "Side project", "section": "experience", "field_name": names, "field_type": kinds,
                                      "removed": ["summary"]})
    assert "Type saved." in r.text
    saved = entry_types.get("project")
    assert saved["name"] == "Side project" and saved["section"] == "projects" and len(saved["fields"]) == 9
    assert next(f for f in saved["fields"] if f["id"] == "background") == {
        "id": "background", "field_type": "text", "name": "Why it existed", "seen_by": "all"}
    text = prompts.format_entries(library.confirmed_entries())
    assert "project: Clock" in text and "Why it existed: A lab needed it" in text  # the AI's first word stays the same
    # A field missing from the form is kept.
    short = {**type_form(client, "project"), **{f"field_{k}": [v] for k, v in (("id", "title"), ("type", "text"), ("name", "Name"), ("seen_by", "all"))}}
    save_type(client, "project", short)
    assert len(entry_types.get("project")["fields"]) == 9
    assert client.post("/settings/types/project/delete").status_code == 200 and entry_types.get("project")


def test_removing_a_field_keeps_its_text_and_adding_it_again_brings_it_back(client):
    save_type(client, "work", with_field(type_form(client, "work"), "Team size", seen_by="letter"))
    ident = entry_types.get("work")["fields"][-1]["id"]
    add_entry(title="Engineer", **{ident: "Four people"})
    add_entry(title="Helper")
    page = client.get("/settings/types/work").text
    assert "Filled in 1 entry" in page and "the text in your entries stays there." in page
    assert "Remove “" not in page  # nothing is lost, so removing a field from a type asks nothing
    save_type(client, "work", without_field(type_form(client, "work"), "Team size"))
    assert "<h3>Team size</h3>" in client.get("/library/entries/1").text  # it can still be edited there
    assert "Team size" not in client.get("/library/entries/2").text
    assert "Four people" in client.get("/library/entries/1").text
    save_part(client, 1, "head", title="Senior Engineer")  # another save keeps it too
    assert "Team size: Four people" in prompts.format_entries(library.confirmed_entries(), letter=True)
    assert "Four people" not in prompts.format_entries(library.confirmed_entries())
    # Back again, now for all AI steps: the app asks first.
    again = with_field(type_form(client, "work"), "team size")
    r = save_type(client, "work", again)
    assert "Let more AI steps see “team size”" in r.text and "1 entry has text in it" in r.text
    assert len(entry_types.get("work")["fields"]) == 7
    save_type(client, "work", {**again, "sure": "team size"})
    assert "＋ team size</a>" in client.get("/library/entries/2").text  # the type asks for it again
    assert "team size: Four people" in prompts.format_entries(library.confirmed_entries())


def test_who_may_see_a_field_changes_for_all_its_entries(client):
    add_two_entries()
    data = type_form(client, "work")
    at = data["field_name"].index("Summary")

    def seen_by(value):
        return {**data, "field_seen_by": [value if i == at else x for i, x in enumerate(data["field_seen_by"])]}

    assert "Type saved." in save_type(client, "work", seen_by("me")).text  # fewer AI steps: no question
    assert "I shipped APIs" not in prompts.format_entries(library.confirmed_entries(), letter=True)
    r = save_type(client, "work", seen_by("all"))
    assert "Let more AI steps see “Summary”" in r.text and "Nothing is saved yet." in r.text
    assert "I shipped APIs" not in prompts.format_entries(library.confirmed_entries(), letter=True)
    r = save_type(client, "work", {**seen_by("all"), "sure": "Another field"})  # a yes for another field doesn't count
    assert "Let more AI steps see" in r.text
    save_type(client, "work", {**seen_by("all"), "sure": "Summary"})
    assert "I shipped APIs" in prompts.format_entries(library.confirmed_entries())


def test_a_new_type_starts_with_only_the_title(client):
    data = type_form(client)
    assert data["field_name"] == ["Title"] and data["field_id"] == ["title"]
    data = with_field(with_field(data, "Dates"), "", "achievements")  # the app knows these by name and by field type
    save_type(client, "new", {**data, "name": "Award", "section": "backs"})
    assert [(f["id"], f["name"]) for f in entry_types.get("award")["fields"]] == [
        ("title", "Title"), ("dates", "Dates"), ("achievements", "Achievements")]


def test_achievements_can_be_removed_from_a_type_and_added_again(client):
    save_type(client, "new", {**with_field(type_form(client), "Achievements", "achievements"), "name": "Award", "section": "backs"})
    data = type_form(client, "award")
    # The server doesn't switch a field type off: the page does, from the rows that are there now.
    assert "disabled" not in client.get("/settings/types/award").text and "already there" not in client.get("/settings/types/award").text
    without = {key: value[:1] if isinstance(value, list) else value for key, value in data.items()}
    r = save_type(client, "award", {**with_field(without, "Wins", "achievements"), "removed": "achievements"})
    assert "Type saved." in r.text
    assert [(f["id"], f["name"]) for f in entry_types.get("award")["fields"]] == [("title", "Title"), ("achievements", "Wins")]
    twice = with_field(type_form(client, "award"), "More wins", "achievements")
    assert "This type already has a field of the type Achievements." in save_type(client, "award", twice).text


def test_a_type_can_ask_for_lessons(client):
    ident = add_entry("course", "Example Systems", own=[("Lessons learned", "Start early", "me")])
    data = with_field(type_form(client, "course"), "Lessons learned", "lessons", seen_by="letter")
    assert "Lessons</strong>: several texts" in client.get("/settings/types/course").text
    # The user's own field with that name becomes the first lesson. It was private, so the app asks first.
    assert "Let more AI steps see “Lessons learned”" in save_type(client, "course", data).text and library.get_entry(ident)["own_list"]
    save_type(client, "course", {**data, "sure": "Lessons learned"})
    assert entry_types.get("course")["fields"][-1] == {"id": "lessons", "field_type": "lessons", "name": "Lessons learned", "seen_by": "letter"}
    entry = library.get_entry(ident)
    assert entry["own_list"] == [] and [x["text"] for x in entry["lessons_list"]] == ["Start early"]
    page = save_part(client, ident, "lesson:new", lesson_text="Read the paper first").text
    assert "<h3>Lessons learned</h3>" in page and "<h4>Lesson 2</h4>" in page


def test_a_type_in_use_keeps_its_section_and_cant_be_removed(client):
    save_type(client, "new", {**type_form(client), "name": "Award", "section": "backs"})
    data = type_form(client, "award")
    save_type(client, "award", {**data, "section": "projects"})
    assert entry_types.get("award")["section"] == "projects"  # nobody uses it yet
    ident = add_entry("award", "Prize")
    page = client.get("/settings/types/award").text
    assert "This can’t change while 1 entry uses this type." in page and "You can’t remove this type" in page and "Remove type…" not in page
    save_type(client, "award", {**type_form(client, "award"), "section": "backs"})
    assert entry_types.get("award")["section"] == "projects"
    assert "An entry uses this type." in client.post("/settings/types/award/delete").text and entry_types.get("award")
    library.delete_entry(ident)
    assert "Type removed." in client.post("/settings/types/award/delete").text and entry_types.get("award") is None
    save_type(client, "new", {**type_form(client), "name": "New", "section": "backs"})  # /settings/types/new stays the form
    assert entry_types.get("new-2")["name"] == "New"


def test_a_hidden_type_is_not_offered_but_its_entries_stay(client):
    add_entry("other", "Skills from my resume", skills="Docker")
    assert 'value="other"' not in client.get("/library/entries/new").text
    assert '<option value="other" selected' in client.get("/library/entries/1?edit=head").text
    assert "Docker" in prompts.format_entries(library.confirmed_entries())


# ------------------------------------------------------------------ courses, and a skill is just a skill


@pytest.mark.parametrize("key,word", [("course", "course"), ("online-course", "course (Online course)")])
def test_the_course_rules_follow_the_section_and_not_the_name(client, key, word):
    data = with_field(type_form(client), "Skills", "skills")
    save_type(client, "new", {**data, "name": "Online course", "section": "coursework"})
    add_entry("work", "Backend Developer", skills="Python", organization="Acme Corp")
    ident = add_entry(key, "Example Systems", skills="Kubernetes, Raft", topics="Consensus")
    entries = library.confirmed_entries()
    text = prompts.format_entries(entries)
    assert f"[Entry {ident}] {word}: Example Systems" in text and "Skills and tools: Kubernetes, Raft" in text and "Topics: Consensus" in text
    # It can be ticked for the coursework line, and never becomes a job or a project.
    assert documents.layout({"preferences": db.dumps({"courses": [str(ident)]})}, entries)["courses"] == ["Example Systems"]
    assert "Under Relevant coursework, when you tick this entry" in client.get(f"/library/entries/{ident}").text
    content = {"skills": [{"category": "Tools", "items": "Python, Kubernetes, Rust"}],
               "experience": [{"title": "Developer", "bullets": ["Ran **Raft**.", "Wrote Python."]}],
               "projects": [{"name": "Lab", "bullets": ["Built a store."]}],
               "citations": [{"bullet": "Ran Raft.", "entries": [ident]}, {"bullet": "Wrote Python.", "entries": [1, ident]},
                             {"bullet": "Built a store.", "entries": [1]}, {"bullet": "Gone", "entries": [99]}]}
    type_name = "Course" if key == "course" else "Online course"
    assert documents.fact_warnings(content, entries) == [
        'Skill "Rust" was not found in the library.',  # Kubernetes, only in the course, is a skill like any other
        f'"Ran Raft." is under Experience, but it comes from Example Systems ({type_name}). Check that it is in the right place.',
        '"Built a store." is under Projects, but it comes from Backend Developer (Work). Check that it is in the right place.']


def test_the_prompts_treat_every_skill_the_same():
    assert "skills are skills like any other" in prompts.default("truth_rules")
    assert "never work or project experience" in prompts.default("truth_rules")
    assert "1 mentioned," in prompts.default("evidence_scale")
    for key in prompts.PROMPTS:
        for old in ("studied", "Topics studied", "hands-on use", "show study only"):
            assert old not in prompts.default(key), (key, old)


# ------------------------------------------------------------------ skills


def names() -> list[str]:
    return [s["name"] for s in skills.all_skills()]


def test_the_skills_list_comes_from_confirmed_entries(client):
    add_entry("work", "Engineer", skills="Python, JS")
    add_entry("course", "Databases", skills="SQL, python", topics="Transactions")
    add_entry("project", "Draft", skills="Rust", confirmed=False)
    assert names() == ["JS", "Python", "SQL"]  # no topics, nothing from a draft, and one line per skill
    page = client.get("/library/skills").text
    assert "Engineer</a>, <a" in page and "Rust" not in page and "Used" not in page and "Studied" not in page
    chips = client.get("/library").text.split('id="skills"')[1].split("</section>")[0]
    assert chips.index("Python") < chips.index("JS") and "See all and manage" in chips  # the one in most entries first


def test_rename_join_and_remove_a_skill(client):
    add_entry("work", "Engineer", skills="Java, JS, C/C++ #1")
    add_entry("project", "Clock", skills="JavaScript, JS")
    add_entry("project", "Draft", skills="JS", confirmed=False)
    page = client.get("/library/skills").text
    assert "Remove JS from 2 entries? The entries stay." in page and "Save skill" not in page
    # Everything happens on the Skills page: the row of one skill becomes a form, and the others stay.
    page = client.get("/library/skills?edit=JS").text
    assert "Changes it in 2 entries" in page and page.count("Save skill") == 1 and "Edit JavaScript" in page and "Draft" not in page
    rename = "/library/skills/rename?name=JS"
    assert "Leave out the comma" in client.post(rename, data={"to": "JS, TS"}).text
    r = client.post(rename, data={"to": ""})
    assert "Write the skill." in r.text and "Edit JavaScript" in r.text
    assert 'class="flash' not in client.post(rename, data={"to": " JS "}).text  # the same name: nothing to save
    r = client.post(rename, data={"to": "javascript"})
    assert "Join JS with JavaScript in 2 entries?" in r.text and "You can’t undo this." in r.text and names() == ["C/C++ #1", "Java", "JavaScript", "JS"]
    r = client.post(rename, data={"to": "JavaScript", "join": "JavaScript"})
    assert "JS is now JavaScript in 2 entries." in r.text and "/library/skills?" in str(r.url)
    assert library.get_entry(1)["skills_list"] == ["Java", "JavaScript", "C/C++ #1"] and library.get_entry(2)["skills_list"] == ["JavaScript"]
    # The case of a name, and a name with signs that mean something in a link.
    client.post("/library/skills/rename?name=Java", data={"to": "JAVA"})
    link = re.search(r'href="(/library/skills\?edit=C[^"]+)"', client.get("/library/skills").text)[1]
    link = re.search(r'action="(/library/skills/rename\?name=C[^"]+)"', client.get(link).text)[1]
    client.post(link, data={"to": "C++"})
    assert names() == ["C++", "JAVA", "JavaScript"]
    r = client.post("/library/skills/remove?name=JAVA")
    assert "JAVA removed from 1 entry." in r.text and re.search(r'aria-label="Edit JavaScript" autofocus', r.text)  # the next one
    assert "JavaScript removed from 2 entries." in client.post("/library/skills/remove?name=JavaScript").text
    assert names() == ["C++"] and library.get_entry(2)["skills_list"] == []


def test_a_skill_that_is_gone_is_named(client):
    add_entry("work", "Engineer", skills="Go")
    for r in (client.get("/library/skills?edit=Rust"), client.post("/library/skills/rename?name=Rust", data={"to": "Go"}),
              client.post("/library/skills/remove?name=Rust")):
        assert "Rust isn’t in your list any more." in r.text and "Edit Go" in r.text
    assert names() == ["Go"]


def test_a_skill_is_added_to_an_entry(client):
    assert "Create an entry first" in client.get("/library/skills?add=1").text
    add_entry("education", "B.S. in Computer Science")
    assert "Create an entry first" in client.get("/library/skills?add=1").text  # its type has no Skills field
    add_entry("project", "Clock")
    add_entry("work", "Engineer", skills="Go", confirmed=False)
    page = client.get("/library/skills?add=1").text
    assert "B.S." not in page and "Clock" in page and "Engineer" in page
    assert "Which entry shows it?" not in client.get("/library/skills").text  # the form opens with the button
    r = client.post("/library/skills", data={"name": "", "entry": ""})
    assert "Write the skill." in r.text and "Choose the entry that shows it." in r.text
    assert "This entry already has that skill." in client.post("/library/skills", data={"name": "GO", "entry": "3"}).text
    assert "Rust added to Clock." in client.post("/library/skills", data={"name": " Rust ", "entry": "2"}).text
    assert "It shows here when you confirm that entry." in client.post("/library/skills", data={"name": "SQL", "entry": "3"}).text
    assert names() == ["Rust"] and library.get_entry(3)["skills_list"] == ["Go", "SQL"]
    assert "Skills and tools: Rust" in prompts.format_entries(library.confirmed_entries())


# ------------------------------------------------------------------ stories


def test_stories(client):
    add_entry("work", "Engineer")
    assert "No stories yet." in client.get("/library").text
    r = client.post("/library/stories/new", data={"title": "", "text": "Typed text", "entry": "1"})
    assert "Write a title" in r.text and "Typed text" in r.text and library.list_stories() == []
    r = client.post("/library/stories/new", data={"title": "The outage", "text": "It broke.\r\nI fixed it.", "entry": "1"})
    assert "Story saved." in r.text and "Every AI step reads the story together with this entry." in r.text
    assert library.get_story(1) == {"id": 1, "title": "The outage", "text": "It broke.\nI fixed it.", "draft": 0, "entry_id": 1}
    assert "The outage" in client.get("/library/entries/1").text and "The outage" in client.get("/library").text
    client.post("/library/stories/1", data={"title": "The outage", "text": "Short.", "entry": ""})
    assert library.get_story(1)["entry_id"] is None and "It never reaches the match or the resume." in client.get("/library/stories/1").text
    assert "This entry is gone." in client.post("/library/stories/1", data={"title": "x", "text": "", "entry": "77"}).text
    assert "Story removed." in client.post("/library/stories/1/delete").text and library.list_stories() == []
    assert client.get("/library/stories/1").status_code == 404


# ------------------------------------------------------------------ basic information


def add_link(paragraph, text: str, url: str) -> None:
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run, words = OxmlElement("w:r"), OxmlElement("w:t")
    words.text = text
    run.append(words)
    link.append(run)
    paragraph._p.append(link)


def test_basic_information_starts_with_the_top_of_the_resume(env, client):
    doc = Document(str(env["resume"]))
    line = doc.paragraphs[1]
    line.add_run(" | https://example.org | ")
    add_link(line, "LinkedIn", "https://www.linkedin.com/in/alex-example")
    add_link(line, "Code", "https://github.com/alex-example")
    doc.save(str(env["resume"]))
    found = {"Name": "Alex Example", "Phone number": "+1 555 0100", "Email address": "alex@example.com",
             "LinkedIn link": "https://www.linkedin.com/in/alex-example", "GitHub link": "https://github.com/alex-example",
             "Personal page": "https://example.org"}
    assert basics.found_in_resume() == found
    page = client.get("/library").text
    assert "Not checked yet" in page and "Check and save" in page and 'data-copy="alex@example.com"' in page
    page = client.get("/library/basics").text
    assert "Found at the top of your resume." in page
    data = entry_form_data(page)
    assert data["line_value"] == list(found.values()) and basics.lines()[1] is False  # looking saves nothing
    # A new line, an error that keeps it, then the save.
    data = {k: [*data[k], v] for k, v in (("line_name", ""), ("line_value", "https://example.net"), ("line_new", "1"))}
    r = client.post("/library/basics", data=data)
    assert "Give this line a name." in r.text and "https://example.net" in r.text and basics.lines()[1] is False
    data["line_name"][-1] = "name"
    assert "There is already a line with this name." in client.post("/library/basics", data=data).text
    data["line_name"][-1] = "Portfolio"
    assert "Basic information saved." in client.post("/library/basics", data=data).text
    page = client.get("/library").text
    assert "Not checked yet" not in page and 'aria-label="Copy Portfolio"' in page
    # Saved lines stay when the resume changes. Only an own line can be removed, and only by name.
    env["resume"].unlink()
    data = entry_form_data(client.get("/library/basics").text)
    assert data["line_name"][-1] == "Portfolio" and data["line_new"] == [""] * 7
    client.post("/library/basics", data={k: v[:1] for k, v in data.items()})
    assert len(basics.lines()[0]) == 7
    client.post("/library/basics", data={**{k: v[:1] for k, v in data.items()}, "removed": ["Portfolio", "Email address"]})
    assert [x["name"] for x in basics.lines()[0]] == list(basics.LINES)


def test_basic_information_without_a_resume(env, client):
    env["resume"].unlink()
    assert "Fill in your contact details" in client.get("/library").text
    assert "Nothing was found at the top of your resume." in client.get("/library/basics").text


def test_each_entry_shows_its_id(client):
    add_entry()
    add_entry("project", "Clock")
    library.save_story("The outage", "I fixed it.", 2)
    page = client.get("/library").text
    assert '#2</span> <a href="/library/entries/2">Clock</a>' in page.split("The outage")[1]
    for ident in (1, 2):
        row = page.split(f'data-href="/library/entries/{ident}"')[1].split("</tr>")[0]
        assert f">#{ident}</td>" in row and f"Entry #{ident}<" in client.get(f"/library/entries/{ident}").text


def test_an_empty_library_says_what_to_do(client):
    page = client.get("/library").text
    for text in ("No skills yet.", "No entries yet.", "No stories yet.", "Profile summary", "Personal notes"):
        assert text in page
