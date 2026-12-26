"""What a read of a course folder may see, its setup, and the folder chooser. Made-up folders only."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jobdesk.main import app
from jobdesk.services import courses, projects

ROOT_SETUP = {"name": "CS 1000 Example Systems", "school": "Example University", "dates": "Fall 2026"}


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


def course_read(root: Path, ticked: list[str]) -> str:
    """The text a course read gets."""
    return courses.course_text(root, courses.course_files(root, ticked)[0])["text"]


# ------------------------------------------------------------------ what a course read sees


def test_course_read_sees_only_course_documents(env):
    root = make_course(env["tmp"])
    (root / "credentials").mkdir()
    (root / "credentials" / "aws.txt").write_text("AWS-KEY-NEVER-SENT")
    text = course_read(root, ["proj-a"])
    assert "Syllabus" in text and "Homework 1" in text and "The proj-b project" in text
    for never in ("OUTSIDE-TEXT", "PASSWORD", "code is never sent", "The proj-a project", "AWS-KEY"):
        assert never not in text
    left_out = courses.course_files(root, [])[1]
    assert "secret-plan.md (secret)" in left_out and "credentials/ (secret folder)" in left_out
    assert "credentials/ (secret folder)" in projects.scan(root)["skipped"]
    # A project read runs inside its own folder, with every link blocked.
    (root / "proj-a" / "docs-link").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    info = projects.scan(root / "proj-a")
    assert "docs-link" in info["blocked"] and "Read(./docs-link/**)" in projects.deny_rules(info["blocked"])
    assert "Read(./linked.md)" in projects.deny_rules(projects.scan(root)["blocked"])


def test_course_text_has_a_limit_and_lists_what_it_left_out(env, monkeypatch):
    root = make_course(env["tmp"])
    monkeypatch.setattr(courses, "MAX_COURSE_CHARS", 80)
    paths, left_out = courses.course_files(root, [])
    docs = courses.course_text(root, paths)
    assert docs["included"][0] == "syllabus.md" and len(docs["text"]) <= 80
    assert any("over the 80 character limit" in x for x in docs["left_out"])
    assert "secret-plan.md (secret)" in left_out
    assert not any("linked" in str(p) for p in paths)


def test_one_long_document_is_cut_to_fit_and_listed_as_partly_read(env):
    root = env["tmp"] / "long-course"
    root.mkdir()
    (root / "notes.md").write_text("x" * 100_000)
    docs = courses.course_text(root, courses.course_files(root, [])[0])
    assert "x" * 50_000 in docs["text"] and "x" * 70_000 not in docs["text"]
    assert any(f.startswith("notes.md (partly read") for f in docs["left_out"])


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


# ------------------------------------------------------------------ the setup


def test_setup_refuses_a_folder_inside_another_ticked_folder(env):
    root = make_course(env["tmp"])
    (root / "proj-a" / "part").mkdir()
    assert courses.parse_setup(root, ROOT_SETUP, ["proj-b", "proj-a"])["projects"] == ["proj-a", "proj-b"]
    with pytest.raises(ValueError, match="inside proj-a/"):
        courses.parse_setup(root, ROOT_SETUP, ["proj-a", "proj-a/part"])
    for bad in ["../outside", "linked-dir", ".git", "proj-a/part/deeper"]:
        with pytest.raises(ValueError):
            courses.parse_setup(root, ROOT_SETUP, [bad])
    with pytest.raises(ValueError, match="course name"):
        courses.parse_setup(root, {"name": " "}, [])


def test_a_ticked_folder_that_became_a_link_is_refused(env):
    root = make_course(env["tmp"])
    (root / "proj-a" / "README.md").unlink()
    (root / "proj-a").rmdir()
    (root / "proj-a").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    (root / "real").mkdir()
    (root / "real" / "inner").symlink_to(env["tmp"] / "outside", target_is_directory=True)
    (root / "alias").symlink_to(root / "proj-b", target_is_directory=True)  # a link that stays inside the course
    for bad in ["proj-a", "real/inner", "alias"]:
        with pytest.raises(ValueError):
            courses.parse_setup(root, ROOT_SETUP, [bad])


def test_the_setup_offers_two_levels_of_folders_and_knows_the_marker(env):
    root = make_course(env["tmp"])
    (root / "hw1" / "part").mkdir()
    (root / "proj-a" / courses.MARKER).write_text("made up")
    (root / "credentials").mkdir()
    tree = {row["name"]: row for row in courses.subfolders(root)}
    assert list(tree) == ["hw1", "proj-a", "proj-b"]  # no hidden, dependency, linked or secret folder
    assert [c["path"] for c in tree["hw1"]["children"]] == ["hw1/part"] and tree["hw1"]["files"] == 2
    assert tree["proj-a"]["marker"] and not tree["proj-b"]["marker"]


# ------------------------------------------------------------------ the folder chooser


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
    guard = script.index("asked.length == 0) return")
    assert script.index("var asked = $.NSFileHandle.fileHandleWithStandardInput.availableData") < guard
    assert guard < script.index("activateIgnoringOtherApps") < script.index("runModal")


def test_choose_file_asks_for_the_kinds_the_app_reads(env, chooser):
    chooser.result = (0, "/Users/you/Documents/resume.docx\n", "")
    with TestClient(app) as client:
        assert client.post("/library/choose-file").json() == {"path": "/Users/you/Documents/resume.docx"}
        assert [c.input for c in chooser.made if c.input] == ["file docx md pdf txt\n"]
        assert client.post("/library/choose-file", headers={"origin": "https://evil.example"}).status_code == 403
        chooser.result = (1, "", "something broke")
        assert "The file chooser didn't open" in client.post("/library/choose-file").json()["error"]
        page = client.get("/library/import").text
    assert 'data-choose-file="lines"' in page and 'id="lines"' in page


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
        page = client.post("/library/entries", data={"type": "work", "redraw": "1"}).text
        assert 'data-choose-folder="sources"' in page and 'id="sources"' in page
        assert warmed  # opening the form gets a chooser ready

    def broken():
        raise RuntimeError("The folder chooser didn't open. Type the folder's path instead.")

    monkeypatch.setattr(projects, "choose_folder", broken)
    with TestClient(app) as client:
        assert "Type the folder's path" in client.post("/library/choose-folder").json()["error"]
