"""Entries made and edited by hand, the fields each type asks for, and what the AI gets. Fake AI, made-up data."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from jobdesk import config, db
from jobdesk.ai import prompts
from jobdesk.main import app
from jobdesk.services import applications, basics, documents, entry_types, interview, jobs, library, reviews, versions
from conftest import add_entry, entry_form_data, save_part
from test_review import finish, scenario  # noqa: F401  (a fixture)

FIELDS = {"type": "project", "title": "Tide Clock", "field-organization": "Personal Project", "field-summary": "I built a clock.",
          "field-results": "Runs for a year\n- Used by 3 friends", "field-skills": "Rust, E-ink, rust", "confirmed": "on"}


@pytest.fixture
def client(env):
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


def own(*fields) -> dict[str, list[str]]:
    """Own fields as the form sends them: (id, name, value, seen_by)."""
    return {f"own_{key}": [f[i] for f in fields] for i, key in enumerate(("id", "name", "value", "seen_by"))}


def value(entry_id: int, field: str):
    return next((f["value"] for f in library.get_entry(entry_id)["fields_list"] if f["id"] == field), None)


def asked(page: str) -> list[str]:
    """The fields a form asks for, by name, in order. "More fields" are not part of it."""
    card = re.sub(r"<template.*?</template>", "", page.split("<h2>Details</h2>")[1].split("</section>")[0], flags=re.S)
    return [m[1] or m[2] for m in re.finditer(r'name="(?:field-)?([a-z]+)"|name="((?:achievement|lesson)_text)"', card)]


# ------------------------------------------------------------------ making and editing an entry


def test_new_entry_by_hand(client):
    page = client.get("/library/entries/new").text
    assert entry_form_data(page)["type"] == [""] and "The fields appear when you choose a type." in page  # no type is chosen for you
    page = client.post("/library/entries", data={**entry_form_data(page), "type": "project", "redraw": "1"}).text
    data = entry_form_data(page)
    assert data["type"] == ["project"] and data["confirmed"] == ["on"] and "marked in red" not in page
    r = client.post("/library/entries", data={**data, **FIELDS, "achievement_text": ["I soldered it.\nMy team drew the case."],
                                              "sources": "/Users/you/clock\n\nhttps://example.org/clock",
                                              **own(("", "Team  size", "2", "all"), ("", "", "", "all"))})
    assert "Entry saved." in r.text and "/library/entries/1" in str(r.url)
    saved = library.get_entry(1)
    assert saved["confirmed"] == 1 and saved["organization"] == "Personal Project" and saved["skills_list"] == ["Rust", "E-ink"]
    assert [s["ref"] for s in saved["sources_list"]] == ["/Users/you/clock", "https://example.org/clock"]
    [a] = saved["achievements_list"]
    assert a == {"id": a["id"], "confirmed": True, "text": "I soldered it.\nMy team drew the case."}
    [p] = saved["own_list"]  # an empty new row is dropped
    assert (p["name"], p["value"], p["seen_by"]) == ("Team size", "2", "all") and p["id"].startswith("own-")
    # The entry page: the fields in the type's order, then the source. An empty field isn't shown.
    heads = re.findall(r"<h3>(.*?)</h3>", r.text)
    assert heads == ["Summary", "Results", "Skills", "Achievements"] and "Team size" in r.text
    assert re.findall(r">＋ (.*?)</a>", r.text.split("Not filled in yet:")[1].split("</section>")[0]) == ["Project background", "Lessons learned", "Link"]
    assert r.text.index("Team size") < r.text.index("<h2>Source</h2>") < r.text.index("/Users/you/clock")
    assert "<li>Runs for a year</li>" in r.text and "/Users/you/clock" in r.text
    text = prompts.format_entries(library.confirmed_entries())
    assert text.startswith("[Entry 1] project: Tide Clock — Personal Project\nSummary: I built a clock.\nResults:\n- Runs for a year\n")
    assert "Skills and tools: Rust, E-ink\n" in text and "I soldered it. My team drew the case." in text
    assert "/Users/you" not in text and "example.org" not in text


@pytest.mark.parametrize("key,fields", [
    ("work", "type title organization location dates summary skills achievement_text sources"),
    ("project", "type title organization summary background results skills achievement_text lesson_text link public sources"),
    ("course", "type title organization dates topics skills achievement_text gpa sources"),
    ("education", "type title organization dates gpa courses sources"),
])
def test_each_type_asks_for_its_own_fields(client, key, fields):
    page = client.post("/library/entries", data={"type": key, "redraw": "1"}).text
    assert asked(page.replace('name="achievement_id"', "")) == fields.split()
    assert "More fields" not in page and "Missing information" not in page
    options = re.findall(r'<option value="(\w*)"[^>]*>[^<]*</option>', page.split('name="type"')[1].split("</select>")[0])
    assert options == ["", "work", "project", "course", "education"]  # Other is hidden


def test_errors_keep_everything_typed_and_save_nothing(client):
    typed = {**FIELDS, "title": " ", "field-link": "example.org/code", "achievement_id": ["", ""], "sources": "/Users/you/x",
             "achievement_text": ["Typed one", "Typed two"],
             **own(("", "", "No name yet", "letter"), ("", "GPA", "", "me"), ("", "x" * 61, "y" * 2001, "everyone"))}
    r = client.post("/library/entries", data=typed)
    for message in ("Write the name", "starting with https://", "Give this field a name.",
                    "Write the text, or remove this field.", "Use at most 60 characters.",
                    "Use at most 2,000 characters. This has 2,001.", "Choose who may see it."):
        assert message in r.text, message
    assert "Nothing is saved yet." in r.text and r.text.count('aria-invalid="true"') == 7
    back = entry_form_data(r.text)
    for key in ("field-summary", "field-skills", "field-link", "achievement_text", "own_name", "own_value", "sources"):
        typed_value = typed[key]
        assert back[key] == (typed_value if isinstance(typed_value, list) else [typed_value]), key
    assert back["own_seen_by"][:2] == ["letter", "me"] and library.list_entries() == []
    # Every message names its box, so a screen reader reads them together.
    for key in re.findall(r'aria-describedby="([^"]+)"', r.text):
        assert f'id="{key}"' in r.text
    assert "Choose a type." in client.post("/library/entries", data={**FIELDS, "type": ""}).text


def test_every_text_box_grows_with_its_text(client):
    css = re.sub(r"/\*.*?\*/", "", client.get("/static/style.css").text, flags=re.S)
    rules = [(who.strip(), what) for who, what in re.findall(r"([^{}]+)\{([^{}]*)\}", css) if "textarea" in who]
    # One rule for all pages, and no other rule or page gives a text box its own height.
    [everywhere] = [what for who, what in rules if who == "textarea"]
    assert "field-sizing: content" in everywhere and "min-height" in everywhere
    assert not [who for who, what in rules if who != "textarea" and re.search(r"height\s*:", what.replace("line-height", ""))]
    boxes = [tag for page in (config.PACKAGE_DIR / "templates").glob("*.html") for tag in re.findall(r"<textarea[^>]*>", page.read_text())]
    assert len(boxes) > 15 and not [tag for tag in boxes if "style=" in tag]


def test_lines_between_the_parts_and_the_items_of_an_entry(client):
    entry_id = add_entry("project", "Tide Clock", achievements=["I built it.", "I tested it."])
    page = client.get(f"/library/entries/{entry_id}").text
    assert page.count('<div class="ach" data-part="achievement:') == 2
    css = client.get("/static/style.css").text
    for where in (".detail > :is(h3, [data-part]:not(.ach), .missing):not(:first-child)", ".ach + .ach, .ach + p + .ach"):
        assert f"{where} {{ border-top: 1px solid var(--line);" in css


@pytest.mark.parametrize("one,note", [
    ("achievement", "What challenge or problem you faced, what you did, and what the result was."),
    ("lesson", "What you learned, or what you would do better next time."),
])
def test_each_achievement_and_lesson_has_the_note_between_its_title_and_its_box(client, one, note):
    entry_id = add_entry("project", "Tide Clock", **{f"{one}s": ["I built it.", "I sold it."]})
    labels = [label for label in re.findall(r"<label><span><span data-number.*?</label>",
                                            client.post("/library/entries", data={"type": "project", "redraw": "1"}).text, re.S)
              if f'name="{one}_text"' in label]
    assert len(labels) == 2  # the empty one, and the one that Add an achievement copies
    assert all(label.index("data-number") < label.index(note) < label.index("<textarea") for label in labels)
    second = library.get_entry(entry_id)[f"{one}s_list"][1]["id"]
    for part, title in ((f"{one}:{second}", f"{one.capitalize()} 2"), (f"{one}:new", f"New {one}")):
        page = client.get(f"/library/entries/{entry_id}", params={"edit": part}).text
        assert page.index(f"<h4>{title}</h4>") < page.index(note) < page.index("<textarea") and page.count("<textarea") == 1


def test_an_entry_has_at_most_twenty_own_fields(client):
    many = own(*(("", f"Field {i}", "x", "all") for i in range(21)))
    assert "at most 20 fields of your own" in client.post("/library/entries", data={**FIELDS, **many}).text
    assert library.list_entries() == []


def test_each_part_shows_what_is_saved_and_changes_only_that_part(client):
    add_entry("project", "Clock", summary="Line one\n\nLine <two> & \"three\"", results="a\nb", link="https://example.org/code", public=True,
              achievements=["One"], drafts=["Maybe"], own=[("Team size", "4", "all")], gaps="Dates?", sources="/x", lessons="Ask")
    before = library.get_entry(1)
    text = prompts.format_entries([before])
    parts = re.findall(r'\?edit=([^"]+)"', client.get("/library/entries/1").text)
    a, p, n = before["achievements_list"][0]["id"], before["own_list"][0]["id"], before["lessons_list"][0]["id"]
    assert [part.replace("%3A", ":") for part in parts] == [
        "head", "summary", "results", f"achievement:{a}", f"achievement:{before['achievements_list'][1]['id']}", "achievement:new",
        f"lesson:{n}", "lesson:new", "link", "background", "skills", f"own:{p}", "own:new", "story:new", "gaps", "source"]
    for part in parts:
        if "new" in part:
            continue
        r = save_part(client, 1, part.replace("%3A", ":"))
        assert r.status_code == 200 and 'class="editor' not in r.text, part
        after = library.get_entry(1)
        assert {k for k in before if before[k] != after[k]} <= {"updated_at"}, part
        assert prompts.format_entries([after]) == text  # opening and saving never makes a match look out of date
    changes = {"head": {"title": "Tide Clock"}, "summary": {"field__summary": "New"}, "link": {"field__link": "https://example.org/new"},
               f"achievement:{a}": {"achievement_text": "One, edited"}, f"lesson:{n}": {"lesson_text": "Ask early"}, f"own:{p}": {"own_value": "5"}, "source": {"sources": "/y"}}
    for part, change in changes.items():
        old = library.get_entry(1)
        assert ">Saved<" in save_part(client, 1, part, **change).text, part
        new = library.get_entry(1)
        same = {f["id"]: f for f in old["fields_list"]}
        changed = [f["id"] for f in new["fields_list"] if f != same[f["id"]]] + [k for k in ("title", "sources", "gaps", "type", "confirmed") if new[k] != old[k]]
        assert changed == [{"head": "title", "source": "sources", f"achievement:{a}": "achievements", f"lesson:{n}": "lessons",
                            f"own:{p}": p}.get(part, part)]
    assert library.get_entry(1)["gaps_list"] == ["Dates?"]
    # Missing information can be taken out, and no AI step ever gets it.
    assert "Dates?" not in text and "Dates?" in client.get("/library/entries/1").text
    save_part(client, 1, "gaps", gaps="")
    assert library.get_entry(1)["gaps_list"] == []


def test_a_draft_stays_a_draft_until_you_confirm_it(client):
    add_entry(drafts=["Maybe led it"])
    page = client.get("/library/entries/1").text
    assert "Draft" in page and "doesn’t use a draft" in page
    part = f"achievement:{library.get_entry(1)['achievements_list'][0]['id']}"
    save_part(client, 1, part, achievement_text="I helped with it.")
    [draft] = library.get_entry(1)["achievements_list"]
    assert draft["confirmed"] is False
    assert "I helped with it." not in prompts.format_entries(library.confirmed_entries())
    save_part(client, 1, part, achievement_ok=draft["id"])
    assert library.get_entry(1)["achievements_list"] == [{**draft, "confirmed": True}]


def test_achievements_keep_their_place_and_number(client):
    add_entry(achievements=["First", "Second", "Third"])
    ids = [a["id"] for a in library.get_entry(1)["achievements_list"]]
    save_part(client, 1, f"achievement:{ids[0]}", achievement_text="First, edited")
    page = save_part(client, 1, "achievement:new", achievement_text="Fourth").text
    assert re.findall(r"<h4>(.*?)</h4>", page) == [f"Achievement {n}" for n in (1, 2, 3, 4)]
    assert re.search(r'aria-label="Edit Achievement 4" autofocus>Edit</a> <span[^>]*>Saved<', page)  # the focus goes to the new one
    saved = library.get_entry(1)["achievements_list"]
    assert [a["id"] for a in saved][:3] == ids and [a["text"] for a in saved] == ["First, edited", "Second", "Third", "Fourth"]


def test_several_lessons_each_with_its_own_edit_and_remove(client):
    add_entry("project", "Clock", lessons=["Order early", "Ask first"])
    one, two = (f"lesson:{x['id']}" for x in library.get_entry(1)["lessons_list"])
    page = save_part(client, 1, "lesson:new", lesson_text=" Test on paper.\r\nThen build. ").text
    assert re.findall(r"<h4>(.*?)</h4>", page) == ["Lesson 1", "Lesson 2", "Lesson 3"]
    assert re.search(r'aria-label="Edit Lesson 3" autofocus>Edit</a> <span[^>]*>Saved<', page) and "＋ Add a lesson</a>" in page
    save_part(client, 1, two, lesson_text="Ask two users first")
    assert [x["text"] for x in library.get_entry(1)["lessons_list"]] == ["Order early", "Ask two users first", "Test on paper.\nThen build."]
    for part, message in ((two, "Write the text, or click Cancel and remove this lesson."), ("lesson:new", "Write the text, or click Cancel.")):
        page = save_part(client, 1, part, lesson_text=" ").text
        assert message in page and page.count('class="editor') == 1 and len(library.get_entry(1)["lessons_list"]) == 3
    page = client.get("/library/entries/1").text
    assert 'data-confirm="Remove this lesson? You can’t undo this."' in page
    page = client.post("/library/entries/1", params={"part": one}, data={"removed": one.partition(":")[2]}).text
    assert "Lesson removed." in page and 'aria-label="Edit Lesson 1" autofocus' in page and "Order early" not in page
    # Only the steps that write a letter or an answer get them, each one on its own.
    entries = library.confirmed_entries()
    assert "Lessons learned: Ask two users first\nLessons learned: Test on paper.\nThen build." in prompts.format_entries(entries, letter=True)
    assert "Ask two users" not in prompts.format_entries(entries)


def test_a_new_entry_with_several_lessons(client):
    typed = {**FIELDS, "lesson_id": ["", "", ""], "lesson_text": ["Order early", "", "Ask first"]}
    page = client.post("/library/entries", data={**typed, "redraw": "1"}).text
    assert entry_form_data(page)["lesson_text"] == typed["lesson_text"] and "Only the cover letter and interview steps get this." in page
    client.post("/library/entries", data=typed)
    lessons = library.get_entry(1)["lessons_list"]
    assert [x["text"] for x in lessons] == ["Order early", "Ask first"] and len({x["id"] for x in lessons}) == 2


def test_a_form_from_before_there_could_be_several_lessons_still_saves(client):
    """It was open while the app was updated, so it sends one text."""
    client.post("/library/entries", data={**FIELDS, "field-lessons": "Order early"})
    assert [x["text"] for x in library.get_entry(1)["lessons_list"]] == ["Order early"]
    client.post("/library/entries/1", params={"part": "lessons"}, data={"field-lessons": "Order very early"})
    assert [x["text"] for x in library.get_entry(1)["lessons_list"]] == ["Order very early"]
    assert client.get("/library/entries/1").status_code == 200


def test_only_what_you_removed_is_deleted(client):
    add_entry("project", achievements=["One", "Two"], own=[("A", "1", "all"), ("B", "2", "me")], skills="Go")
    one, two = (a["id"] for a in library.get_entry(1)["achievements_list"])
    first, second = (p["id"] for p in library.get_entry(1)["own_list"])
    # Added in another window after this form was opened: they are missing from it, and nobody removed them.
    client.post("/library/entries/1", data={"type": "project", "title": "Clock"})
    entry = library.get_entry(1)
    assert [a["id"] for a in entry["achievements_list"]] == [one, two] and len(entry["own_list"]) == 2 and entry["skills_list"] == ["Go"]
    page = client.get("/library/entries/1").text
    for part, ident in ((f"achievement:{one}", one), (f"own:{second}", second)):
        if part.startswith("own"):
            page = client.get("/library/entries/1", params={"edit": part}).text  # Remove is inside Edit
        form = page.split(f'action="/library/entries/1?part={part.replace(":", "%3A")}"><input type="hidden" name="removed"')[1]
        assert form.startswith(f' value="{ident}"')
        assert " removed." in client.post("/library/entries/1", params={"part": part}, data={"removed": ident}).text
    entry = library.get_entry(1)
    assert [a["id"] for a in entry["achievements_list"]] == [two] and [p["id"] for p in entry["own_list"]] == [first]
    # An emptied box is a question, not a removal.
    r = save_part(client, 1, f"achievement:{two}", achievement_text="")
    assert "Write the text, or click Cancel and remove this achievement." in r.text and library.get_entry(1)["achievements_list"]
    assert "Write the text, or click Cancel." in save_part(client, 1, "achievement:new").text


def test_an_error_keeps_the_part_open_with_what_was_typed(client):
    add_entry("project", "Clock", own=[(f"Field {i}", "x", "all") for i in range(20)], link="https://example.org")
    ident = library.get_entry(1)["own_list"][0]["id"]
    before = library.get_entry(1)
    for part, change, message in (
            ("head", {"title": " ", "field__organization": "Typed"}, "Write the name"),
            ("link", {"field__link": "example.org/typed", "public": "on"}, "starting with https://"),
            (f"own:{ident}", {"own_name": "Typed", "own_value": ""}, "Write the text, or remove this field."),
            ("own:new", {"own_name": "Typed", "own_value": "x"}, "at most 20 fields of your own")):
        page = save_part(client, 1, part, **change).text
        back = entry_form_data(page, 'class="editor')
        assert message in page and page.count('class="editor') == 1 and "data-unsaved" in page, part
        for name, typed in change.items():
            assert back[name.replace("__", "-")] == [typed.strip()], (part, name)
        for key in re.findall(r'aria-describedby="([^"]+)"', page):
            assert f'id="{key}"' in page
    assert library.get_entry(1) == before


def test_a_field_without_text_is_a_button_until_it_has_some(client):
    add_entry("project", "Clock", summary="Built it")
    page = client.get("/library/entries/1").text
    assert "<h3>Lessons learned</h3>" not in page and "＋ Lessons learned</a>" in page and "＋ Achievements</a>" in page
    page = save_part(client, 1, "lesson:new", lesson_text="Order early").text
    assert "<h3>Lessons learned</h3>" in page and "Order early" in page and "＋ Lessons learned</a>" not in page
    page = save_part(client, 1, "summary", field__summary="").text  # and back again, with the focus on its button
    assert "<h3>Summary</h3>" not in page and 'edit=summary" autofocus>＋ Summary</a>' in page and value(1, "summary") is None


def test_stories_on_the_entry_page(client):
    add_entry()
    add_entry("project", "Clock")
    before = library.get_entry(1)
    page = client.get("/library/entries/1").text
    assert "Tell me about a conflict" in page and "＋ Add a story</a>" in page
    page = save_part(client, 1, "story:new", story_title="", story_text="Typed text").text
    assert "Write a title, so you can find this story." in page and "Typed text" in page and library.list_stories() == []
    page = save_part(client, 1, "story:new", story_title=" The  outage", story_text="It broke.\r\nI fixed it.").text
    assert library.list_stories() == [{"id": 1, "title": "The outage", "text": "It broke.\nI fixed it.", "draft": 0, "entry_id": 1}]
    assert 'data-part="story:1"' in page and 'aria-label="Edit The outage" autofocus' in page and "The outage" in client.get("/library").text
    db.execute("UPDATE stories SET draft = 1")
    assert ">Draft</span>" in client.get("/library/entries/1").text
    save_part(client, 1, "story:1", story_text="Short.")
    assert library.get_story(1) == {"id": 1, "title": "The outage", "text": "Short.", "draft": 0, "entry_id": 1}
    # Another entry's page can't change or remove it, for example when it moved there in the meantime.
    for sent in ({"story_id": "1", "story_title": "x", "story_text": "x"}, {"removed": "1"}):
        assert client.post("/library/entries/2", params={"part": "story:1"}, data=sent).status_code == 404
    assert library.get_story(1)["text"] == "Short."
    page = client.post("/library/entries/1", params={"part": "story:1"}, data={"removed": "1"}).text
    assert "Story removed." in page and 'edit=story%3Anew" autofocus' in page and library.list_stories() == []
    assert library.get_entry(1) == before  # the entry itself didn't change


def test_after_a_removal_the_focus_goes_to_the_next_one(client):
    """It moves up into the empty place, so the page doesn't have to scroll."""
    add_entry(achievements=["First", "Second", "Third"], own=[("Team size", "4", "all"), ("Budget", "None", "all")])
    def remove(part):
        page = client.post("/library/entries/1", params={"part": part}, data={"removed": part.partition(":")[2]}).text
        assert " removed." in page and page.count("autofocus") == 1
        return page
    entry = library.get_entry(1)
    first, second, third = (f"achievement:{a['id']}" for a in entry["achievements_list"])
    assert f'edit={second.replace(":", "%3A")}" aria-label="Edit Achievement 1" autofocus' in remove(first)
    assert 'edit=achievement%3Anew" autofocus' in remove(third)  # the last one: the button after it
    assert 'edit=achievement%3Anew" autofocus' in remove(second)  # none left
    own = entry["own_list"]
    assert 'aria-label="Edit Budget" autofocus' in remove(f"own:{own[0]['id']}")
    assert 'edit=achievement%3Anew" autofocus' in remove(first)  # it was removed in another tab already


