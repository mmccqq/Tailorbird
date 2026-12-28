"""Read on an entry: what the AI gets, what Python checks, and that nothing changes until the user chooses. Fake AI,
made-up data."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from jobdesk import db, tasks
from jobdesk.ai import prompts
from jobdesk.main import app
from jobdesk.services import entry_types, lark, library, sources, suggestions
from conftest import add_entry, save_part
from test_courses import make_course

LINK = "https://example.larksuite.com/wiki/notes"


@pytest.fixture
def client(env):
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


@pytest.fixture
def folder(env):
    root = env["tmp"] / "notes-app"
    root.mkdir()
    (root / "README.md").write_text("# Notes App\nRun `docker compose up` to\nstart the sync server.\nConflicts went from 40 to 2 a week.")
    return root


def notes_app(folder, **more) -> int:
    return add_entry(**{"type": "project", "title": "Example Notes App", "organization": "Example Lab", "sources": str(folder),
                        "summary": "I built the offline sync.", "results": "Conflicts fell from 40 to 3 per week", "skills": "Python, JavaScript",
                        "achievements": ["I ran the weekly demo."], **more})


def suggestion(field: str, text: str, action: str = "add", old: str = "", title: str = "", quote: str = "docker compose up",
               file: str = "README.md") -> dict:
    return {"action": action, "field": field, "old": old, "title": title, "text": text, "quote": quote, "file": file}


CHANGE = suggestion("results", "40 to 2", "change", "40 to 3", quote="Conflicts went from 40 to 2 a week.")
DOCKER = suggestion("skills", "Docker")
SETUP = suggestion("achievements", "I wrote the setup guide.", quote="not in there")


def read(client, env, ident: int, *found: dict, unclear: str = "", kind: str = "suggest_from_folder"):
    """Click Read, run the task, and return the entry's page as it opens afterwards."""
    env["fake"].responses[kind] = {"unclear": unclear, "suggestions": list(found), "files_consulted": ["README.md"]}
    client.post(f"/library/entries/{ident}/read")
    tasks.run_pending_sync()
    return client.get(f"/library/entries/{ident}?read=1").text


def change_file(folder, text: str = "More.") -> None:
    (folder / "README.md").write_text((folder / "README.md").read_text() + "\n" + text)


def value(ident: int, field: str):
    found = next((f["value"] for f in library.get_entry(ident)["fields_list"] if f["id"] == field), "")
    return [a["text"] for a in found] if field in ("achievements", "lessons") else found


def ids(where: str = "") -> list[int]:
    return [r["id"] for r in db.query(f"SELECT id FROM suggestions {where} ORDER BY id")]


# ------------------------------------------------------------------ what can be read


def test_only_places_the_app_can_open_can_be_read(client, folder):
    add_entry(sources="https://example.com/blog\nMy notebook")
    page = client.get("/library/entries/1").text
    assert "The app can’t read this link. It is only saved here." in page and "The app can’t read this. It is only saved here." in page
    assert "/library/entries/1/read" not in page
    page = client.get(f"/library/entries/{notes_app(folder)}").text
    assert "/library/entries/2/read" in page and "Not read yet." in page and "It only suggests" in page
    assert "/read" not in client.get(f"/library/entries/{add_entry()}").text


def test_an_unchanged_place_needs_no_ai(client, env, folder):
    ident = notes_app(folder)
    page = read(client, env, ident)
    assert "Nothing new. Your entry already has what the AI found, or you skipped it before." in page and "1 file read" not in page
    assert "Last read" in page and len(env["fake"].calls) == 1
    page = read(client, env, ident, DOCKER)
    assert "Nothing changed there since" in page and "so no AI step ran" in page and len(env["fake"].calls) == 1
    # Editing the entry keeps when a line was read. A new line has not been read.
    save_part(client, ident, "source", sources=f"{folder}\n{folder}\n/Users/you/other.md")
    one, two = library.get_entry(ident)["sources_list"]
    assert one["read_at"] and one["files"] == ["README.md"] and two == {"ref": "/Users/you/other.md"}
    change_file(folder)
    assert "1 suggestion for this entry." in read(client, env, ident, DOCKER)


