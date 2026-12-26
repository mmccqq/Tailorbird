"""Entries made and edited by hand, entries without a source, and the user's own fields. Fake AI, made-up data."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from jobdesk import db, tasks
from jobdesk.ai import prompts
from jobdesk.main import app
from jobdesk.services import applications, documents, entry_form, interview, jobs, library, reviews, versions
from conftest import add_read_achievement, entry_form_data
from test_courses import fake_reads, make_course, setup_course
from test_flow import ENTRIES
from test_review import finish, scenario  # noqa: F401  (a fixture)

FIELDS = {"type": "project", "title": "Tide Clock", "organization": "Personal Project", "what_i_did": "I built a clock.",
          "results": "Runs for a year\n- Used by 3 friends", "skills": "Rust, E-ink", "confirmed": "on"}


@pytest.fixture
def client(env):
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


def from_notes(entries=None) -> int:
    doc_id, _ = library.upsert_doc("manual", "n", "Notes", "Original")
    library.replace_entries(doc_id, deepcopy(entries or ENTRIES["entries"]))
    return doc_id


def own(*fields) -> dict[str, list[str]]:
    """Own fields as the form sends them: (id, name, value, seen_by)."""
    return {f"property_{key}": [f[i] for f in fields] for i, key in enumerate(("id", "name", "value", "seen_by"))}


def edit(client, entry_id: int, **changes):
    """Open Edit, change some of what it shows, and save."""
    data = entry_form_data(client.get(f"/library/entries/{entry_id}/edit").text)
    return client.post(f"/library/entries/{entry_id}", data={**data, **changes})


# ------------------------------------------------------------------ the database


def make_old(path) -> None:
    """Turn this database's entries table into the one from before: an entry needs a source and goes with it."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")  # keep import_proposals pointing at library_entries
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'library_entries'").fetchone()[0]
        old = sql.replace("source_doc_id INTEGER REFERENCES source_docs(id) ON DELETE SET NULL",
                          "source_doc_id INTEGER NOT NULL REFERENCES source_docs(id) ON DELETE CASCADE")
        old, dropped = re.subn(r",\s*properties TEXT NOT NULL DEFAULT '\[\]'", "", old)
        assert old != sql and dropped == 1 and "CASCADE" in old
        names = ", ".join(r[1] for r in conn.execute("PRAGMA table_info(library_entries)") if r[1] != "properties")
        counter = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'library_entries'").fetchone()[0]
        conn.execute("ALTER TABLE library_entries RENAME TO new_entries")
        conn.execute(old)
        conn.execute(f"INSERT INTO library_entries ({names}) SELECT {names} FROM new_entries")
        conn.execute("DROP TABLE new_entries")
        conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'library_entries'", (counter,))
        conn.commit()


def old_library() -> int:
    """An older library: three entries, the newest one removed, and two changes that wait for the user."""
    items = [*deepcopy(ENTRIES["entries"]), {"type": "other", "title": "Newest", "what_i_did": "x"}]
    doc_id = from_notes(items)
    add_read_achievement(1, "Built the queue", result="Fewer lost jobs")
    items[0]["dates"] = "New dates"
    library.replace_entries(doc_id, [items[0], items[1], {"type": "other", "title": "Found later"}])
    db.execute("DELETE FROM library_entries WHERE title = 'Newest'")  # its own waiting change goes with it
    make_old(db.config.db_path())
    return doc_id


def rule() -> str:
    return next(r["on_delete"] for r in db.query("PRAGMA foreign_key_list(library_entries)") if r["from"] == "source_doc_id")


def test_an_old_library_is_changed_once_and_loses_nothing(env):
    doc_id = old_library()
    assert rule() == "CASCADE"
    entries = db.query("SELECT * FROM library_entries ORDER BY id")
    waiting = db.query("SELECT * FROM import_proposals ORDER BY id")
    text = prompts.format_entries(library.list_entries())
    assert len(entries) == 2 and len(waiting) == 2
    db.init_db()
    assert rule() == "SET NULL"
    assert db.query("SELECT * FROM library_entries ORDER BY id") == [{**e, "properties": "[]"} for e in entries]
    assert db.query("SELECT * FROM import_proposals ORDER BY id") == waiting
    assert prompts.format_entries(library.list_entries()) == text  # so nothing the AI made looks out of date
    assert not db.query("PRAGMA foreign_key_check")
    db.init_db()  # a second start changes nothing
    assert db.query("SELECT * FROM import_proposals ORDER BY id") == waiting
    # A removed entry's number is never used again: a saved resume may still cite it.
    assert entry_form.save({**entry_form.blank(), "type": "other", "title": "By hand"}) == 4
    # Waiting changes still work, and removing an entry still removes the change that waits for it.
    change = next(p for p in library.proposals(doc_id) if p["entry_id"] == 1)
    library.resolve(change["id"], {"action": "accept"})
    assert library.get_entry(1)["dates"] == "New dates"
    library.delete_doc(doc_id)
    assert [e["id"] for e in library.list_entries()] == [1, 2, 4] and not db.query("SELECT * FROM import_proposals")


