"""Course folders: setup, reads, retries, matching and conversion. Fake AI, made-up folders only."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jobdesk import db, tasks
from jobdesk.ai import engine as ai_engine
from jobdesk.ai import prompts
from jobdesk.main import app
from jobdesk.services import courses, library, projects

ROOT_SETUP = {"name": "CS 1000 Example Systems", "school": "Example University", "term": "Fall 2026"}


def entry(title: str, **extra) -> dict:
    return {"type": "project", "title": title, "organization": "", "location": "", "dates": "", "what_i_did": f"I built {title}.",
            "results": [], "skills": ["Go"], "stories": [], "summary": "", "gaps": [], "achievements": [], **extra}


def make_course(tmp: Path, projects_: tuple[str, ...] = ("proj-a", "proj-b")) -> Path:
    root = tmp / "course"
    (root / "hw1").mkdir(parents=True)
    (root / "syllabus.md").write_text("Syllabus. Topics: Kubernetes, Raft, load testing.")
    (root / "hw1" / "README.md").write_text("Homework 1: I implemented a key-value store.")
    (root / "hw1" / "main.go").write_text("package main // code is never sent to the course read")
    (root / "secret-plan.md").write_text("PASSWORD=hunter2")
    for name in projects_:
        (root / name).mkdir()
        (root / name / "README.md").write_text(f"# {name}\nThe {name} project.")
    outside = tmp / "outside"
    outside.mkdir()
    (outside / "private.md").write_text("OUTSIDE-TEXT must never reach the AI")
    (root / "linked.md").symlink_to(outside / "private.md")
    (root / "linked-dir").symlink_to(outside, target_is_directory=True)
    return root


def fake_reads(env, course_entry: dict | None = None) -> None:
    def project(prompt: str) -> dict:
        name = re.search(r'\("([^"]+)"\)', prompt).group(1)  # the folder name the prompt names
        return {"entry": entry(f"Project {name}"), "files_consulted": ["README.md"]}

    env["fake"].responses["read_project"] = project
    env["fake"].responses["read_course"] = {"entry": course_entry or entry(
        "ignored", type="course", what_i_did="I implemented a key-value store in homework 1.", skills=["Kubernetes", "Raft"])}


def setup_course(root: Path, ticked: list[str], **values) -> int:
    doc_id = projects.add_folder(str(root), read=False)
    courses.save_setup(doc_id, courses.parse_setup(root, {**ROOT_SETUP, **values}, ticked))
    return doc_id


def calls(env, kind: str) -> list:
    return [c for c in env["fake"].calls if c[0] == kind]


# ------------------------------------------------------------------ reading a course


@pytest.mark.parametrize("ticked", [[], ["proj-a"], ["proj-a", "proj-b", "hw1"]])
def test_a_course_with_zero_one_or_three_projects(env, ticked):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ticked)
    tasks.run_pending_sync()
    entries = library.list_entries(doc_id)
    assert sorted(e["folder"] for e in entries if e["type"] == "project") == sorted(ticked)
    [course] = [e for e in entries if e["type"] == "course"]
    assert course["title"] == "CS 1000 Example Systems" and course["organization"] == "Example University"
    assert course["dates"] == "Fall 2026" and course["folder"] == "" and not course["confirmed"]
    assert all(e["organization"] == "Example University · CS 1000 Example Systems" for e in entries if e["type"] == "project")
    assert len(calls(env, "read_project")) == len(ticked) and len(calls(env, "read_course")) == 1
    assert library.get_doc(doc_id)["status"] == "ready"


def test_adding_a_course_reads_nothing_until_the_setup_is_saved(env):
    root = make_course(env["tmp"])
    (root / "proj-a" / "tailorbird.md").write_text("## My contribution\n- the load tests")
    fake_reads(env)
    with TestClient(app) as client:
        r = client.post("/library/projects", data={"path": str(root), "kind": "course"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/library/course-setup?path=")
        page = client.get(r.headers["location"]).text
        assert db.query("SELECT * FROM source_docs") == [] and env["fake"].calls == []
        # The folder with a tailorbird.md is ticked for you; you can untick it.
        assert re.search(r'value="proj-a"\s+checked', page) and not re.search(r'value="proj-b"\s+checked', page)
        assert "linked-dir" not in page and "1 project ticked · 2 AI reads" in page
        r = client.post("/library/course-setup", data={"path": str(root), **ROOT_SETUP}, follow_redirects=False)
        assert r.status_code == 303
    doc = db.one("SELECT * FROM source_docs")
    assert library.setup_of(doc)["projects"] == []
    tasks.run_pending_sync()
    assert calls(env, "read_project") == [] and len(calls(env, "read_course")) == 1


def test_course_without_documents_makes_its_entry_without_an_ai_call(env):
    root = env["tmp"] / "bare"
    (root / "proj-a").mkdir(parents=True)
    (root / "proj-a" / "main.go").write_text("package main")
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    assert calls(env, "read_course") == []
    assert {e["type"] for e in library.list_entries(doc_id)} == {"course", "project"}


def test_course_read_sees_only_course_documents(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    [(_, prompt, kwargs)] = calls(env, "read_course")
    assert "Syllabus" in prompt and "Homework 1" in prompt
    for never in ("OUTSIDE-TEXT", "PASSWORD", "code is never sent", "The proj-a project"):
        assert never not in prompt
    assert kwargs.get("tools", ()) == () and "cwd" not in kwargs
    # The project read runs inside its own folder, with every link blocked.
    (root / "proj-a" / "docs-link").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    info = projects.scan(root / "proj-a")
    assert "docs-link" in info["links"] and "Read(./docs-link/**)" in projects.deny_rules(info["links"])
    assert "Read(./linked.md)" in projects.deny_rules(projects.scan(root)["links"])


def test_project_reads_in_a_course_get_link_deny_rules(env):
    root = make_course(env["tmp"])
    (root / "proj-a" / "shared").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    fake_reads(env)
    setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    [(_, _, kwargs)] = calls(env, "read_project")
    assert Path(kwargs["cwd"]) == (root / "proj-a") and kwargs["block_secrets"] is True
    assert "Read(./shared/**)" in kwargs["deny"] and "Grep(./shared)" in kwargs["deny"]


def test_course_text_has_a_limit_and_lists_what_it_left_out(env, monkeypatch):
    root = make_course(env["tmp"])
    monkeypatch.setattr(courses, "MAX_COURSE_CHARS", 80)
    paths, left_out = courses.course_files(root, [])
    docs = courses.course_text(root, paths)
    assert docs["included"][0] == "syllabus.md" and len(docs["text"]) <= 80
    assert any("over the 80 character limit" in x for x in docs["left_out"])
    assert "secret-plan.md (secret)" in left_out
    assert not any("linked" in str(p) for p in paths)


# ------------------------------------------------------------------ the setup


def test_setup_refuses_a_folder_inside_another_ticked_folder(env):
    root = make_course(env["tmp"])
    (root / "proj-a" / "part").mkdir()
    with pytest.raises(ValueError, match="inside proj-a/"):
        courses.parse_setup(root, ROOT_SETUP, ["proj-a", "proj-a/part"])
    for bad in ["../outside", "linked-dir", ".git", "proj-a/part/deeper"]:
        with pytest.raises(ValueError):
            courses.parse_setup(root, ROOT_SETUP, [bad])
    with pytest.raises(ValueError, match="course name"):
        courses.parse_setup(root, {"name": " "}, [])
    with TestClient(app) as client:  # the page keeps what you typed and ticked
        page = client.post("/library/course-setup", data={"path": str(root), **ROOT_SETUP, "name": "My course",
                                                          "projects": ["proj-a", "proj-a/part"]}).text
        assert "inside proj-a/" in page and 'value="My course"' in page and re.search(r'value="proj-a/part"\s+checked', page)
    assert db.query("SELECT * FROM source_docs") == []


def test_setup_cant_change_while_a_read_is_busy(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])
    with pytest.raises(ValueError, match="in progress"):
        courses.save_setup(doc_id, courses.parse_setup(root, ROOT_SETUP, ["proj-b"]))
    with TestClient(app) as client:
        assert "Save and read</button>" in client.get(f"/library/docs/{doc_id}/setup").text
        assert 'disabled aria-describedby="setup-busy">Change setup' in client.get(f"/library/docs/{doc_id}").text
    assert library.setup_of(library.get_doc(doc_id))["projects"] == ["proj-a"]


def test_setup_changed_during_a_read_saves_nothing(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])

    def change_setup(prompt):
        db.execute("UPDATE source_docs SET setup = ? WHERE id = ?", (db.dumps({**ROOT_SETUP, "projects": []}), doc_id))
        return {"entry": entry("x", type="course")}

    env["fake"].responses["read_course"] = change_setup
    tasks.run_pending_sync()
    assert library.list_entries(doc_id) == []
    assert "setup changed" in library.get_doc(doc_id)["error"]


def test_a_ticked_folder_that_is_gone_fails_before_any_ai_call(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a", "proj-b"])
    (root / "proj-b" / "README.md").unlink()
    (root / "proj-b").rmdir()
    tasks.run_pending_sync()
    assert env["fake"].calls == []
    assert "proj-b/" in library.get_doc(doc_id)["error"] and library.list_entries(doc_id) == []


# ------------------------------------------------------------------ retries


def test_usage_limit_on_the_last_read_retries_only_that_read(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    good = env["fake"].responses["read_course"]
    env["fake"].responses["read_course"] = ai_engine.UsageLimitError("limit reached")
    doc_id = setup_course(root, ["proj-a", "proj-b"])
    tasks.run_pending_sync()
    task = tasks.latest_for("source_doc", doc_id)
    assert task["status"] == "waiting" and library.list_entries(doc_id) == []  # nothing saved before the end
    assert len(calls(env, "read_project")) == 2
    env["fake"].responses["read_course"] = good
    tasks.retry_now(task["id"])
    tasks.run_pending_sync()
    assert len(calls(env, "read_project")) == 2 and len(calls(env, "read_course")) == 2  # only the course again
    assert len(library.list_entries(doc_id)) == 3


# ------------------------------------------------------------------ matching and converting


def blended_project(env, root: Path) -> int:
    """A course folder read the old way: one confirmed project entry with confirmed achievements."""
    env["fake"].responses["read_project"] = {"entry": entry("CS 1000: course projects", achievements=[
        {"problem": "", "action": "Built the store", "approach": "", "result": "", "skills": "", "source": "hw1/README.md",
         "ownership": "individual"}]), "files_consulted": ["README.md"]}
    doc_id = projects.add_folder(str(root))
    tasks.run_pending_sync()
    [old] = library.list_entries(doc_id)
    aid = old["achievements_list"][0]["id"]
    library.save_evidence(old["id"], {"id": aid, "action": "Built the store", "source": "hw1/README.md", "confirmed": "on"})
    library.set_confirmed(old["id"], True)
    return old["id"]


def test_converting_keeps_the_old_entry_until_you_choose(env):
    root = make_course(env["tmp"])
    old_id = blended_project(env, root)
    doc_id = library.get_entry(old_id)["source_doc_id"]
    fake_reads(env)
    with TestClient(app) as client:
        assert "Set up as a course" in client.get(f"/library/docs/{doc_id}").text
        client.post(f"/library/docs/{doc_id}/setup", data={**ROOT_SETUP, "projects": ["proj-a", "proj-b"]})
        tasks.run_pending_sync()
        # The old entry is untouched and still confirmed; the new ones wait as proposals.
        old = library.get_entry(old_id)
        assert old["confirmed"] and old["achievements_list"][0]["confirmed"]
        pending = library.proposals(doc_id)
        assert sum(p["new"] for p in pending) == 3 and [p["entry_id"] for p in pending if p["missing"]] == [old_id]
        page = client.get(f"/library/docs/{doc_id}").text
        assert "Previous entry" in page and "1 achievement · 1 confirmed" in page and "data-confirm=" in page
        for p in pending:
            if p["new"]:
                client.post(f"/library/proposals/{p['id']}", data={"action": "accept"})
        missing = next(p for p in library.proposals(doc_id) if p["missing"])
        client.post(f"/library/proposals/{missing['id']}", data={"action": "keep"})
    assert library.get_entry(old_id)["confirmed"] and library.proposals(doc_id) == []
    folders = sorted(e["folder"] for e in library.list_entries(doc_id))
    assert folders == ["", "", "proj-a", "proj-b"]  # the old entry, the course, two projects
    # The course links to its ticked projects only, not to the old entry you kept.
    course = next(e for e in library.list_entries(doc_id) if e["type"] == "course")
    with TestClient(app) as client:
        links = client.get(f"/library/entries/{course['id']}").text.split("Projects from this course:")[1].split("</p>")[0]
        old_page = client.get(f"/library/entries/{old_id}").text
    assert f"/library/entries/{old_id}\"" not in links and links.count("/library/entries/") == 2
    assert "Part of the course" not in old_page


def test_remove_deletes_only_the_missing_entry(env):
    root = make_course(env["tmp"])
    old_id = blended_project(env, root)
    doc_id = library.get_entry(old_id)["source_doc_id"]
    fake_reads(env)
    courses.save_setup(doc_id, courses.parse_setup(root, ROOT_SETUP, []))
    tasks.run_pending_sync()
    new = next(p for p in library.proposals(doc_id) if p["new"])
    library.resolve(new["id"], {"action": "remove"})  # remove does nothing to a new entry's proposal
    assert library.get_entry(old_id) is not None
    missing = next(p for p in library.proposals(doc_id) if p["missing"])
    with TestClient(app) as client:
        r = client.post(f"/library/proposals/{missing['id']}", data={"action": "remove"}, follow_redirects=False)
        assert "Entry%20removed" in r.headers["location"]
    assert library.get_entry(old_id) is None


def test_a_course_never_takes_over_the_old_projects_achievements(env):
    # Codex's reproduction: one old project entry, then a course with no projects.
    root = make_course(env["tmp"])
    old_id = blended_project(env, root)
    doc_id = library.get_entry(old_id)["source_doc_id"]
    fake_reads(env)
    courses.save_setup(doc_id, courses.parse_setup(root, ROOT_SETUP, []))
    tasks.run_pending_sync()
    pending = library.proposals(doc_id)
    [course] = [p for p in pending if p["new"]]
    assert course["entry"]["type"] == "course" and course["entry"]["achievements"] == []
    assert any(p["missing"] and p["entry_id"] == old_id for p in pending)


def test_projects_with_the_same_title_stay_two_entries(env):
    root = make_course(env["tmp"])
    env["fake"].responses["read_project"] = {"entry": entry("Final project"), "files_consulted": []}
    env["fake"].responses["read_course"] = {"entry": entry("x", type="course")}
    doc_id = setup_course(root, ["proj-a", "proj-b"])
    tasks.run_pending_sync()
    assert sorted(e["folder"] for e in library.list_entries(doc_id) if e["title"] == "Final project") == ["proj-a", "proj-b"]
    # A re-read matches each one by its folder: nothing new, nothing missing.
    (root / "proj-a" / "NOTES.md").write_text("new notes")
    projects.check_all()
    tasks.run_pending_sync()
    assert library.proposals(doc_id) == [] and len(library.list_entries(doc_id)) == 3


def test_a_reread_keeps_edited_and_confirmed_entries(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    library.confirm_doc(doc_id)
    project = next(e for e in library.list_entries(doc_id) if e["folder"] == "proj-a")
    db.execute("UPDATE library_entries SET summary = 'Edited by me' WHERE id = ?", (project["id"],))
    (root / "proj-a" / "NOTES.md").write_text("new notes")
    # The AI names the project differently this time: it is still the same folder, so a change, not a new entry.
    env["fake"].responses["read_project"] = {"entry": entry("A renamed project"), "files_consulted": []}
    assert projects.check_all() == 1
    tasks.run_pending_sync()
    after = library.get_entry(project["id"])
    assert after["confirmed"] and after["summary"] == "Edited by me" and after["title"] == "Project proj-a"
    [change] = library.proposals(doc_id)
    assert change["entry_id"] == project["id"] and not change["new"] and not change["missing"]
    # Remove only applies to an entry missing from the read, never to one with proposed changes.
    library.resolve(change["id"], {"action": "remove"})
    assert library.get_entry(project["id"]) is not None


def test_a_document_reread_needs_the_same_type_to_match(env):
    doc_id, _ = library.upsert_doc("manual", "notes", "Notes", "text")
    library.replace_entries(doc_id, [entry("Thing")])
    library.replace_entries(doc_id, [entry("Thing", type="other")])
    pending = library.proposals(doc_id)
    assert sorted((p["new"], p["missing"]) for p in pending) == [(False, True), (True, False)]


# ------------------------------------------------------------------ using a course


def test_course_topics_are_labelled_as_studied(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, [])
    tasks.run_pending_sync()
    library.confirm_doc(doc_id)
    text = prompts.format_entries(library.confirmed_entries())
    assert "Topics studied: Kubernetes, Raft" in text and "Coursework: I implemented" in text
    assert "Skills and tools: Kubernetes" not in text
    assert "never work or project experience" in prompts.text("truth_rules")
    with TestClient(app) as client:
        course = next(e for e in library.list_entries(doc_id) if e["type"] == "course")
        page = client.get(f"/library/entries/{course['id']}").text
        assert "Topics studied" in page and "Relevant coursework: <strong>CS 1000 Example Systems" in page


def test_a_confirmed_course_can_be_ticked_for_relevant_coursework(env):
    from jobdesk.services import documents
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    library.confirm_doc(doc_id)
    course = next(e for e in library.confirmed_entries() if e["type"] == "course")
    app_row = {"preferences": db.dumps({"courses": [str(course["id"])]})}
    assert documents.layout(app_row, library.confirmed_entries())["courses"] == ["CS 1000 Example Systems"]


def test_entries_link_the_course_and_its_projects(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    library.confirm_doc(doc_id)
    entries = {e["type"]: e for e in library.list_entries(doc_id)}
    with TestClient(app) as client:
        project_page = client.get(f"/library/entries/{entries['project']['id']}").text
        course_page = client.get(f"/library/entries/{entries['course']['id']}").text
    assert "Part of the course" in project_page and f'/library/entries/{entries["course"]["id"]}' in project_page
    assert "Projects from this course" in course_page and "folder <code>proj-a/</code>" in project_page


def test_marker_notes_show_on_the_review_card(env):
    root = make_course(env["tmp"])
    (root / "proj-a" / "tailorbird.md").write_text("## My contribution\n- I wrote the load tests")
    old_id = blended_project(env, root)
    doc_id = library.get_entry(old_id)["source_doc_id"]
    fake_reads(env)
    courses.save_setup(doc_id, courses.parse_setup(root, ROOT_SETUP, ["proj-a"]))
    tasks.run_pending_sync()
    with TestClient(app) as client:
        page = client.get(f"/library/docs/{doc_id}").text
    assert "Notes from tailorbird.md · as written, not confirmed" in page and "I wrote the load tests" in page


# ------------------------------------------------------------------ the database


def test_old_database_gets_the_new_columns_and_loses_nothing(env):
    doc_id, _ = library.upsert_doc("manual", "old", "Old notes", "text")
    library.replace_entries(doc_id, [entry("Kept")])
    with db.tx() as conn:
        conn.execute("ALTER TABLE library_entries DROP COLUMN folder")
        conn.execute("ALTER TABLE source_docs DROP COLUMN setup")
    before = db.query("SELECT id, title, achievements FROM library_entries")
    db.init_db()
    with sqlite3.connect(db.config.db_path()) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(library_entries)")}
        assert "folder" in columns and "setup" in {row[1] for row in conn.execute("PRAGMA table_info(source_docs)")}
    assert db.query("SELECT id, title, achievements FROM library_entries") == before
    assert library.list_entries()[0]["folder"] == "" and library.setup_of(library.get_doc(doc_id)) == {}


# ------------------------------------------------------------------ choosing a folder (osascript is never really run)


class FakeChooser:
    """Stands in for the osascript chooser process."""

    made: list = []
    result = (0, "/Users/you/Documents/course/\n", "")

    def __init__(self, cmd, **kwargs):
        self.cmd, self.input, self.returncode = cmd, None, None
        self.stdin = self  # stop_chooser closes stdin
        FakeChooser.made.append(self)

    def poll(self):
        return self.returncode

    def close(self):
        self.returncode = 0

    def communicate(self, input=None, timeout=None):
        self.input = input
        self.returncode, out, err = FakeChooser.result
        return out, err


@pytest.fixture()
def chooser(monkeypatch):
    FakeChooser.made, FakeChooser.result = [], (0, "/Users/you/Documents/course/\n", "")
    monkeypatch.setattr(projects, "_ready", None)
    monkeypatch.setattr(projects.subprocess, "Popen", FakeChooser)
    return FakeChooser


def test_a_waiting_chooser_shows_at_once_and_a_new_one_waits(chooser):
    projects.warm_chooser()
    [waiting] = chooser.made
    assert waiting.cmd[:3] == ["osascript", "-l", "JavaScript"] and "NSOpenPanel" in waiting.cmd[-1]
    assert projects.choose_folder() == "/Users/you/Documents/course"
    assert waiting.input == "go\n" and len(chooser.made) == 2  # it used the waiting one, and made the next
    projects.stop_chooser()
    assert chooser.made[1].returncode == 0 and projects._ready is None


def test_the_chooser_never_shows_without_go():
    # When its input closes without "go" (the app stopped or crashed), the script ends before showing the panel.
    script = projects.CHOOSER
    guard = script.index("availableData.length == 0) return")
    assert guard < script.index("activateIgnoringOtherApps") < script.index("runModal")


def test_choose_folder_cancel_errors_and_no_macos(chooser, monkeypatch):
    chooser.result = (0, "\n", "")
    assert projects.choose_folder() == ""
    chooser.result = (1, "", "execution error: something broke")
    with pytest.raises(RuntimeError, match="Type the folder's path"):
        projects.choose_folder()

    def no_osascript(*args, **kwargs):
        raise FileNotFoundError("osascript")

    monkeypatch.setattr(projects.subprocess, "Popen", no_osascript)
    monkeypatch.setattr(projects, "_ready", None)
    projects.warm_chooser()  # quiet
    with pytest.raises(RuntimeError, match="needs macOS"):
        projects.choose_folder()


def test_choose_folder_route_fills_the_path_and_refuses_other_sites(env, monkeypatch):
    monkeypatch.setattr(projects, "choose_folder", lambda: "/Users/you/Documents/course")
    warmed = []
    monkeypatch.setattr(projects, "warm_chooser", lambda: warmed.append(1))
    with TestClient(app) as client:
        assert client.post("/library/choose-folder").json() == {"path": "/Users/you/Documents/course"}
        assert client.post("/library/choose-folder", headers={"origin": "https://evil.example"}).status_code == 403
        page = client.get("/library").text
        assert 'class="btn" data-choose-folder="folder-path"' in page and 'class="btn primary">Add folder' in page
        assert warmed  # opening the Library page gets a chooser ready

    def broken():
        raise RuntimeError("The folder chooser didn't open. Type the folder's path instead.")

    monkeypatch.setattr(projects, "choose_folder", broken)
    with TestClient(app) as client:
        assert "Type the folder's path" in client.post("/library/choose-folder").json()["error"]


# ------------------------------------------------------------------ fixes from test's review


def test_files_in_a_secret_folder_never_reach_the_course_read(env):
    root = make_course(env["tmp"])
    (root / "credentials").mkdir()
    (root / "credentials" / "aws.txt").write_text("AWS-KEY-NEVER-SENT")
    paths, left_out = courses.course_files(root, [])
    assert "credentials/ (secret folder)" in left_out and not any("credentials" in str(p) for p in paths)
    fake_reads(env)
    setup_course(root, [])
    tasks.run_pending_sync()
    assert "AWS-KEY-NEVER-SENT" not in calls(env, "read_course")[0][1]
    assert "credentials/ (secret folder)" in projects.scan(root)["skipped"]


def test_a_ticked_folder_that_became_a_link_is_refused(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, ["proj-a"])
    tasks.run_pending_sync()
    env["fake"].calls.clear()
    # proj-a is replaced by a link to a folder outside the course, then the course is read again
    (root / "proj-a" / "README.md").unlink()
    (root / "proj-a").rmdir()
    (root / "proj-a").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    (root / "syllabus.md").write_text("changed")
    projects.check_all()
    tasks.run_pending_sync()
    assert env["fake"].calls == [] and "proj-a/" in library.get_doc(doc_id)["error"]
    # A link anywhere in a ticked path is refused at save, too.
    (root / "real").mkdir()
    (root / "real" / "inner").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    (root / "alias").symlink_to(root / "proj-b", target_is_directory=True)  # a link that stays inside the course
    for bad in ["proj-a", "real/inner", "alias"]:
        with pytest.raises(ValueError):
            courses.parse_setup(root, ROOT_SETUP, [bad])


def test_broken_characters_in_a_pdf_are_cleaned(env, monkeypatch):
    root = make_course(env["tmp"])
    (root / "notes.pdf").write_bytes(b"%PDF-1.4 made up")

    class Page:
        def extract_text(self):
            return "Raft lab \udcff done"

    monkeypatch.setattr(courses, "PdfReader", lambda path: type("R", (), {"pages": [Page()]})())
    paths, _ = courses.course_files(root, [])
    docs = courses.course_text(root, paths)
    assert "notes.pdf" in docs["included"] and "\udcff" not in docs["text"]
    docs["text"].encode("utf-8")  # sendable
    fake_reads(env)
    doc_id = setup_course(root, [])
    tasks.run_pending_sync()
    assert library.get_doc(doc_id)["status"] == "ready"


def test_a_file_changed_during_the_read_is_noticed_by_sync(env):
    root = make_course(env["tmp"])
    fake_reads(env)
    good = env["fake"].responses["read_course"]

    def change_during_read(prompt):
        (root / "hw1" / "README.md").write_text("Homework 1, changed while the AI was reading.")
        return good

    env["fake"].responses["read_course"] = change_during_read
    setup_course(root, [])
    tasks.run_pending_sync()
    env["fake"].responses["read_course"] = good
    assert projects.check_all() == 1


def test_one_long_document_is_cut_to_fit_and_listed_as_partly_read(env):
    root = env["tmp"] / "long-course"
    root.mkdir()
    (root / "notes.md").write_text("x" * 100_000)
    fake_reads(env)
    doc_id = setup_course(root, [])
    tasks.run_pending_sync()
    [(_, prompt, _)] = calls(env, "read_course")
    assert "x" * 50_000 in prompt and "x" * 70_000 not in prompt
    skipped = db.loads(library.get_doc(doc_id)["files_skipped"], [])
    assert any(f.startswith("notes.md (partly read") for f in skipped)


def test_a_skill_only_a_course_backs_is_flagged(env):
    from jobdesk.services import documents
    root = make_course(env["tmp"])
    fake_reads(env)
    doc_id = setup_course(root, [])
    tasks.run_pending_sync()
    library.confirm_doc(doc_id)
    work_id, _ = library.upsert_doc("manual", "work", "Work", "made up")
    library.replace_entries(work_id, [entry("Backend Developer", type="work", skills=["Python"])])
    library.confirm_doc(work_id)
    content = {"skills": [{"category": "Tools", "items": "Python, Kubernetes"}]}
    warnings = documents.fact_warnings(content, library.confirmed_entries())
    assert any('"Kubernetes" comes only from a course' in w for w in warnings)
    assert not any('"Python"' in w for w in warnings)
    # A confirmed achievement of the course that shows hands-on use is enough.
    course = next(e for e in library.confirmed_entries() if e["type"] == "course")
    library.save_evidence(course["id"], {"action": "Deployed the lab app on Kubernetes", "source": "hw1/README.md",
                                         "confirmed": "on"})
    assert not documents.fact_warnings(content, library.confirmed_entries())
    for key in ("verify_resume", "review_letter"):
        assert "course entry shows only" in prompts.default(key)