def test_a_place_that_is_gone_changes_nothing_and_the_others_go_on(client, env, folder):
    ident = notes_app(folder, sources=f"/Users/you/gone\n{folder}\nhttps://example.com/blog")
    before = library.get_entry(ident)["fields_list"]
    page = read(client, env, ident, DOCKER)
    assert "This folder isn’t there: /Users/you/gone. Check the path. Your entry hasn’t changed." in page and "Try again" in page
    assert "1 suggestion for this entry." in page and library.get_entry(ident)["fields_list"] == before
    assert [bool(s.get("read_at")) for s in library.get_entry(ident)["sources_list"]] == [False, True, False]
    # Fixing the Source in Edit takes the old error away.
    db.execute("UPDATE tasks SET updated_at = '2026-01-01T00:00:00'")
    save_part(client, ident, "source", sources=str(folder))
    assert "isn’t there" not in client.get(f"/library/entries/{ident}").text


def test_two_places_are_two_reads_and_a_pause_doesnt_repeat_the_first(client, env, folder, monkeypatch):
    from jobdesk.ai.engine import UsageLimitError

    monkeypatch.setattr(lark, "client_from_settings", lambda: type("L", (), {"page": lambda self, url: ("Notes App", "The guide helped two people.")})())
    db.set_setting("lark_app_id", "x"), db.set_setting("lark_app_secret", "y")
    ident = notes_app(folder, sources=f"{folder}\n{LINK}")
    env["fake"].responses["suggest_from_text"] = UsageLimitError("Claude plan usage limit reached.")
    page = read(client, env, ident, DOCKER)
    assert "paused" in page and len(env["fake"].calls) == 2
    env["fake"].responses["suggest_from_text"] = {"unclear": "", "files_consulted": [], "suggestions": [
        suggestion("achievements", "I wrote the guide. It helped two people.", quote="The guide helped two people.", file="")]}
    tasks.retry_now(1)
    tasks.run_pending_sync()
    assert [kind for kind, _, _ in env["fake"].calls] == ["suggest_from_folder", "suggest_from_text", "suggest_from_text"]
    assert "2 suggestions for this entry." in client.get(f"/library/entries/{ident}?read=1").text
    assert "Lark page “Notes App”" in client.get(f"/library/entries/{ident}/suggestions").text


# ------------------------------------------------------------------ what the AI gets


def test_the_ai_gets_the_entry_without_private_fields(client, env, folder):
    db.set_setting("profile_summary", "PROFILE")
    ident = notes_app(folder, title="My own title", lessons="LETTER-ONLY", link="https://example.org/LINK", gaps="How many users?",
                      own=[("Team size", "5", "all"), ("Pay", "ONLY-ME", "me"), ("Mood", "OWN-LETTER", "letter")], drafts=["I drafted it."])
    library.save_story("The outage", "It broke, and I fixed it.", ident)
    own = {f["name"]: f["id"] for f in library.get_entry(ident)["own_list"]}
    page = read(client, env, ident, *(suggestion(own[n], "a made-up value") for n in ("Pay", "Mood")), suggestion("lessons", "x y"),
                suggestion("link", "https://a.b"), suggestion("title", "Better"), suggestion("organization", "Other"), suggestion("nope", "x"))
    prompt = env["fake"].calls[-1][1]
    for given in ("My own title", "Example Lab", "Team size", "I drafted it.", "It broke, and I fixed it.", "How many users?", "notes-app"):
        assert given in prompt
    for never in ("LETTER-ONLY", "ONLY-ME", "OWN-LETTER", "example.org", "PROFILE", "Pay", "Mood", str(folder.parent)):
        assert never not in prompt
    # So it can't suggest anything for them either, nor for the title, the organization or a field that doesn't exist.
    left_out = "7 suggestions were left out: 7 for a field that your entry doesn’t have or that is filled in."
    assert f"Nothing you can use. {left_out}" in page and left_out in client.get(f"/library/entries/{ident}/suggestions").text and ids() == []


def test_lessons_that_all_ai_steps_may_see_get_suggestions(client, env, folder):
    fields = [{**f, "seen_by": "all"} if f["id"] == "lessons" else f for f in entry_types.get("project")["fields"]]
    db.execute("UPDATE entry_types SET fields = ? WHERE key = 'project'", (db.dumps(fields),))
    ident = notes_app(folder, lessons=["Conflicts went from 40 to 3", "Ask first"])
    read(client, env, ident, suggestion("lessons", "Write the guide early"), suggestion("lessons", "40 to 2", "change", "40 to 3"),
         suggestion("lessons", "ask  first"))
    assert '"value": ["Conflicts went from 40 to 3", "Ask first"]' in env["fake"].calls[-1][1] and len(ids()) == 2
    client.post(f"/library/entries/{ident}/suggestions", data={"seen": ids(), "tick": ids()})
    assert value(ident, "lessons") == ["Conflicts went from 40 to 2", "Ask first", "Write the guide early"]
    assert all(set(x) == {"id", "text"} for x in library.get_entry(ident)["lessons_list"])


