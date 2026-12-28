"""Import entries: folders, links, files, pasted text and course folders become new entries. Fake AI, made-up data."""

from __future__ import annotations

import re

import pytest
from docx import Document
from fastapi.testclient import TestClient

from jobdesk import db, tasks
from jobdesk.ai import engine as ai_engine
from jobdesk.ai import prompts, schemas
from jobdesk.main import app
from jobdesk.services import courses, entry_types, imports, lark, library, projects, sources
from conftest import add_entry, entry_form_data, save_part
from test_courses import make_course

WORK = {"type": "work", "title": "Backend Intern", "organization": "Example Startup", "location": "", "dates": "May 2022 - Aug 2022",
        "summary": "I worked on the search page.", "skills": ["Go", "Redis"], "achievements": ["I cached popular searches."],
        "stories": [{"title": "The slow page", "text": "The page was slow. I measured it, then added a cache."}],
        "gaps": ["How many people used it?"]}
PROJECT = {"type": "project", "title": "Recipe Finder", "organization": "Personal project", "summary": "I built a small web app.",
           "background": "I kept throwing food away.", "results": ["Finds a recipe in under a second", "5,000 recipes"],
           "skills": ["JavaScript"], "achievements": ["I wrote the search."], "lessons": [], "stories": [], "gaps": []}
COURSE = {"type": "course", "title": "", "organization": "", "dates": "", "topics": "Key-value stores and load testing", "skills": ["Go"],
          "achievements": ["I implemented a key-value store in homework 1."], "gpa": "", "stories": [], "gaps": []}


@pytest.fixture
def client(env):
    env["fake"].responses |= {"structure_document": {"entries": [WORK]}, "read_course": {"entry": COURSE},
                              "read_project": {"entry": PROJECT, "files_consulted": ["README.md", "./src/app.js", "made-up.md"]}}
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture
def folder(env):
    root = env["tmp"] / "recipe-finder"
    (root / "src").mkdir(parents=True)
    (root / "README.md").write_text("# Recipe Finder")
    (root / "src" / "app.js").write_text("// search")
    (root / ".env").write_text("KEY=1")
    return root


def bring_in(client, *lines, text: str = ""):
    """Send the import page, run the reads, and return the New entries page."""
    r = client.post("/library/import", data={"lines": "\n".join(map(str, lines)), "text": text})
    assert r.url.path == "/library/import/entries", r.text
    tasks.run_pending_sync()
    return client.get("/library/import/entries").text