def test_a_failed_change_of_the_library_leaves_it_as_it_was(env, monkeypatch):
    old_library()
    table = "SELECT sql FROM sqlite_master WHERE name = 'library_entries'"
    entries = db.query("SELECT * FROM library_entries")

    def wrong(conn):
        conn.execute("UPDATE library_entries SET source_doc_id = NULL WHERE id = 1")
        check(conn)

    check = db._check_sources_copied
    monkeypatch.setattr(db, "_check_sources_copied", wrong)
    with pytest.raises(RuntimeError, match="your entries are as they were. Reason: 1 entries lost their source"):
        db.init_db()
    assert rule() == "CASCADE" and "old_source_doc_id" not in db.one(table)["sql"]
    assert [{**e, "properties": "[]"} for e in entries] == db.query("SELECT * FROM library_entries")
    assert len(db.query("SELECT * FROM import_proposals")) == 2


def test_an_old_sqlite_is_refused_before_anything_changes(env, monkeypatch):
    old_library()
    monkeypatch.setattr(db.sqlite3, "sqlite_version_info", (3, 34, 1))
    with pytest.raises(RuntimeError, match="needs SQLite 3.35"):
        db.init_db()
    assert rule() == "CASCADE" and len(db.query("SELECT * FROM library_entries")) == 2


# ------------------------------------------------------------------ making and editing an entry


def test_new_entry_by_hand(client):
    page = client.get("/library/entries/new").text
    data = entry_form_data(page)
    assert data["type"] == [""] and data["confirmed"] == ["on"]  # no type is chosen for you
    r = client.post("/library/entries", data={**data, **FIELDS, "achievement_text": ["I soldered it.\nMy team drew the case."],
                                              **own(("", "Team  size", "2", "all"), ("", "", "", "all"))})
    assert "Entry saved." in r.text and "/library/entries/1" in str(r.url)
    saved = library.get_entry(1)
    assert saved["source_doc_id"] is None and saved["confirmed"] == 1 and saved["stories_list"] == []
    assert saved["results_list"] == ["Runs for a year", "Used by 3 friends"] and saved["skills_list"] == ["Rust", "E-ink"]
    [a] = saved["achievements_list"]
    assert a == {"id": a["id"], "confirmed": True, "text": "I soldered it.\nMy team drew the case."}
    [p] = saved["properties_list"]  # an empty new row is dropped
    assert (p["name"], p["value"], p["seen_by"]) == ("Team size", "2", "all") and p["id"]
    assert "From:" not in r.text and "Team size" in r.text and "Runs for a year" in r.text
    assert "I soldered it. My team drew the case." in prompts.format_entries(library.confirmed_entries())


def test_errors_keep_everything_typed_and_save_nothing(client):
    typed = {**FIELDS, "type": "", "title": " ", "repository": "example.org/code", "achievement_id": ["", ""],
             "achievement_text": ["Typed one", "Typed two"], "removed": ["gone1"],
             **own(("", "", "No name yet", "letter"), ("", "GPA", "", "me"), ("", "x" * 61, "y" * 2001, "everyone"))}
    r = client.post("/library/entries", data=typed)
    for message in ("Choose a type.", "Write a title", "starting with https://", "Give this field a name.",
                    "Write the text, or remove this field.", "Use at most 60 characters.",
                    "Use at most 2,000 characters. This has 2,001.", "Choose who may see it."):
        assert message in r.text, message
    assert "Nothing is saved yet." in r.text and r.text.count('aria-invalid="true"') == 8
    back = entry_form_data(r.text)
    for key in ("what_i_did", "skills", "repository", "achievement_text", "removed", "property_name", "property_value"):
        value = typed[key]
        assert back[key] == (value if isinstance(value, list) else [value]), key
    assert back["property_seen_by"][:2] == ["letter", "me"] and library.list_entries() == []
    # Every message names its box, so a screen reader reads them together.
    for key in re.findall(r'aria-describedby="([^"]+)"', r.text):
        assert f'id="{key}"' in r.text