def test_an_entry_of_your_own_type_with_another_title_is_read(client, env, folder):
    values = {**entry_types.blank(), "name": "Volunteer work", "section": "experience"}
    values["fields"] += [{"id": "", "field_type": "achievements", "name": "What I did", "seen_by": "all"},
                         {"id": "", "field_type": "text", "name": "Place", "seen_by": "all"}]
    key, _ = entry_types.save(values)
    ident = add_entry(key, "Helping at the lab", sources=str(folder))
    place = next(f["id"] for f in entry_types.get(key)["fields"] if f["name"] == "Place")
    read(client, env, ident, suggestion(place, "Example Lab"), suggestion("achievements", "I ran the server."), DOCKER)
    prompt = env["fake"].calls[-1][1]
    assert "Volunteer work" in prompt and "Helping at the lab" in prompt and f'"field": "{place}", "name": "Place", "value": ""' in prompt
    client.post(f"/library/entries/{ident}/suggestions", data={"seen": ids(), "tick": ids()})
    assert value(ident, place) == "Example Lab" and value(ident, "achievements") == ["I ran the server."]
    assert "Docker" not in str(library.get_entry(ident)["fields_list"])  # this type has no skills


def test_a_course_doesnt_repeat_its_projects(client, env):
    root = make_course(env["tmp"])
    course = add_entry("course", "Example Systems", sources=str(root))
    add_entry("project", "Proj A", sources=str(root / "proj-a"))
    read(client, env, course, suggestion("topics", "Raft", quote="Topics: Kubernetes, Raft", file="syllabus.md"), kind="suggest_from_text")
    prompt = env["fake"].calls[-1][1]
    assert "Homework 1" in prompt and "The proj-b project" in prompt and "The proj-a project" not in prompt and "PASSWORD" not in prompt
    assert "course/syllabus.md" in client.get(f"/library/entries/{course}/suggestions").text and ids("WHERE found = 1")
    # A project's own folder leaves out a folder inside it that is another entry's Source.
    (root / "proj-b" / "tool").mkdir()
    (root / "proj-b" / "tool" / "README.md").write_text("A tool of its own.")
    outer = add_entry("project", "Proj B", sources=str(root / "proj-b"))
    add_entry("project", "Tool", sources=str(root / "proj-b" / "tool") + "/")
    read(client, env, outer)
    assert "Read(./tool/**)" in env["fake"].calls[-1][2]["deny"]
    assert library.get_entry(outer)["sources_list"][0]["skipped"] == ["tool/ (another entry)"]


# ------------------------------------------------------------------ what Python checks


def test_only_a_quote_from_the_place_is_proof(client, env, folder):
    (env["tmp"] / "outside.md").write_text("Alex wrote the setup guide.")
    ident = notes_app(folder)
    read(client, env, ident, DOCKER, CHANGE,
         suggestion("skills", "Kubernetes", quote="I built the offline sync."),  # the user's own text
         suggestion("skills", "Bash", quote="Alex wrote the setup guide.", file="../outside.md"),
         suggestion("skills", "Git", quote=""),
         suggestion("skills", "SQL", quote="Run docker compose up to start the sync server."))  # over a line break, without the marks
    assert [(r["text"], r["found"]) for r in db.query("SELECT * FROM suggestions ORDER BY id")] == [
        ("Docker", 1), ("40 to 2", 1), ("Kubernetes", 0), ("Bash", 0), ("Git", 0), ("SQL", 1)]
    page = client.get(f"/library/entries/{ident}/suggestions").text
    assert page.count("Quote not found") == 3 and "notes-app/README.md" in page and "I built the offline sync.”" not in page
    assert 'fell from 40 to <mark class="old">3</mark> per week' in page and 'fell from 40 to <mark class="new">2</mark> per week' in page
    assert "checked>" not in page.split("data-form")[1] and "Skip all 6" in page  # nothing is ticked at first