def visible(page: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", page.split("<main")[1]).split())


# ------------------------------------------------------------------ one read each


def test_a_project_folder_gives_one_unconfirmed_entry(client, folder):
    page = bring_in(client, f"{folder}/")
    [entry] = library.list_entries()
    assert (entry["title"], entry["type"], entry["confirmed"]) == ("Recipe Finder", "project", 0)
    names = [f["id"] for f in entry["fields_list"]]
    assert names == ["organization", "summary", "background", "results", "skills", "achievements"]  # nothing for an empty field
    assert next(f["value"] for f in entry["fields_list"] if f["id"] == "results") == "Finds a recipe in under a second\n5,000 recipes"
    [source] = entry["sources_list"]
    assert source["ref"] == str(folder) and source["files"] == ["README.md", "src/app.js"] and source["skipped"] == [".env (secret)"]
    assert source["fingerprint"] == projects.scan(folder)["fingerprint"] and source["read_at"]
    assert "1 new entry" in visible(page) and "0 of 1 confirmed" in visible(page) and ">Done<" in page
    # No other AI step gets it before it is confirmed.
    assert "Recipe Finder" not in prompts.format_entries(library.confirmed_entries())
    shown = visible(client.get("/library/entries/1").text)
    assert "2 files read · 1 skipped" in shown and "Check the text below, also the achievements." in shown


def test_an_import_writes_each_lesson_on_its_own(client, env, folder):
    env["fake"].responses["read_project"] = {"entry": {**PROJECT, "lessons": [" Order early ", " ", "Ask first"]}, "files_consulted": []}
    bring_in(client, folder)
    lessons = library.get_entry(1)["lessons_list"]
    assert [x["text"] for x in lessons] == ["Order early", "Ask first"] and all(set(x) == {"id", "text"} for x in lessons)
    page = visible(client.get("/library/entries/1").text)
    assert "Lesson 1 Edit Remove… Order early" in page and "Lesson 2 Edit Remove… Ask first" in page
    for schema in (schemas.PROJECT["properties"]["entry"], schemas.STRUCTURE_DOC["properties"]["entries"]["items"]["anyOf"][1]):
        assert schema["properties"]["lessons"] == schemas.STR_LIST


def test_a_file_can_give_several_entries_and_confirm_covers_everything(client, env):
    path = env["tmp"] / "resume.docx"
    doc = Document()
    doc.add_paragraph("Alex Example")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Backend Intern", "Example Startup"
    doc.save(str(path))
    skills = {"type": "other", "title": "Skills", "summary": "", "skills": ["Python, Go", "go"], "stories": [], "gaps": []}
    env["fake"].responses["structure_document"] = {"entries": [WORK, WORK, skills]}  # the AI repeats one
    bring_in(client, path)
    assert "Backend Intern\nExample Startup" in env["fake"].calls[-1][1]  # text in a table isn't lost
    work, other = library.list_entries()
    assert other["title"] == "Skills" and other["skills_list"] == ["Python", "Go"]
    assert work["gaps_list"] == ["How many people used it?"] and work["sources_list"][0]["files"] == ["resume.docx"]
    assert work["stories_list"][0]["draft"] == 1
    client.post("/library/entries/1/confirm", data={"value": "1", "list": "1"})
    text = prompts.format_entries(library.confirmed_entries())
    assert "I cached popular searches." in text and "Story — The slow page: The page was slow." in text and "Skills and tools: Go, Redis" in text
    assert library.get_entry(1)["stories_list"][0]["draft"] == 0


def test_pasted_text_has_no_source_and_isnt_kept(client, env):
    page = bring_in(client, text="  I was a backend intern.  ")
    assert "text the user pasted" in env["fake"].calls[-1][1] and "I was a backend intern." in env["fake"].calls[-1][1]
    assert library.get_entry(1)["sources_list"] == [] and "Pasted text" in page
    assert db.one("SELECT text FROM imports")["text"] == ""
    assert "No Source. Click Edit to add a folder, link or file." in visible(client.get("/library/entries/1").text)


def test_a_lark_page(client, env, monkeypatch):
    link = "https://example.larksuite.com/wiki/abc"
    r = client.post("/library/import", data={"lines": link})
    assert "first save your Lark login in Settings" in r.text and link in r.text and not db.query("SELECT * FROM imports")
    db.set_setting("lark_app_id", "x")
    db.set_setting("lark_app_secret", "y")
    monkeypatch.setattr(lark.LarkClient, "page", lambda self, url: ("Intern notes", "I was a backend intern."))
    bring_in(client, link)
    prompt = env["fake"].calls[-1][1]
    assert "a page from the user's Lark Wiki" in prompt and "Lark page “Intern notes”" in prompt
    assert library.get_entry(1)["sources_list"][0]["ref"] == link


# ------------------------------------------------------------------ several at once


def test_several_lines_go_on_when_one_fails(client, env, folder):
    gone = env["tmp"] / "old-app"
    page = bring_in(client, gone, folder, folder, "", text="I was a backend intern.")
    assert len(db.query("SELECT * FROM imports")) == 3  # the repeated line counts once
    assert [e["title"] for e in library.list_entries()] == ["Backend Intern", "Recipe Finder"]
    assert ">Failed<" in page and f"This folder isn’t there: {gone}. Check the path." in page and "Try again" in page
    # Try again, when the folder is back.
    gone.mkdir()
    (gone / "README.md").write_text("A timer")
    env["fake"].responses["read_project"] = {"entry": {**PROJECT, "title": "Old App"}, "files_consulted": []}
    failed = next(t for t in db.query("SELECT * FROM tasks") if t["status"] == "error")
    client.post(f"/tasks/{failed['id']}/retry")
    tasks.run_pending_sync()
    assert "Old App" in client.get("/library/import/entries").text and len(library.list_entries()) == 3


def test_an_import_is_saved_with_its_task_or_not_at_all(client, folder, monkeypatch):
    def stopped(*args, **kwargs):
        raise KeyboardInterrupt  # the app stops at the second line
    real = tasks.add
    monkeypatch.setattr(tasks, "add", lambda conn, kind, label, *rest: stopped() if "notes" in label else real(conn, kind, label, *rest))
    with pytest.raises(KeyboardInterrupt):
        imports.start(f"{folder}\n/Users/you/notes.md", "")
    assert not db.query("SELECT id FROM imports") and not db.query("SELECT id FROM tasks")
    for path in ("/library", "/library/import", "/library/import/entries"):
        assert client.get(path).status_code == 200


def test_the_usage_limit_pauses_one_line(client, env, folder):
    env["fake"].responses["read_project"] = ai_engine.UsageLimitError("Claude plan usage limit reached.")
    page = bring_in(client, folder, text="I was a backend intern.")
    assert ">Paused<" in page and "usage limit" in page and ">Done<" in page and "1 of 2" in visible(page)


def test_reading_the_same_thing_again_adds_nothing(client, env, folder):
    bring_in(client, folder)
    page = bring_in(client, folder)
    assert len(library.list_entries()) == 1 and "No new entries · already in your library: Recipe Finder" in visible(page)
    # An entry that the user renamed is named too, because it has this Source.
    save_part(client, 1, "head", title="My Recipes")
    page = visible(bring_in(client, folder))
    assert "1 new entry · already in your library: My Recipes" in page and len(library.list_entries()) == 2


def test_same_title_at_another_place_is_another_entry(client, env):
    add_entry("work", "Backend  intern", organization="example startup")
    add_entry("work", "Backend Intern", organization="Another Company")
    env["fake"].responses["structure_document"] = {"entries": [
        WORK, {**WORK, "organization": "Third Company", "dates": "2023"}, {**WORK, "organization": "Third Company", "dates": "2024"}]}
    page = visible(bring_in(client, text="x"))
    assert "2 new entries · already in your library: Backend intern" in page.replace("Backend  intern", "Backend intern")
    assert len(library.list_entries()) == 4  # the same role twice in one text, at different times, stays two entries


def test_the_same_role_at_another_time_is_another_entry(client, env):
    role = {**WORK, "title": "Teaching Assistant", "organization": "Example University", "stories": [], "gaps": []}
    add_entry("work", "Teaching Assistant", organization="Example University", dates="Sep 2023 - Dec 2023")
    env["fake"].responses["structure_document"] = {"entries": [
        {**role, "dates": "Sep 2023 – Dec 2023"},  # the same time, written with a longer dash
        {**role, "dates": "Sep 2024 - Dec 2024"}, {**role, "dates": ""}]}
    page = visible(bring_in(client, text="x"))
    assert "1 new entry · already in your library: Teaching Assistant" in page
    assert "Teaching Assistant · Example University · Sep 2024 - Dec 2024" in page  # the dates tell the two apart
    assert [e["dates"] for e in library.list_entries()] == ["Sep 2023 - Dec 2023", "Sep 2024 - Dec 2024"]


def test_new_skills_of_an_entry_that_is_left_out_are_named(client, env):
    known = add_entry("other", "Skills", skills="Python, Go")
    add_entry("project", "Word Counter", skills="Redis")
    skills = {"type": "other", "title": "Skills", "summary": "", "skills": ["python", "Docker, Rust", "Redis", "docker"], "stories": [], "gaps": []}
    env["fake"].responses["structure_document"] = {"entries": [skills]}
    page = bring_in(client, text="x")
    assert "New skills left out: Docker, Rust. To add them, edit Skills." in visible(page).replace(" .", ".")  # Redis is in another entry
    assert f'href="/library/entries/{known}?edit=skills"' in page
    assert library.get_entry(known)["skills_list"] == ["Python", "Go"]  # the import changes nothing in it
    save_part(client, known, "skills", field__skills="Python, Go, docker")
    assert "New skills left out: Rust ." in visible(client.get("/library/import/entries").text)


def test_a_new_import_joins_the_list_until_all_is_checked(client, env, folder):
    bring_in(client, folder)
    page = bring_in(client, text="I was a backend intern.")
    assert "Recipe Finder" in page and "Backend Intern" in page
    assert "2 new entries to check." in client.get("/library").text
    client.post("/library/import/confirm", data={"entry": ["1", "2"]})
    page = client.get("/library").text
    assert "to check." not in page and "See the new entries" not in page
    env["fake"].responses["structure_document"] = {"entries": []}
    page = bring_in(client, text="Nothing about me.")
    assert "Recipe Finder" not in page and "No new entries. The AI found nothing about your experience there." in visible(page)


# ------------------------------------------------------------------ checking the new entries


def test_confirm_all_confirms_only_what_the_page_showed(client, env, folder):
    page = bring_in(client, folder, text="I was a backend intern.")
    assert "Confirm all 2…" in page and "data-confirm=\"Confirm all 2 entries?" in page
    assert "2 entries confirmed" in client.post("/library/import/confirm", data={"entry": re.findall(r'name="entry" value="(\d+)"', page)}).text
    env["fake"].responses["structure_document"] = {"entries": [{**WORK, "title": t} for t in ("One", "Two")]}
    bring_in(client, text="x")
    r = client.post("/library/import/confirm", data={"entry": ["3", "1", "99"]})
    assert "1 entry confirmed" in r.text and [e["confirmed"] for e in library.list_entries()] == [1, 1, 0, 1]


def test_the_new_entries_have_their_own_order(client, folder):
    add_entry("work", "An old one")
    bring_in(client, folder, text="I was a backend intern.")
    page = visible(client.get("/library/entries/2").text)
    assert "New entries › Entry #2" in page and "1 of 2 new" in page and "Next →" in page and "← Previous" not in page
    assert "1 of 3" in visible(client.get("/library/entries/1").text)
    client.post("/library/import/confirm", data={"entry": ["2", "3"]})
    assert " new" not in visible(client.get("/library/entries/2").text).split("project")[0]


def test_removing_a_new_entry_takes_its_draft_stories_and_keeps_yours(client):
    bring_in(client, text="I was a backend intern.")
    mine = library.save_story("My own", "I wrote this one.", 1)
    page = client.get("/library/import/entries").text
    question = "The story that came with it goes too. Its story stays in Behavioral stories."
    assert question in page and question in client.get("/library/entries/1").text
    r = client.post("/library/entries/1/delete", data={"list": "1"})
    assert r.url.path == "/library/import/entries" and library.list_entries() == []
    assert [s["id"] for s in library.list_stories()] == [mine]
    assert "slow page" not in prompts.format_entries([], letter=True)


def test_a_draft_story_that_you_save_is_yours(client):
    bring_in(client, text="I was a backend intern.")
    client.post("/library/stories/1", data={"title": "The slow page", "text": "Checked by me.", "entry": "1"})
    client.post("/library/entries/1/delete")
    assert library.get_story(1)["text"] == "Checked by me."


# ------------------------------------------------------------------ what can't be read


@pytest.mark.parametrize("line,message", [
    ("", "Write a link or file, or paste text below."),
    ("https://example.com/blog", "The app can’t read this link: https://example.com/blog."),
    ("projects/recipe", "Write the whole path, starting with /: projects/recipe"),
    ("{tmp}/photo.png", "It reads .docx, .pdf, .md and .txt files."),
    ("{tmp}/my-secrets.txt", "because it may hold a password"),
])
def test_errors_keep_what_was_typed_and_read_nothing(client, env, line, message):
    for name in ("photo.png", "my-secrets.txt"):
        (env["tmp"] / name).write_text("x")
    line = line.format(tmp=env["tmp"])
    r = client.post("/library/import", data={"lines": f"/Users/you/notes.md\n{line}" if line else "", "text": ""})
    assert r.status_code == 200 and message in r.text and 'aria-invalid="true"' in r.text
    assert line in r.text and "/Users/you/notes.md" in r.text or not line
    assert not db.query("SELECT * FROM imports") and not env["fake"].calls


def test_what_the_task_finds_out(client, env):
    (env["tmp"] / "empty").mkdir()
    (env["tmp"] / "blank.md").write_text("  \n")
    (env["tmp"] / "broken.pdf").write_bytes(b"not a pdf")
    page = bring_in(client, *(env["tmp"] / n for n in ("empty", "blank.md", "broken.pdf", "gone.docx")))
    for message in ("There is no file in this folder that the app can read", "There is no text in blank.md",
                    "The app couldn’t open this file", "This file isn’t there"):
        assert message in page
    assert not env["fake"].calls and not library.list_entries()


def test_a_long_file_is_cut_and_says_so(client, env, monkeypatch):
    monkeypatch.setattr(sources, "MAX_CHARS", 50)
    (env["tmp"] / "notes.md").write_text("A" * 40 + "B" * 40)
    bring_in(client, env["tmp"] / "notes.md")
    assert "A" * 40 + "B" * 10 in env["fake"].calls[-1][1] and "B" * 11 not in env["fake"].calls[-1][1]
    assert library.get_entry(1)["sources_list"][0]["skipped"] == ["notes.md (partly read: the first 50 characters)"]


def test_the_answer_has_exactly_the_fields_of_its_type():
    kinds = {s["properties"]["type"]["enum"][0]: set(s["properties"]) for s in schemas.STRUCTURE_DOC["properties"]["entries"]["items"]["anyOf"]}
    assert set(kinds) == {"work", "project", "course", "education", "other"}
    assert "results" in kinds["project"] and "results" not in kinds["work"] and "topics" in kinds["course"] and "link" not in kinds["project"]
    for item in (WORK, PROJECT, COURSE):
        assert set(item) == kinds[item["type"]]


def test_a_renamed_field_gets_the_users_name(client, folder):
    fields = entry_types.get("project")["fields"]
    db.execute("UPDATE entry_types SET fields = ? WHERE key = 'project'",
               (db.dumps([{**f, "name": "Why"} if f["id"] == "background" else f for f in fields]),))
    bring_in(client, folder)
    assert "Why: I kept throwing food away." in prompts.format_entries(library.list_entries())


# ------------------------------------------------------------------ a course folder


def course_form(root, **more) -> dict:
    return {"folder": str(root), "shown": str(root), "name": "Example Systems", "school": "Example University", "dates": "Fall 2026", **more}


def test_a_course_folder_gives_the_course_and_its_projects(client, env):
    root = make_course(env["tmp"])
    r = client.post("/library/import/course", data=course_form(root, projects=["proj-a"]))
    assert r.url.path == "/library/import/entries"
    env["fake"].responses["read_project"] = {"entry": {**PROJECT, "title": "Proj A", "organization": "wrong"}, "files_consulted": ["README.md"]}
    tasks.run_pending_sync()
    project, course = library.list_entries()
    assert (project["title"], project["organization"], project["type"]) == ("Proj A", "Example Systems", "project")
    assert (course["title"], course["organization"], course["dates"]) == ("Example Systems", "Example University", "Fall 2026")
    assert course["skills_list"] == ["Go"] and "Key-value stores" in str(course["fields_list"])
    assert [e["sources_list"][0]["ref"] for e in (project, course)] == [str(root / "proj-a"), str(root)]
    prompt = next(p for kind, p, _ in env["fake"].calls if kind == "read_course")
    assert "Homework 1" in prompt and "The proj-a project" not in prompt and "PASSWORD" not in prompt and "proj-a/" in prompt
    # Read on the course sees the same documents, so nothing has changed since.
    assert sources.load(str(root), course=True, entry_id=course["id"])["fingerprint"] == course["sources_list"][0]["fingerprint"]


def test_a_course_without_documents_needs_no_ai(client, env):
    root = env["tmp"] / "bare"
    root.mkdir()
    client.post("/library/import/course", data=course_form(root))
    tasks.run_pending_sync()
    [entry] = library.list_entries()
    assert entry["title"] == "Example Systems" and entry["type"] == "course" and not env["fake"].calls


def test_the_course_form(client, env):
    root = make_course(env["tmp"])
    (root / "proj-b" / courses.MARKER).write_text("made up")
    page = client.get("/library/import/course").text
    assert "Which subfolders" not in page and "Read and create 1 entry" in page
    # Choosing a folder shows its subfolders, fills in its name, and ticks the marked ones.
    page = client.post("/library/import/course", data={"folder": str(root), "shown": "", "redraw": "1"}).text
    data = entry_form_data(page)
    assert data["name"] == ["course"] and data["projects"] == ["proj-b"] and data["shown"] == [str(root)] and "Read and create 2 entries" in page
    # What was typed and ticked stays when something is missing.
    page = client.post("/library/import/course", data=course_form(root, name="", projects=["hw1"])).text
    assert "Write the course’s name." in page and entry_form_data(page)["projects"] == ["hw1"] and entry_form_data(page)["school"] == ["Example University"]
    # A folder whose subfolders the page never showed isn't read yet.
    page = client.post("/library/import/course", data=course_form(root, shown="")).text
    assert "Tick the projects." in page and "proj-a/" in page
    for folder, message in (("", "Choose the course’s folder."), (str(root / "nope"), "This folder isn’t there")):
        assert message in client.post("/library/import/course", data=course_form(root, folder=folder)).text
    (root / "proj-a" / "part").mkdir()
    page = client.post("/library/import/course", data=course_form(root, projects=["proj-a", "proj-a/part"])).text
    assert "Untick one of them." in page
    assert not db.query("SELECT * FROM imports")


def test_a_project_folder_has_its_own_form(client, env, folder):
    page = client.get("/library/import").text
    assert "<h2>A project folder</h2>" in page and page.count('name="folder"') == 1 and "Links or files (one per line)" in page
    assert "Choose a folder first." in client.post("/library/import", data={"folder": ""}).text
    assert not db.query("SELECT * FROM imports")
    r = client.post("/library/import", data={"folder": str(folder)})
    assert r.url.path == "/library/import/entries" and [x["ref"] for x in db.query("SELECT ref FROM imports")] == [str(folder)]


def test_the_ways_to_import(client):
    page = client.get("/library").text
    assert 'href="/library/import">Import them</a>' in page and 'class="btn" href="/library/import"' in page
    assert 'href="/library/import"' in client.get("/library/entries/new").text
    assert client.get("/library/import/entries").url.path == "/library/import"  # nothing was imported yet