def test_an_entry_has_at_most_twenty_own_fields(client):
    many = own(*(("", f"Field {i}", "x", "all") for i in range(21)))
    assert "at most 20 fields of your own" in client.post("/library/entries", data={**FIELDS, **many}).text
    assert library.list_entries() == []


def test_edit_shows_what_is_saved_and_changes_only_what_you_change(client):
    from_notes()
    aid = add_read_achievement(1, "Built the queue", problem="Jobs were lost", result="None lost since", ownership="individual")
    db.execute("UPDATE library_entries SET confirmed = 1, stories = ?, properties = ?, links = ?, what_i_did = ? WHERE id = 1",
               (db.dumps([{"title": "Outage", "situation": "s", "task": "t", "action": "a", "result": "r"}]),
                db.dumps([{"id": "p1", "name": "Team size", "value": "4", "seen_by": "all"}]),
                db.dumps({"repository": "https://example.org/code"}), "Line one\r\n\r\nLine <two> & \"three\" "))
    before = library.get_entry(1)
    text = prompts.format_entries([before])
    assert "Entry saved." in edit(client, 1).text
    after = library.get_entry(1)
    changed = {k for k in before if before[k] != after[k]}
    assert changed <= {"updated_at", "links", "links_data"}
    assert after["links_data"]["repository"] == "https://example.org/code"
    assert prompts.format_entries([after]) == text  # opening and saving never makes a match look out of date
    # Now one field, and nothing else.
    edit(client, 1, title="Senior Engineer")
    assert library.get_entry(1)["title"] == "Senior Engineer"
    assert library.get_entry(1)["achievements_list"][0]["id"] == aid and library.get_entry(1)["stories_list"]


def test_an_old_achievement_shows_all_its_fields_and_keeps_them_until_you_edit_it(client):
    from_notes()
    aid = add_read_achievement(1, "Built the queue", "README.md", problem="Jobs were lost", approach="A write-ahead log",
                               result="None lost since", skills="Go", ownership="individual")
    db.execute("UPDATE library_entries SET confirmed = 1 WHERE id = 1")
    whole = ("Built the queue\nProblem: Jobs were lost\nApproach: A write-ahead log\nResult: None lost since\nSkills: Go\n"
             "Ownership: individual\nSource: README.md")
    assert entry_form_data(client.get("/library/entries/1/edit").text)["achievement_text"] == [whole]
    assert whole in client.get("/library/entries/1").text
    saved = library.get_entry(1)["achievements_list"][0]
    assert "Achievement " + db.dumps(saved) in prompts.format_entries(library.confirmed_entries())  # as before for the AI
    edit(client, 1, title="Renamed")
    assert library.get_entry(1)["achievements_list"][0]["problem"] == "Jobs were lost"
    edit(client, 1, achievement_text=[whole + "\nI did this alone."])
    assert library.get_entry(1)["achievements_list"] == [{"id": aid, "confirmed": True, "text": whole + "\nI did this alone."}]


def test_a_draft_stays_a_draft_until_you_confirm_it(client):
    from_notes()
    aid = add_read_achievement(1, "Maybe led it", confirmed=False)
    db.execute("UPDATE library_entries SET confirmed = 1 WHERE id = 1")
    page = client.get("/library/entries/1").text
    assert "Draft" in page and "doesn't use a draft" in page
    edit(client, 1, achievement_text=["I helped with it."])
    assert library.get_entry(1)["achievements_list"][0]["confirmed"] is False
    assert "I helped with it." not in prompts.format_entries(library.confirmed_entries())
    edit(client, 1, achievement_ok=[aid])
    assert library.get_entry(1)["achievements_list"][0] == {"id": aid, "confirmed": True, "text": "I helped with it."}