def test_an_own_field_with_the_name_of_a_normal_field(client):
    """It becomes that field. The page then goes to that field."""
    add_entry("project", "Clock", summary="Built it")
    page = save_part(client, 1, "own:new", own_name="lessons learned", own_value="Order early").text
    assert library.get_entry(1)["own_list"] == [] and [x["text"] for x in value(1, "lessons")] == ["Order early"]
    assert 'aria-label="Edit Lesson" autofocus' in page and page.count('role="status">Saved<') == 1
    save_part(client, 1, "own:new", own_name="Team size", own_value="4")
    page = save_part(client, 1, "own:new", own_name="Organization", own_value="Example Lab").text  # with another own field there
    assert 'aria-label="Edit the name and details" autofocus' in page and value(1, "organization") == "Example Lab"
    own = library.get_entry(1)["own_list"]
    assert [p["name"] for p in own] == ["Team size"]
    page = save_part(client, 1, f"own:{own[0]['id']}", own_name="Project background", own_value="A lab needed it").text  # renamed
    assert library.get_entry(1)["own_list"] == [] and value(1, "background") == "A lab needed it"
    assert 'aria-label="Edit Project background" autofocus' in page


def test_an_own_field_with_the_name_of_the_title_stays_an_own_field(client):
    """A project's title is called Name. The entry has a title already, so the text must not disappear behind it."""
    add_entry("project", "Clock")
    page = save_part(client, 1, "own:new", own_name="Name", own_value="Its old name was Tock").text
    assert [p["name"] for p in library.get_entry(1)["own_list"]] == ["Name"] and library.get_entry(1)["title"] == "Clock"
    assert "Its old name was Tock" in page and 'aria-label="Edit Name" autofocus' in page


