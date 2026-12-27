"""Entries made and edited by hand, the fields each type asks for, and what the AI gets. Fake AI, made-up data."""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from jobdesk import db
from jobdesk.ai import prompts
from jobdesk.main import app
from jobdesk.services import applications, basics, documents, entry_types, interview, jobs, library, reviews, versions
from conftest import add_entry, entry_form_data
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


def edit(client, entry_id: int, **changes):
    """Open Edit, change some of what it shows, and save."""
    data = entry_form_data(client.get(f"/library/entries/{entry_id}/edit").text)
    return client.post(f"/library/entries/{entry_id}", data={**data, **{k.replace("__", "-"): v for k, v in changes.items()}})


def value(entry_id: int, field: str):
    return next((f["value"] for f in library.get_entry(entry_id)["fields_list"] if f["id"] == field), None)


def asked(page: str) -> list[str]:
    """The fields a form asks for, by name, in order. "More fields" are not part of it."""
    card = re.sub(r"<template.*?</template>", "", page.split("<h2>Details</h2>")[1].split("</section>")[0], flags=re.S)
    return [m[1] or m[2] for m in re.finditer(r'name="(?:field-)?([a-z]+)"|name="(achievement_text)"', card)]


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
    assert r.text.index("Team size") < r.text.index("<h2>Source</h2>") < r.text.index("/Users/you/clock")
    assert "<li>Runs for a year</li>" in r.text and "/Users/you/clock" in r.text
    text = prompts.format_entries(library.confirmed_entries())
    assert text.startswith("[Entry 1] project: Tide Clock — Personal Project\nSummary: I built a clock.\nResults:\n- Runs for a year\n")
    assert "Skills and tools: Rust, E-ink\n" in text and "I soldered it. My team drew the case." in text
    assert "/Users/you" not in text and "example.org" not in text