def test_suggestions_that_dont_fit_are_left_out_with_the_reason(client, env, folder):
    ident = notes_app(folder, dates="2024", gaps="How many users?")
    library.save_story("The outage", "It broke.", ident)
    read(client, env, ident, DOCKER, DOCKER,
         suggestion("skills", "python"), suggestion("achievements", "I ran the  weekly demo."), suggestion("gap", "How many users?"),
         suggestion("story", "It broke.", title="Again"),  # the entry has these
         suggestion("results", "5", "change", "never written"), suggestion("skills", "Rust", "change", "Java"),  # not the whole skill
         suggestion("results", "4", "change", ""),
         suggestion("dates", "2025"), suggestion("story", "x", "change", "It broke.", title="The outage"), suggestion("summary", " "), suggestion("story", "No title"))
    assert [r["text"] for r in db.query("SELECT * FROM suggestions")] == ["Docker"]
    page = client.get(f"/library/entries/{ident}/suggestions").text
    assert ("11 suggestions were left out: 4 your entry already has, 3 for words that aren’t in your entry, "
            "2 for a field that your entry doesn’t have or that is filled in, 2 without text.") in page


def test_unclear_suggests_nothing_and_can_be_read_again(client, env, folder):
    ident = notes_app(folder)
    page = read(client, env, ident, DOCKER, unclear="It describes three apps.")
    assert "It isn’t clear which part of notes-app is about this entry, so nothing is suggested." in page and ids() == []
    assert "1 suggestion for this entry." in read(client, env, ident, DOCKER)  # the folder is the same, but it is read again


# ------------------------------------------------------------------ choosing


def test_only_ticked_ones_change_the_entry(client, env, folder):
    ident = notes_app(folder)
    story = suggestion("story", "The network was down. I added a queue.", title="The bad network", quote="start the sync server")
    page = read(client, env, ident, CHANGE, DOCKER, SETUP, suggestion("summary", "It works offline."), story, suggestion("gap", "Who used it?", quote=""),
                suggestion("background", "The lab network failed."), suggestion("skills", "Kubernetes"), suggestion("results", "Two sites use it"))
    assert "9 suggestions for this entry." in page and "Nothing changes until you choose" in page and value(ident, "skills") == ["Python", "JavaScript"]
    waiting = ids()
    r = client.post(f"/library/entries/{ident}/suggestions", data={"seen": waiting, "tick": [i for i in waiting if i != waiting[7]]})
    assert "Added 7, changed 1, skipped 1." in r.text and r.url.path == f"/library/entries/{ident}"
    assert value(ident, "results") == "Conflicts fell from 40 to 2 per week\nTwo sites use it" and value(ident, "skills") == ["Python", "JavaScript", "Docker"]
    assert value(ident, "achievements") == ["I ran the weekly demo.", "I wrote the setup guide."]
    assert value(ident, "summary") == "I built the offline sync. It works offline."
    entry = library.get_entry(ident)
    assert entry["gaps_list"] == ["Who used it?"] and entry["stories_list"][0]["title"] == "The bad network" and entry["confirmed"] == 1
    assert [f["id"] for f in entry["fields_list"]] == ["organization", "summary", "background", "results", "skills", "achievements"]
    text = prompts.format_entries(library.confirmed_entries())  # a tick means that it is true, so nothing is a draft
    assert "I wrote the setup guide." in text and "The network was down. I added a queue." in text


def test_an_entry_that_isnt_confirmed_stays_so(client, env, folder):
    ident = notes_app(folder, confirmed=False)
    read(client, env, ident, DOCKER)
    client.post(f"/library/entries/{ident}/suggestions", data={"seen": ids(), "tick": ids()})
    assert value(ident, "skills")[-1] == "Docker" and library.get_entry(ident)["confirmed"] == 0


def test_skipped_ones_stay_away_and_can_still_be_used(client, env, folder):
    ident = notes_app(folder)
    read(client, env, ident, CHANGE, DOCKER)
    assert "Skipped 2." in client.post(f"/library/entries/{ident}/suggestions", data={"seen": ids()}).text
    assert value(ident, "skills") == ["Python", "JavaScript"]
    change_file(folder)
    page = read(client, env, ident, {**DOCKER, "text": "docker"}, CHANGE)
    assert "Nothing new." in page and "2 skipped suggestions" in page and '"text": "Docker"' in env["fake"].calls[-1][1]
    page = client.get(f"/library/entries/{ident}/suggestions").text
    assert "Skipped · 2" in page and "No suggestions now." in page and "2 suggestions were left out: 2 you skipped before." in page
    change, docker = ids()
    assert "Added 1." in client.post(f"/library/entries/{ident}/suggestions/{docker}/use").text and value(ident, "skills")[-1] == "Docker"
    # A skipped change whose words are gone can't be used any more.
    save_part(client, ident, "results", field__results="All new")
    page = client.get(f"/library/entries/{ident}/suggestions").text
    assert "doesn’t fit your entry any more" in page and "/use" not in page
    assert "1 no longer fits your entry" in client.post(f"/library/entries/{ident}/suggestions/{change}/use").text
    assert value(ident, "results") == "All new"