def test_confirm_and_remove(client):
    add_entry(confirmed=False)
    story = library.save_story("The outage", "I fixed it.", 1)
    page = client.get("/library/entries/1").text
    assert "Not confirmed" in page and 'class="btn primary" name="value" value="1"' in page
    client.post("/library/entries/1/confirm", data={"value": "1"})
    page = client.get("/library/entries/1").text
    assert ">Confirmed<" in page and "btn primary" not in page
    save_part(client, 1, "head", title="Senior Engineer")
    assert library.get_entry(1)["confirmed"] == 1  # an edit never changes that
    client.post("/library/entries/1/confirm", data={"value": "0"})
    assert library.get_entry(1)["confirmed"] == 0
    assert "Remove this entry? Its story stays in Behavioral stories" in page
    assert "Entry removed." in client.post("/library/entries/1/delete").text and library.get_entry(1) is None
    assert library.get_story(story)["entry_id"] is None  # the story stays
    # An old resume can still link to it.
    assert "Entry #1 is not in your library any more." in client.get("/library/entries/1").text
    assert client.post("/library/entries/1", data=FIELDS).status_code == 404
    assert add_entry() == 2  # its number is never used again


# ------------------------------------------------------------------ changing the type


def test_changing_the_type_keeps_every_text(client):
    add_entry("project", "Clock", background="A lab needed it", skills="Rust", achievements=["I built it"], lessons="Order early",
              link="https://example.org/code", own=[("Team size", "4", "me")])
    page = save_part(client, 1, "head", type="education", title="Typed first", redraw="1").text
    assert library.get_entry(1)["type"] == "project"  # only shown, not saved
    data = entry_form_data(page, 'class="editor')
    assert list(data) == ["type", "title", "field-organization", "field-dates", "field-gpa"] and data["title"] == ["Typed first"]
    client.post("/library/entries/1", params={"part": "head"}, data={**data, "field-gpa": "3.9"})
    entry = library.get_entry(1)
    assert entry["type"] == "education" and entry["skills_list"] == ["Rust"] and entry["achievements_list"][0]["text"] == "I built it"
    assert value(1, "background") == "A lab needed it" and entry["link"]["value"] == "https://example.org/code"
    page = client.get("/library/entries/1").text
    assert "A lab needed it" in page and "Order early" in page and "Project background" in page and "GPA 3.9" in page
    # The AI still gets them as before, with the same people allowed to see them.
    text = prompts.format_entries(library.confirmed_entries())
    assert "Project background: A lab needed it" in text and "Order early" not in text and "example.org" not in text
    assert "Order early" in prompts.format_entries(library.confirmed_entries(), letter=True)
    # Clearing the text takes it out.
    save_part(client, 1, "background", field__background="")
    assert value(1, "background") is None