@pytest.mark.parametrize("key,fields", [
    ("work", "type title organization location dates summary skills achievement_text sources"),
    ("project", "type title organization summary background results skills achievement_text lessons link public sources"),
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
             "achievement_text": ["Typed one", "Typed two"], "removed": ["gone1"],
             **own(("", "", "No name yet", "letter"), ("", "GPA", "", "me"), ("", "x" * 61, "y" * 2001, "everyone"))}
    r = client.post("/library/entries", data=typed)
    for message in ("Write the name", "starting with https://", "Give this field a name.",
                    "Write the text, or remove this field.", "Use at most 60 characters.",
                    "Use at most 2,000 characters. This has 2,001.", "Choose who may see it."):
        assert message in r.text, message
    assert "Nothing is saved yet." in r.text and r.text.count('aria-invalid="true"') == 7
    back = entry_form_data(r.text)
    for key in ("field-summary", "field-skills", "field-link", "achievement_text", "removed", "own_name", "own_value", "sources"):
        typed_value = typed[key]
        assert back[key] == (typed_value if isinstance(typed_value, list) else [typed_value]), key
    assert back["own_seen_by"][:2] == ["letter", "me"] and library.list_entries() == []
    # Every message names its box, so a screen reader reads them together.
    for key in re.findall(r'aria-describedby="([^"]+)"', r.text):
        assert f'id="{key}"' in r.text
    assert "Choose a type." in client.post("/library/entries", data={**FIELDS, "type": ""}).text


def test_text_boxes_grow_with_their_text(client):
    entry_id = add_entry("project", "Tide Clock")
    for url in [f"/library/entries/{entry_id}/edit", "/library/stories/new"]:
        form = re.search(r"<form[^>]*data-form.*?</form>", client.get(url).text, re.S).group()
        assert "<textarea" in form and 'class="tall-text"' in form.split(">")[0], url
    rule = re.search(r"\.tall-text textarea \{(.*?)\}", client.get("/static/style.css").text, re.S).group(1)
    assert "field-sizing: content" in rule and "min-height" in rule


def test_each_achievement_has_the_note_between_its_title_and_its_box(client):
    entry_id = add_entry("project", "Tide Clock", achievements=["I built it.", "I sold it."])
    labels = re.findall(r'<label><span><span data-number.*?</label>', client.get(f"/library/entries/{entry_id}/edit").text, re.S)
    note = "What challenge or problem you faced, what you did, and what the result was."
    assert len(labels) == 3  # the two saved ones, and the one that Add an achievement copies
    assert all(label.index("data-number") < label.index(note) < label.index("<textarea") for label in labels)


def test_an_entry_has_at_most_twenty_own_fields(client):
    many = own(*(("", f"Field {i}", "x", "all") for i in range(21)))
    assert "at most 20 fields of your own" in client.post("/library/entries", data={**FIELDS, **many}).text
    assert library.list_entries() == []


def test_edit_shows_what_is_saved_and_changes_only_what_you_change(client):
    add_entry("project", "Clock", summary="Line one\n\nLine <two> & \"three\"", results="a\nb", link="https://example.org/code", public=True,
              achievements=["One"], drafts=["Maybe"], own=[("Team size", "4", "all")], gaps="Dates?", sources="/x", lessons="Ask")
    before = library.get_entry(1)
    text = prompts.format_entries([before])
    assert "Entry saved." in edit(client, 1).text
    after = library.get_entry(1)
    assert {k for k in before if before[k] != after[k]} <= {"updated_at"}
    assert prompts.format_entries([after]) == text  # opening and saving never makes a match look out of date
    edit(client, 1, title="Tide Clock")
    changed = library.get_entry(1)
    assert changed["title"] == "Tide Clock" and changed["fields"] == before["fields"] and changed["gaps_list"] == ["Dates?"]
    # Missing information can be taken out, and no AI step ever gets it.
    assert "Dates?" not in text and "Dates?" in client.get("/library/entries/1").text
    edit(client, 1, gaps="")
    assert library.get_entry(1)["gaps_list"] == []


def test_a_draft_stays_a_draft_until_you_confirm_it(client):
    add_entry(drafts=["Maybe led it"])
    page = client.get("/library/entries/1").text
    assert "Draft" in page and "doesn’t use a draft" in page
    edit(client, 1, achievement_text=["I helped with it."])
    [draft] = library.get_entry(1)["achievements_list"]
    assert draft["confirmed"] is False
    assert "I helped with it." not in prompts.format_entries(library.confirmed_entries())
    edit(client, 1, achievement_ok=[draft["id"]])
    assert library.get_entry(1)["achievements_list"] == [{**draft, "confirmed": True}]


def test_achievements_keep_their_place_and_number(client):
    add_entry(achievements=["First", "Second", "Third"])
    ids = [a["id"] for a in library.get_entry(1)["achievements_list"]]
    data = entry_form_data(client.get("/library/entries/1/edit").text)
    assert data["achievement_id"] == ids
    data["achievement_text"][0] = "First, edited"
    client.post("/library/entries/1", data={**data, "achievement_id": [*ids, ""], "achievement_text": [*data["achievement_text"], "Fourth"]})
    saved = library.get_entry(1)["achievements_list"]
    assert [a["id"] for a in saved][:3] == ids and [a["text"] for a in saved] == ["First, edited", "Second", "Third", "Fourth"]


def test_only_what_you_removed_is_deleted(client):
    add_entry("project", achievements=["One", "Two"], own=[("A", "1", "all"), ("B", "2", "me")], skills="Go")
    one, two = (a["id"] for a in library.get_entry(1)["achievements_list"])
    first, second = (p["id"] for p in library.get_entry(1)["own_list"])
    # Added in another window after this form was opened: they are missing from it, and nobody removed them.
    client.post("/library/entries/1", data={"type": "project", "title": "Clock"})
    entry = library.get_entry(1)
    assert [a["id"] for a in entry["achievements_list"]] == [one, two] and len(entry["own_list"]) == 2 and entry["skills_list"] == ["Go"]
    client.post("/library/entries/1", data={**FIELDS, "removed": [one, second]})
    entry = library.get_entry(1)
    assert [a["id"] for a in entry["achievements_list"]] == [two] and [p["id"] for p in entry["own_list"]] == [first]
    # An emptied box is a question, not a removal.
    r = client.post("/library/entries/1", data={**FIELDS, "achievement_id": [two], "achievement_text": [""]})
    assert "Write the text, or remove this achievement." in r.text and library.get_entry(1)["achievements_list"]


def test_confirm_and_remove(client):
    add_entry(confirmed=False)
    story = library.save_story("The outage", "I fixed it.", 1)
    page = client.get("/library/entries/1").text
    assert "Not confirmed" in page and 'class="btn primary" name="value" value="1"' in page
    client.post("/library/entries/1/confirm", data={"value": "1"})
    page = client.get("/library/entries/1").text
    assert ">Confirmed<" in page and "btn primary" not in page
    data = entry_form_data(client.get("/library/entries/1/edit").text)
    data.pop("confirmed")
    client.post("/library/entries/1", data=data)
    assert library.get_entry(1)["confirmed"] == 0
    assert "Remove this entry? Its story stays in Behavioral stories" in client.get("/library/entries/1/edit").text
    assert "Entry removed." in client.post("/library/entries/1/delete").text and library.get_entry(1) is None
    assert library.get_story(story)["entry_id"] is None  # the story stays
    # An old resume can still link to it.
    assert "Entry #1 is not in your library any more." in client.get("/library/entries/1").text
    for r in (client.get("/library/entries/1/edit"), client.post("/library/entries/1", data=FIELDS)):
        assert r.status_code == 404
    assert add_entry() == 2  # its number is never used again


# ------------------------------------------------------------------ changing the type


def test_changing_the_type_keeps_every_text(client):
    add_entry("project", "Clock", background="A lab needed it", skills="Rust", achievements=["I built it"], lessons="Order early",
              link="https://example.org/code", own=[("Team size", "4", "me")])
    page = client.post("/library/entries/1", data={**entry_form_data(client.get("/library/entries/1/edit").text),
                                                   "type": "education", "redraw": "1"}).text
    assert library.get_entry(1)["type"] == "project"  # only shown, not saved
    assert "More fields · 5 filled in" in page and "This type doesn’t ask for these" in page
    client.post("/library/entries/1", data=entry_form_data(page))
    entry = library.get_entry(1)
    assert entry["type"] == "education" and entry["skills_list"] == ["Rust"] and entry["achievements_list"][0]["text"] == "I built it"
    assert value(1, "background") == "A lab needed it" and entry["link"]["value"] == "https://example.org/code"
    page = client.get("/library/entries/1").text
    assert "A lab needed it" in page and "Order early" in page and "Project background" in page
    # The AI still gets them as before, with the same people allowed to see them.
    text = prompts.format_entries(library.confirmed_entries())
    assert "Project background: A lab needed it" in text and "Order early" not in text and "example.org" not in text
    assert "Order early" in prompts.format_entries(library.confirmed_entries(), letter=True)
    # Clearing the text takes it out.
    edit(client, 1, field__background="")
    assert value(1, "background") is None


def test_text_typed_before_the_type_changed_is_not_lost(client):
    typed = {"type": "course", "title": "Clock", "field-background": "Typed for a project", "field-lessons": "Private-ish",
             "achievement_id": "", "achievement_text": "Typed too"}
    page = client.post("/library/entries", data={**typed, "redraw": "1"}).text
    assert "Typed for a project" in page and "Typed too" in page and "More fields · 2 filled in" in page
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
        ("Team size", "Three friends", "all"), ("Plan", "Order parts early", "letter"), ("Salary", "Topsecret pay", "me")])
    pay = next(f["id"] for f in entry_types.get("volunteer-work")["fields"] if f["name"] == "Pay")
    edit(client, entry_id, **{f"field-{pay}": "Topsecret hours", "sources": "", "gaps": "Topsecret question"})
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
    edit(client, 1, **own(("", "Salary", "Private", "me")), sources="/Users/you/x", gaps="Dates?")
    basics.save([{"name": "Name", "value": "Alex Example"}])
    assert stale() == (False, False, False)
    library.save_story("A conflict", "We talked.", None)
    assert stale() == (False, False, True)
    library.delete_story(1)
    edit(client, 1, **own(("", "Plan", "Ask early", "letter")))
    assert stale() == (False, False, True)
    edit(client, 1, **own(("", "Team size", "4", "all")))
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