def test_only_what_you_removed_is_deleted(client):
    from_notes()
    one, two = add_read_achievement(1, "One"), add_read_achievement(1, "Two")
    db.execute("UPDATE library_entries SET properties = ? WHERE id = 1", (db.dumps(
        [{"id": "p1", "name": "A", "value": "1", "seen_by": "all"}, {"id": "p2", "name": "B", "value": "2", "seen_by": "me"}]),))
    # Added in another window after this form was opened: they are missing from it, and nobody removed them.
    client.post("/library/entries/1", data=FIELDS)
    entry = library.get_entry(1)
    assert [a["id"] for a in entry["achievements_list"]] == [one, two] and len(entry["properties_list"]) == 2
    client.post("/library/entries/1", data={**FIELDS, "removed": [one, "p2"]})
    entry = library.get_entry(1)
    assert [a["id"] for a in entry["achievements_list"]] == [two] and [p["id"] for p in entry["properties_list"]] == ["p1"]
    # An emptied box is a question, not a removal.
    r = client.post("/library/entries/1", data={**FIELDS, "achievement_id": [two], "achievement_text": [""]})
    assert "Write the text, or remove this achievement." in r.text and library.get_entry(1)["achievements_list"]


def test_confirm_and_remove(client):
    from_notes()
    page = client.get("/library/entries/1").text
    assert "Not confirmed" in page and 'class="btn primary" name="value" value="1"' in page
    client.post("/library/entries/1/confirm", data={"value": "1"})
    page = client.get("/library/entries/1").text
    assert ">Confirmed<" in page and "btn primary" not in page
    data = entry_form_data(client.get("/library/entries/1/edit").text)
    data.pop("confirmed")
    client.post("/library/entries/1", data=data)
    assert library.get_entry(1)["confirmed"] == 0
    add_read_achievement(1, "One")
    assert "Remove this entry with its 1 achievement?" in client.get("/library/entries/1/edit").text
    assert "Entry removed." in client.post("/library/entries/1/delete").text and library.get_entry(1) is None
    for r in (client.get("/library/entries/1"), client.get("/library/entries/1/edit"),
              client.post("/library/entries/1", data=FIELDS)):
        assert r.status_code == 404


# ------------------------------------------------------------------ an entry and its source


def test_a_waiting_change_never_overwrites_an_achievement_you_rewrote(client):
    items = deepcopy(ENTRIES["entries"])
    items[0]["achievements"] = [{"action": "Built the queue", "source": "notes", "result": "Fast"}]
    doc_id = from_notes(items)
    aid = library.get_entry(1)["achievements_list"][0]["id"]
    items[0]["achievements"][0]["result"] = "Very fast"
    library.replace_entries(doc_id, items)  # a re-read: the change waits, with the same id
    edit(client, 1, achievement_text=["I built the queue with Sam."], achievement_ok=[aid])
    [change] = library.proposals(doc_id)
    page = client.get(f"/library/docs/{doc_id}").text
    assert "I built the queue with Sam." in page and "Very fast" in page
    library.resolve(change["id"], {"action": "accept"})
    mine, found = library.get_entry(1)["achievements_list"]
    assert mine == {"id": aid, "confirmed": True, "text": "I built the queue with Sam."}
    assert found["result"] == "Very fast" and not found["confirmed"] and found["id"] != aid


def test_removing_a_course_folder_keeps_its_entries(env, client):
    fake_reads(env)
    doc_id = setup_course(make_course(env["tmp"]), ["proj-a"])
    tasks.run_pending_sync()
    library.confirm_doc(doc_id)
    entries = library.list_entries(doc_id)
    fields = {e["id"]: {k: v for k, v in e.items() if k != "source_doc_id"} for e in entries}
    text = prompts.format_entries(library.confirmed_entries())
    assert len(entries) == 2 and "Part of the course" in client.get(f"/library/entries/{entries[0]['id']}").text
    page = client.get(f"/library/docs/{doc_id}").text
    assert ("Remove this source? 2 entries stay in your library. The links between the course and its 1 project will be "
            "removed. Your files are not touched.") in page.replace("&#39;", "'")
    assert "Its entries stay in your library." in client.post(f"/library/docs/{doc_id}/delete").text
    left = library.list_entries()
    assert {e["id"]: {k: v for k, v in e.items() if k != "source_doc_id"} for e in left} == fields
    assert all(e["source_doc_id"] is None for e in left)
    assert prompts.format_entries(library.confirmed_entries()) == text
    for e in left:
        r = client.get(f"/library/entries/{e['id']}")
        assert r.status_code == 200 and "Part of the course" not in r.text and "From:" not in r.text
        assert client.get(f"/library/entries/{e['id']}/edit").status_code == 200