def test_text_typed_before_the_type_changed_is_not_lost(client):
    typed = {"type": "course", "title": "Clock", "field-background": "Typed for a project",
             "lesson_id": "", "lesson_text": "Private-ish", "achievement_id": "", "achievement_text": "Typed too"}
    page = client.post("/library/entries", data={**typed, "redraw": "1"}).text
    assert "Typed for a project" in page and "Typed too" in page and "Private-ish" in page and "More fields · 2 filled in" in page
    client.post("/library/entries", data={**typed, "confirmed": "on"})
    lessons = next(f for f in library.get_entry(1)["fields_list"] if f["id"] == "lessons")
    assert lessons["name"] == "Lessons learned" and lessons["seen_by"] == "letter"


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


FOR_ALL = {"profile_summary", "match_job", "tailor_resume", "verify_resume"}
FOR_LETTER = {"cover_letter", "review_letter", "suggest_questions", "draft_answer"}


def test_every_ai_step_gets_only_what_you_allow(scenario):  # noqa: F811
    client, ident, url, fake = scenario
    # A type of your own, with a field that only you may see. The entry has no source.
    client.post("/settings/types/new", data={
        "name": "Volunteer work", "section": "experience", "show": "on", "field_id": ["title", "organization", ""],
        "field_type": ["text"] * 3, "field_name": ["Title", "Organization", "Pay"], "field_seen_by": ["all", "all", "me"]})
    entry_id = add_entry("volunteer-work", "Coding Club Helper", organization="Example Library", own=[
        ("Team size", "Three friends", "all"), ("Plan", "Order parts early", "letter"), ("Salary", "Topsecret pay", "me")],
        gaps="Topsecret question")
    pay = next(f["id"] for f in entry_types.get("volunteer-work")["fields"] if f["name"] == "Pay")
    save_part(client, entry_id, pay, **{f"field-{pay}": "Topsecret hours"})
    project = add_entry("project", "Tide Clock", achievements=["I soldered the board."], drafts=["Topsecret draft"], lessons="Order early next time",
                        link="https://example.org/topsecret", sources="/Users/you/topsecret", gaps="Topsecret gap")
    # A removed field keeps who may see it.
    client.post("/settings/types/volunteer-work", data={
        "name": "Volunteer work", "show": "on", "removed": pay, "field_id": ["title", "organization"], "field_type": ["text"] * 2,
        "field_name": ["Title", "Organization"], "field_seen_by": ["all", "all"]})
    assert value(entry_id, pay) == "Topsecret hours"
    library.save_story("Solder smoke", "I kept calm.", project)
    library.save_story("Two teammates", "Loose story text.", None)
    basics.save([{"name": "Phone number", "value": "Topsecret 555"}])
    fake.responses["match_job"]["relevant_entry_ids"] = [entry_id, 1]
    sent = run_every_step(client, ident, url, fake)
    assert set(sent) == FOR_ALL | FOR_LETTER | {"review_resume"}  # the last one gets the resume, never the library
    for task in FOR_ALL | FOR_LETTER:
        assert f"[Entry {entry_id}] work (Volunteer work): Coding Club Helper — Example Library" in sent[task], task
        assert "Team size: Three friends" in sent[task] and "I soldered the board." in sent[task], task
        assert "Story — Solder smoke: I kept calm." in sent[task], task
        for text in ("Plan: Order parts early", "Lessons learned: Order early next time", "[Story about no entry] Two teammates: Loose story text."):
            assert (text in sent[task]) == (task in FOR_LETTER), (task, text)
    assert "Tide Clock" not in sent["review_resume"]
    for task, prompt, _ in fake.calls:
        assert "topsecret" not in prompt.lower() and "Salary" not in prompt, task
    for page in ("/library", f"/library/entries/{entry_id}", f"/jobs/{applications.get(ident)['job_id']}"):
        assert "Coding Club Helper" in client.get(page).text, page
    assert client.get(url).status_code == 200