def test_waiting_ones_follow_the_entry_and_the_place(client, env, folder):
    ident = notes_app(folder)
    read(client, env, ident, CHANGE, DOCKER, suggestion("skills", "SQLite", quote="start the sync server"))
    # An edit of the entry: a suggestion that doesn't fit any more isn't shown.
    save_part(client, ident, "results", field__results="Conflicts fell from 40 to 2")
    assert "2 suggestions for this entry." in client.get(f"/library/entries/{ident}").text
    # A new read keeps the ones that the place still says, and tells the AI about them.
    (folder / "README.md").write_text("Run docker compose up. Uses Redis.")
    page = read(client, env, ident, DOCKER, suggestion("skills", "Redis", quote="Uses Redis."))
    assert "2 suggestions for this entry." in page and '"text": "SQLite"' in env["fake"].calls[-1][1]
    assert [r["text"] for r in db.query("SELECT * FROM suggestions ORDER BY id")] == ["Docker", "Redis"]


def test_a_page_that_is_out_of_date_decides_only_what_it_showed(client, env, folder):
    ident = notes_app(folder)
    read(client, env, ident, DOCKER, CHANGE)
    seen = ids()
    change_file(folder, "Uses Redis.")
    read(client, env, ident, suggestion("skills", "Redis", quote="Uses Redis."))
    save_part(client, ident, "results", field__results="All new")
    r = client.post(f"/library/entries/{ident}/suggestions", data={"seen": seen, "tick": [seen[1], 99]})
    assert "Skipped 1. 1 no longer fits your entry, so nothing was changed there." in r.text
    assert value(ident, "results") == "All new" and "1 suggestion for this entry." in r.text  # the new one still waits


def test_text_you_wrote_during_the_read_wins(client, env, folder):
    ident = notes_app(folder)

    def answer(prompt: str) -> dict:
        save_part(client, ident, "skills", field__skills="Docker")
        save_part(client, ident, "results", field__results="Mine")
        return {"unclear": "", "suggestions": [DOCKER, CHANGE], "files_consulted": []}

    env["fake"].responses["suggest_from_folder"] = answer
    client.post(f"/library/entries/{ident}/read")
    tasks.run_pending_sync()
    assert ids() == [] and value(ident, "results") == "Mine" and value(ident, "skills") == ["Docker"]


def test_removing_an_entry_removes_its_suggestions(client, env, folder):
    ident = notes_app(folder)
    read(client, env, ident, DOCKER)
    client.post(f"/library/entries/{ident}/delete")
    assert ids() == [] and "is not in your library any more" in client.get(f"/library/entries/{ident}/suggestions").text
    assert client.post(f"/library/entries/{ident}/read").status_code == 404
    assert client.post(f"/library/entries/{ident}/suggestions", data={"seen": "1"}).status_code == 404


def test_nothing_is_read_by_itself(client, env, folder):
    notes_app(folder)
    for url in ("/", "/library", "/library/entries/1", "/library/import", "/settings"):
        client.get(url)
    assert not db.query("SELECT * FROM tasks") and not env["fake"].calls
    assert sources.can_read(str(folder)) and suggestions.left_out(1) == ""


def test_a_running_read_shows_on_the_page(client, folder):
    ident = notes_app(folder)
    client.post(f"/library/entries/{ident}/read")
    client.post(f"/library/entries/{ident}/read")  # a second click is the same read
    page = client.get(f"/library/entries/{ident}").text
    assert len(db.query("SELECT * FROM tasks")) == 1 and "Reading now." in page
    assert re.search(r"<button[^>]*disabled[^>]*>Read</button>", page) and f'data-next="/library/entries/{ident}?read=1"' in page


def test_a_paused_read_says_paused(client, folder):
    ident = notes_app(folder)
    client.post(f"/library/entries/{ident}/read")
    db.execute("UPDATE tasks SET status = 'waiting', error = 'Usage limit reached.'")
    page = client.get(f"/library/entries/{ident}").text
    assert "Paused." in page and "Reading now." not in page and "Usage limit reached." in page