def test_the_removal_question_names_the_changes_that_wait(client):
    doc_id = from_notes()
    assert library.doc_details(doc_id)["removal_question"] == (
        "Remove this source? 2 entries stay in your library. Your files are not touched. This can't be undone.")
    library.replace_entries(doc_id, [])
    assert "2 changes that wait for you will be removed." in library.doc_details(doc_id)["removal_question"]


# ------------------------------------------------------------------ what the AI gets


def run_every_step(client, ident, url, fake) -> dict[str, str]:
    """Run every AI step that reads the library, and return the first prompt of each one.

    The first, because shortening a resume counts as tailor_resume too, and that call gets no library.
    """
    fake.calls.clear()
    fake.responses.update({
        "suggest_questions": {"questions": [{"question": "Why?", "kind": "behavioral", "why": "common"}]},
        "draft_answer": {"answer": "Because…", "used_entry_ids": [], "notes": ""},
        "profile_summary": {"summary": "Engineer.", "gaps": []}})
    client.post("/library/profile")
    finish()
    jobs.reanalyze(applications.get(ident)["job_id"])
    finish()
    client.post(f"{url}/resume/generate")
    finish()
    resume = versions.current(ident, "resume")["id"]
    client.post(f"{url}/workflow/review", data={"version": resume})
    finish()
    client.post(f"{url}/workflow/approve", data={"version": resume})
    client.post(f"{url}/cover/generate")
    finish()
    client.post(f"{url}/workflow/review", data={"kind": "cover_letter", "version": versions.current(ident, "cover_letter")["id"]})
    finish()
    client.post(f"{url}/questions/suggest")
    interview.queue_draft(interview.add_question(ident, "A hard problem?", "behavioral"))
    finish()
    return {task: prompt for task, prompt, _ in reversed(fake.calls)}


def test_every_ai_step_gets_an_entry_without_a_source_and_only_the_fields_you_allow(scenario):  # noqa: F811
    client, ident, url, fake = scenario
    client.post("/library/entries", data={**FIELDS, "achievement_id": "", "achievement_text": "I soldered the board.", **own(
        ("", "Team size", "Three friends", "all"), ("", "Lessons learned", "Order parts early", "letter"),
        ("", "Salary", "Topsecret pay", "me"))})
    assert library.get_entry(4)["title"] == "Tide Clock" and library.get_entry(4)["source_doc_id"] is None
    fake.responses["match_job"]["relevant_entry_ids"] = [4, 1]
    sent = run_every_step(client, ident, url, fake)
    for_all = {"profile_summary", "match_job", "tailor_resume", "verify_resume"}
    for_letter = {"cover_letter", "review_letter", "suggest_questions", "draft_answer"}
    assert set(sent) == for_all | for_letter | {"review_resume"}  # the last one gets the resume, never the library
    for task in for_all | for_letter:
        assert "Tide Clock" in sent[task] and "I soldered the board." in sent[task], task
        assert "Team size: Three friends" in sent[task], task
        assert ("Lessons learned: Order parts early" in sent[task]) == (task in for_letter), task
    assert "Tide Clock" not in sent["review_resume"]
    for task, prompt, _ in fake.calls:
        assert "Topsecret" not in prompt and "Salary" not in prompt, task
    for page in ("/library", "/library/entries/4", f"/jobs/{applications.get(ident)['job_id']}"):
        assert "Tide Clock" in client.get(page).text, page
    assert client.get(url).status_code == 200


def test_a_letter_only_field_makes_only_the_letter_out_of_date(scenario):  # noqa: F811
    client, ident, url, fake = scenario
    run_every_step(client, ident, url, fake)

    def stale():
        state = reviews.workspace(applications.get(ident), documents.get(ident, "resume"), documents.get(ident, "cover_letter"))
        return state["outdated_plan"], state["resume"]["stale"], state["cover_letter"]["stale"]

    assert stale() == (False, False, False)
    edit(client, 1, **own(("", "Salary", "Private", "me")))
    assert stale() == (False, False, False)
    edit(client, 1, **own(("", "Lessons learned", "Ask early", "letter")))
    assert stale() == (False, False, True)
    edit(client, 1, **own(("", "Team size", "4", "all")))
    assert stale() == (True, True, True)