def test_a_letter_only_text_makes_only_the_letter_out_of_date(scenario):  # noqa: F811
    client, ident, url, fake = scenario
    run_every_step(client, ident, url, fake)

    def stale():
        state = reviews.workspace(applications.get(ident), documents.get(ident, "resume"), documents.get(ident, "cover_letter"))
        return state["outdated_plan"], state["resume"]["stale"], state["cover_letter"]["stale"]

    assert stale() == (False, False, False)
    save_part(client, 1, "own:new", own_name="Salary", own_value="Private", own_seen_by="me")
    save_part(client, 1, "source", sources="/Users/you/x")
    client.post("/library/entries/1", params={"part": "gaps"}, data={"gaps": "Dates?"})
    assert library.get_entry(1)["gaps_list"] == ["Dates?"] and library.get_entry(1)["own_list"]
    basics.save([{"name": "Name", "value": "Alex Example"}])
    assert stale() == (False, False, False)
    library.save_story("A conflict", "We talked.", None)
    assert stale() == (False, False, True)
    library.delete_story(1)
    save_part(client, 1, "own:new", own_name="Plan", own_value="Ask early", own_seen_by="letter")
    assert stale() == (False, False, True)
    save_part(client, 1, "own:new", own_name="Team size", own_value="4", own_seen_by="all")
    assert stale() == (True, True, True)


def test_no_library_text_for_no_entries_and_an_unconfirmed_one_stays_out(env):
    assert prompts.format_entries(library.confirmed_entries()) == "(The library has no confirmed entries yet.)"
    add_entry(confirmed=False)
    library.save_story("Hidden", "It is about an entry that isn't confirmed.", 1)
    assert prompts.format_entries(library.confirmed_entries(), letter=True) == "(The library has no confirmed entries yet.)"


def test_the_more_private_setting_of_a_text_counts(env):
    add_entry("project", lessons="Quiet")
    fields = [{**f, "seen_by": "me"} if f["id"] == "lessons" else f for f in entry_types.get("project")["fields"]]
    db.execute("UPDATE entry_types SET fields = ? WHERE key = 'project'", (db.dumps(fields),))
    entry = library.get_entry(1)
    fitted = entry_types.fit(entry["fields_list"], entry_types.get("project"))
    assert next(f for f in fitted if f["id"] == "lessons")["seen_by"] == "me"
