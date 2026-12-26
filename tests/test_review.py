from __future__ import annotations

import io
from copy import deepcopy
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from jobdesk import db, tasks
from jobdesk.ai import prompts, schemas
from jobdesk.main import app
from jobdesk.services import applications, documents, jobs, library, resume_doc, reviews, scoring, versions
from conftest import add_read_achievement, entry_form_data
from test_flow import ENTRIES, JOB_LINK, JD, MATCH, RESUME, extract

REQ = [{"importance": "required", "text": "Python"}, {"importance": "preferred", "text": "Go"},
       {"importance": "eligibility", "text": "Bachelors or Master degree in Computer Science"}]


def ratings():
    return {"ratings": [{"id": "R1", "rating": 4, "quote": "Python", "reason": "Implemented service"},
                        {"id": "R2", "rating": 2, "quote": "Go", "reason": "Project"}],
            "eligibility": [{"id": "R3", "status": "unknown", "reason": "Ask candidate"}]}


def dimensions(weights):
    return {k: {"rating": 3, "reason": "Specific"} for k in weights}


@pytest.fixture
def scenario(env):
    fake = env["fake"]
    doc_id, _ = library.upsert_doc("manual", "notes", "notes", "Personal notes")
    library.replace_entries(doc_id, deepcopy(ENTRIES["entries"]) + [{"type": "course", "title": "Networking"}])
    library.confirm_doc(doc_id)
    aid = add_read_achievement(1, "Library-only detail", "proof")
    source = {"entries": [1, 999], "achievements": [aid, "bogus"], "requirements": ["R1", "R7"]}
    fake.responses.update({
        "extract_job": {**extract(""), "requirements": REQ},
        "match_job": {**deepcopy(MATCH), **ratings(), "plan": [{**source, "section": "Work", "words": 50,
                     "strength": "Python services"}], "exclusion": "Less relevant"},
        "tailor_resume": {**RESUME, "citations": [{**source, "bullet": "Shipped APIs used by 1M users."}]},
        "cover_letter": {"greeting": "Hello,", "paragraphs": ["A useful example."], "closing": "Thanks,"},
        "review_resume": lambda _: {**ratings(), "dimensions": dimensions(schemas.RESUME_DIMENSIONS),
                                    "suggestions": ["Explain a decision"]},
        "verify_resume": {"issues": [{"source": "Entry 1", "claim": "Unsupported", "problem": "Check",
                                      "correction": "Remove"}], "opportunities": ["Mention APIs"]},
        "review_letter": {"dimensions": dimensions(schemas.LETTER_DIMENSIONS), "strongest": "A useful example.",
                          "generic": "Thanks", "revision": "Personalize", "issues": []},
    })
    job_id = jobs.create(JD, JOB_LINK)
    tasks.run_pending_sync()
    jobs.reanalyze(job_id)
    tasks.run_pending_sync()
    assert jobs.get(job_id)["match_data"]["score"] == 88
    ident = applications.create_for_job(job_id)
    with TestClient(app, base_url="http://localhost") as client:
        yield client, ident, f"/applications/{ident}", fake


def finish():
    tasks.run_pending_sync()
    assert not db.query("SELECT kind,error FROM tasks WHERE status='error'")


def test_stable_import_and_merge(env):
    doc_id, _ = library.upsert_doc("manual", "n", "Notes", "Original")
    items = deepcopy(ENTRIES["entries"])
    items[0]["achievements"] = [{"action": "Draft-only claim", "source": "notes"}]
    library.replace_entries(doc_id, items)
    library.confirm_doc(doc_id)
    original = library.get_entry(1)
    assert "Draft-only claim" not in prompts.format_entries(library.confirmed_entries())
    aid = original["achievements_list"][0]["id"]
    db.execute("UPDATE library_entries SET achievements = ? WHERE id = 1",
               (db.dumps([{**original["achievements_list"][0], "confirmed": True}]),))
    db.execute("UPDATE library_entries SET summary='Edited by me' WHERE id=1")
    items[0]["dates"] = "New dates"
    library.replace_entries(doc_id, items)
    assert library.get_entry(1)["confirmed"] and library.get_entry(1)["summary"] == "Edited by me"
    pending = library.proposals(doc_id)
    assert len(pending) == 1
    with TestClient(app) as client:
        assert "Edited by me" in client.get("/library").text
        assert "Draft-only claim" in client.get("/library/entries/1").text
        client.post(f"/library/proposals/{pending[0]['id']}", data={"action": "merge", "dates": "on"})
    changed = library.get_entry(1)
    assert changed["summary"] == "Edited by me" and changed["dates"] == "New dates" and not changed["confirmed"]
    assert changed["achievements_list"][0]["confirmed"] and changed["achievements_list"][0]["id"] == aid
    library.replace_entries(doc_id, [])
    assert len(library.list_entries()) == 2 and all(p["missing"] for p in library.proposals(doc_id))


def test_saving_an_achievement_keeps_its_place(env):
    doc_id, _ = library.upsert_doc("manual", "n", "Notes", "Original")
    library.replace_entries(doc_id, deepcopy(ENTRIES["entries"]))
    ids = [add_read_achievement(1, action, confirmed=False) for action in ("First", "Second", "Third")]
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        data = entry_form_data(client.get("/library/entries/1/edit").text)
        assert data["achievement_id"] == ids
        data["achievement_text"][0] = "First, edited"
        data["achievement_ok"] = [ids[0]]
        client.post("/library/entries/1", data=data)
    saved = library.get_entry(1)["achievements_list"]
    assert [a["id"] for a in saved] == ids
    assert saved[0] == {"id": ids[0], "confirmed": True, "text": "First, edited"}
    assert [a["action"] for a in saved[1:]] == ["Second", "Third"] and not any(a["confirmed"] for a in saved[1:])


def test_saving_achievements_says_saved_and_shows_them(env):
    doc_id, _ = library.upsert_doc("manual", "n", "Notes", "Original")
    library.replace_entries(doc_id, deepcopy(ENTRIES["entries"]))
    first = add_read_achievement(1, "First", confirmed=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        data = entry_form_data(client.get("/library/entries/1/edit").text)
        data["achievement_ok"] = [first]
        data["achievement_id"].append("")
        data["achievement_text"].append("Second")
        r = client.post("/library/entries/1", data=data, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/library/entries/1?")
        page = client.get(r.headers["location"]).text
        assert "Entry saved." in page
        shown = page.split('id="achievements"')[1].split("</section>")[0]
        assert "First" in shown and "Second" in shown and "Draft" not in shown  # both are confirmed now
        second = library.get_entry(1)["achievements_list"][1]
        assert second["text"] == "Second" and second["confirmed"]
        data = entry_form_data(client.get("/library/entries/1/edit").text)
        data["achievement_id"].pop()
        data["achievement_text"].pop()
        client.post("/library/entries/1", data={**data, "removed": [second["id"]]})
    assert [a["id"] for a in library.get_entry(1)["achievements_list"]] == [first]


def test_independent_review_and_revision(scenario):
    c, ident, url, fake = scenario
    c.post(f"{url}/resume/generate")
    finish()
    assert "Python services" in fake.calls[-1][1]
    old = versions.current(ident, "resume")["id"]
    citation = documents.get(ident, "resume")["content_data"]["citations"][0]
    assert citation["entries"] == [1] and citation["requirements"] == ["R1"] and len(citation["achievements"]) == 1
    c.post(f"{url}/workflow/review", data={"version": old})
    finish()
    report = reviews.latest(old)
    assert report["score"] == report["baseline"]["score"] == 80
    assert report["inspection"]["provisional"]
    assert report["inspection"]["terms"]["Python"] == ["Summary", "Skills", "Projects"]
    assert len([t for t, _, _ in fake.calls if t == "review_resume"]) == 2
    for task, text, _ in fake.calls:
        if task == "review_resume":
            assert "Library-only detail" not in text and "Python services" not in text
        if task == "verify_resume":
            assert "Library-only detail" in text
    page = c.get(url).text
    assert "Explain a decision" in page and "Unsupported" in page and "Provisional" in page
    c.post(f"{url}/workflow/revise", data={"version": old, "changes": "0", "rounds": "2"})
    finish()
    history = versions.history(ident, "resume")
    assert len(history) == 2  # stop if score is unchanged or issues remain
    latest = history[0]["id"]
    assert "Explain a decision" in [p for t,p,_ in fake.calls if t == "tailor_resume"][-1]
    assert reviews.latest(latest)["score"] == 80
    assert "Scoring breakdown" in c.get(f"{url}/versions/{latest}?compare={old}").text
    assert c.get(f"{url}/versions/{old}?file=pdf").content.startswith(b"%PDF")
    assert c.get(f"/applications/999/versions/{old}").status_code == 404
    c.post(f"{url}/workflow/restore", data={"version": old})
    assert len(versions.history(ident, "resume")) == 3


def test_letter_context_and_staleness(scenario):
    c, ident, url, fake = scenario
    for n, mode in enumerate(["private", "context", "include", "include"]):
        c.post("/library/personal", data={"sharing": mode, "body": f"Note-{n}", "topic": "Interest"})
    c.post(f"{url}/preferences", data={"notes": ["1","2","3"], "motivation": "One-off motivation",
                                       "url": "https://example.org", "excerpt": "Company facts"})
    c.post(f"{url}/resume/generate")
    finish()
    rid = versions.current(ident, "resume")["id"]
    c.post(f"{url}/workflow/approve", data={"version": rid})
    c.post(f"{url}/cover/generate")
    finish()
    text = fake.calls[-1][1]
    assert all(x in text for x in ["Note-1","Note-2","Company facts","One-off motivation","Example University"])
    assert all("Note-0" not in p and "Note-3" not in p for _,p,_ in fake.calls)
    lid = versions.current(ident, "cover_letter")["id"]
    letter = {"kind":"cover_letter", "version":lid}
    c.post(f"{url}/workflow/review", data=letter)
    finish()
    assert "Personalize" in c.get(url).text
    c.post(f"{url}/workflow/approve", data=letter)
    assert versions.current(ident, "cover_letter")["approved_at"]
    c.post(f"{url}/workflow/restore", data={"version":rid})
    assert "earlier resume" in c.get(url).text
    with pytest.raises(ValueError):
        versions.approved_resume(ident)
    assert versions.fetch(ident, rid)["approved_at"]


def test_layout_link_and_external_changes(scenario):
    c, ident, url, fake = scenario
    db.execute("UPDATE library_entries SET links=? WHERE id=2",
               (db.dumps({"public": True, "repository":"https://example.org/code"}),))
    c.post(f"{url}/preferences", data={"section":"resume", "first":"education", "summary":"off",
                                      "links":"on", "courses":"3", "limit":"1"})
    c.post(f"{url}/resume/generate")
    finish()
    doc = documents.get(ident, "resume")
    path = Path(doc["docx_path"])
    text = resume_doc.docx_text(path)
    assert "Summary" not in text and text.index("Education") < text.index("Technical Skills")
    assert "Relevant coursework: Networking" in text
    assert any(link.url == "https://example.org/code" for p in Document(path).paragraphs for link in p.hyperlinks)
    version = versions.current(ident, "resume")
    versions.approve(ident, "resume", version["id"])
    edited = Document(path)
    edited.add_paragraph("Edited in Word")
    edited.save(path)
    assert "Save snapshot" in c.get(url).text
    with pytest.raises(ValueError):
        versions.approved_resume(ident)
    assert versions.current(ident, "resume")["label"] == "External edit"
    assert "Edited in Word" not in versions.word_text(versions.fetch(ident,version["id"])["docx"])


def test_scoring_missing_and_invalid_quotes():
    reqs = scoring.requirements(REQ[:1], JD)
    row = {"ratings": ratings()["ratings"][:1]}
    assert scoring.score(row, reqs, "Only Java", "candidate")["score"] == 0
    assert scoring.score({}, [], "", "candidate")["score"] is None
    with pytest.raises(ValueError):
        scoring.score({"ratings":[]}, reqs, "Python", "candidate")
    warnings = []
    assert scoring.requirements([{"text":"Invented skill", "importance":"required"}], JD, warnings=warnings) == []
    assert warnings[0]["text"] == "Invented skill"
    assert resume_doc.keyword_in_text("AWS", "Amazon Web Services")


def test_actual_pdf_text_and_mismatch(env):
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"):NameObject("/Font"),NameObject("/Subtype"):NameObject("/Type1"),
                             NameObject("/BaseFont"):NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):DictionaryObject({NameObject("/F1"):font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 700 Td (Visible in the PDF) Tj ET")
    page[NameObject("/Contents")] = stream
    f = io.BytesIO()
    writer.write(f)
    result = reviews.inspect_files(env["resume"].read_bytes(), f.getvalue(), [])
    assert result["text"] == "Visible in the PDF" and not result["provisional"]
    assert result["checks"]["Word content in PDF"] == "Review" and result["missing"]


def test_migration_removes_old_writing_rules_table(env):
    db.execute("CREATE TABLE guide (key TEXT PRIMARY KEY, title TEXT, content TEXT, updated_at TEXT)")
    db.init_db()
    assert not db.query("SELECT name FROM sqlite_master WHERE name='guide'")


def test_version_protects_newer_user_edits(scenario):
    c, ident, url, fake = scenario
    c.post(f"{url}/resume/generate")
    finish()
    c.post(f"{url}/resume/generate")
    c.post(f"{url}/resume/save", data={"summary":"Keep my edits."})
    tasks.run_pending_sync()
    assert "changed while working" in tasks.latest_for("application", ident, "tailor_resume")["error"]
    assert documents.get(ident, "resume")["content_data"]["summary"] == "Keep my edits."
    assert len(versions.history(ident, "resume")) == 2


def test_failed_pdf_and_rebuild_preserves_word(scenario, monkeypatch):
    c, ident, url, fake = scenario
    c.post(f"{url}/resume/generate")
    finish()
    with monkeypatch.context() as changes:
        def fail(*args, **kwargs):
            raise RuntimeError("Conversion unavailable")
        changes.setattr(resume_doc, "to_pdf", fail)
        c.post(f"{url}/resume/save", data={"summary":"No PDF yet."})
    doc = documents.get(ident, "resume")
    version = versions.current(ident, "resume")
    assert not doc["pdf_path"] and not version["has_pdf"]
    assert not Path(doc["docx_path"]).with_suffix(".pdf").exists()
    word = Path(doc["docx_path"]).read_bytes()
    c.post(f"{url}/workflow/pdf", data={"version":version["id"]})
    rebuilt = versions.current(ident, "resume")
    assert rebuilt["has_pdf"] and versions.fetch(ident, rebuilt["id"])["docx"] == word


def test_shortening_and_bound(scenario, monkeypatch):
    c, ident, url, fake = scenario
    monkeypatch.setattr(resume_doc, "page_count", lambda path: 2)
    def writer(text):
        if "Shorten it." in text:
            assert JD in text and "Python services" in text and "R1" in text
            return {**RESUME, "citations":[]}
        return {**RESUME, "citations":[{"bullet":"Built a CLI.", "entries":[2], "requirements":["R1"]}]}
    fake.responses["tailor_resume"] = writer
    c.post(f"{url}/resume/generate")
    finish()
    assert len([t for t,_,_ in fake.calls if t == "tailor_resume"]) == 3
    assert "Check coverage after shortening: Python" in documents.get(ident, "resume")["notes"]


def test_upgrading_pre_review_tables(env):
    # Simulate the columns in a pre-upgrade database with saved user data.
    doc_id, _ = library.upsert_doc("manual", "prior", "Old notes", "Prior material")
    library.replace_entries(doc_id, deepcopy(ENTRIES["entries"]))
    library.confirm_doc(doc_id)
    with db.tx() as conn:
        for table, columns in db.ADDITIONS.items():
            for column in columns:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.init_db()
    db.init_db()
    assert library.get_entry(1)["confirmed"] == 1
    assert library.get_entry(1)["achievements_list"] == []
    assert library.get_doc(doc_id)["raw_text"] == "Prior material"


def test_selected_excerpt_is_sent_only_on_read(env, tmp_path):
    from jobdesk.services import projects
    folder = tmp_path / "example"
    folder.mkdir()
    (folder / "notes.md").write_text("Example project")
    env["fake"].responses["read_project"] = {"entry": ENTRIES["entries"][1], "files_consulted":["notes.md"]}
    ident = projects.add_folder(str(folder))
    finish()
    with TestClient(app) as c:
        c.post(f"/library/docs/{ident}/excerpt", data={"excerpt":"An unverified proposal"})
        assert len(env["fake"].calls) == 1
        c.post(f"/library/docs/{ident}/process")
        finish()
    assert "An unverified proposal" in env["fake"].calls[-1][1]
    assert "unverified context" in env["fake"].calls[-1][1]


def test_requirement_quotes_match_whole_words():
    items = [{"text": skill, "importance": "preferred"} for skill in ("Java", "Go")]
    skipped = []
    assert scoring.requirements(items, "JavaScript and Google Cloud", warnings=skipped) == []
    assert skipped == items
    quotes = scoring.requirements(items, "JavaScript, Google Cloud, JAVA and GO.")
    assert [r["text"] for r in quotes] == ["JAVA", "GO"]


def test_partial_extraction_and_manual_correction(env):
    posting = ("We are looking for a developer to join our software team this summer.\n"
               "• 3 years’ experience\n• Java, or Go\n• Python – advanced\n• testing")
    items = [{"importance": "required", "text": quote} for quote in
             ["3 YEARS'   experience", "Java or Go", "Python - advanced", "Python – advanced testing"]]
    env["fake"].responses["extract_job"] = {
        **extract(""), "requirements": items, "posting_date": {"date": "2026-12-01"},
        "deadline": {"date": "2026-12-20"}}
    ident = jobs.create(posting, JOB_LINK)
    finish()
    row = jobs.get(ident)
    assert row["stage"] == "review" and row["company"] and row["title"]
    assert row["posting_date"] == "2026-12-01" and row["deadline"] == "2026-12-20"
    assert [r["text"] for r in row["requirements_list"]] == ["3 years’ experience", "Java, or Go", "Python – advanced"]
    assert row["unmatched"] == [items[-1]]
    with TestClient(app) as client:
        page = client.get(f"/jobs/{ident}").text
        assert "Check skipped requirements" in page and "Python – advanced testing" in page
        data = {key: row[key] or "" for key in jobs.REVIEW_FIELDS}
        data.update(requirements_preferred="Invented qualification", dismiss_unmatched="on")
        page = client.post(f"/jobs/{ident}/review", data=data).text
        assert "Could not locate" in page and jobs.get(ident)["unmatched"]
        data["requirements_preferred"] = "testing"
        client.post(f"/jobs/{ident}/review", data=data)
        saved = jobs.get(ident)
        assert saved["requirements_list"][-1] == {"id": "R4", "text": "testing", "importance": "preferred"}
        assert saved["unmatched"] == []


def _prepare_revision(scenario):
    client, ident, url, fake = scenario
    client.post(f"{url}/resume/generate")
    finish()
    version = versions.current(ident, "resume")["id"]
    client.post(f"{url}/workflow/review", data={"version": version})
    finish()
    versions.approve(ident, "resume", version)
    fake.responses["tailor_resume"] = {**RESUME, "summary": "Revised Python and Go engineer."}
    return version


def _result(rating):
    return {**ratings(), "dimensions": {k: {"rating": rating, "reason": "Test"} for k in schemas.RESUME_DIMENSIONS},
            "suggestions": ["Unselected change A", "Unselected change B"]}


@pytest.mark.parametrize("rating,issues", [(1, False), (3, False), (4, True)])
def test_held_revision_preserves_approved_working_files_and_sent(scenario, rating, issues):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    before = versions.fetch(ident, original)
    fake.responses["review_resume"] = lambda _: _result(rating)
    if not issues:
        fake.responses["verify_resume"] = {"issues": [], "opportunities": []}
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    finish()
    history = versions.history(ident, "resume")
    assert len(history) == 2 and history[0]["publication"] == "held"
    assert reviews.latest(history[0]["id"])["score"] == 35 + 15 * rating
    assert versions.approved_resume(ident)["id"] == original
    assert versions.disk(documents.get(ident, "resume")) == (before["docx"], before["pdf"])
    assert f"Kept #{original} current" in client.get(url).text
    client.post(f"{url}/status", data={"status": "Applied"})
    assert (Path(applications.get(ident)["folder"]) / "Sent/Resume.docx").read_bytes() == before["docx"]
    client.post(f"{url}/workflow/restore", data={"version": history[0]["id"]})
    assert versions.current(ident, "resume")["fingerprint"] == history[0]["fingerprint"]


def test_revision_with_failed_pdf_preserves_current_files(scenario, monkeypatch):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    before = versions.disk(documents.get(ident, "resume"))
    fake.responses["review_resume"] = lambda _: _result(4)
    fake.responses["verify_resume"] = {"issues": [], "opportunities": []}

    def fail(*args):
        raise RuntimeError("Conversion unavailable")

    monkeypatch.setattr(resume_doc, "to_pdf", fail)
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    finish()
    held = versions.history(ident, "resume")[0]
    assert held["publication"] == "held" and "PDF" in held["label"]
    assert "Conversion unavailable" in versions.fetch(ident, held["id"])["warnings"]
    assert versions.approved_resume(ident)["id"] == original
    assert versions.disk(documents.get(ident, "resume")) == before


def test_clean_improvement_requires_a_new_selection_each_round(scenario):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    fake.responses["review_resume"] = lambda _: _result(4)
    fake.responses["verify_resume"] = {"issues": [], "opportunities": ["Unselected change C"]}
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0", "rounds": "2"})
    finish()
    assert len(versions.history(ident, "resume")) == 2
    current = versions.current(ident, "resume")
    assert current["id"] != original and not current["approved_at"]
    assert versions.fetch(ident, original)["approved_at"]
    assert reviews.latest(current["id"])["score"] == 95
    assert "Revised Python" in versions.word_text(versions.disk(documents.get(ident, "resume"))[0])
    page = client.get(url).text
    assert "Unselected change A" in page and 'name="rounds"' not in page
    client.post(f"{url}/workflow/revise", data={"version": current["id"], "changes": "1"})
    finish()
    writers = [p for t,p,_ in fake.calls if t == "tailor_resume"]
    assert len(writers) == 3
    assert "Unselected change B" in writers[-1] and "Unselected change A" not in writers[-1]


@pytest.mark.parametrize("pause", [False, True])
def test_retry_pending_revision_after_review_failure(scenario, pause):
    from jobdesk.ai.engine import UsageLimitError
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    fake.responses["verify_resume"] = {"issues": [], "opportunities": []}
    fake.responses["review_resume"] = UsageLimitError("limit") if pause else lambda _: {**_result(4), "ratings": []}
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    tasks.run_pending_sync()
    task = tasks.latest_for("application", ident, "revise_resume")
    assert task["status"] == ("waiting" if pause else "error")
    assert versions.approved_resume(ident)["id"] == original
    pending = versions.history(ident, "resume")[0]
    assert pending["publication"] == "pending"
    assert sum(t == "review_resume" for t,_,_ in fake.calls) == (3 if pause else 4)
    fake.responses["review_resume"] = lambda _: _result(4)
    tasks.retry_now(task["id"])
    finish()
    assert tasks.get(task["id"])["status"] == "done"
    assert versions.current(ident, "resume")["id"] == pending["id"]
    assert sum(t == "tailor_resume" for t,_,_ in fake.calls) == 2
    assert len(versions.history(ident, "resume")) == 2


def test_user_edit_during_revision_review_wins(scenario):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)

    def user_edit(_):
        documents.save_resume_edits(ident, {"summary": "Keep this manual draft."})
        return _result(4)

    fake.responses["review_resume"] = user_edit
    fake.responses["verify_resume"] = {"issues": [], "opportunities": []}
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    tasks.run_pending_sync()
    assert "newer draft" in tasks.latest_for("application", ident, "revise_resume")["error"]
    assert documents.get(ident, "resume")["content_data"]["summary"] == "Keep this manual draft."


@pytest.mark.parametrize("malformed", ["missing", "duplicate", "gate"])
def test_match_rating_repair_once(scenario, malformed):
    _, ident, _, fake = scenario
    valid = {**MATCH, **ratings()}
    bad = deepcopy(valid)
    if malformed == "missing":
        bad["ratings"].pop()
    elif malformed == "duplicate":
        bad["ratings"].append(bad["ratings"][0])
    else:
        bad["eligibility"] = []
    answers = iter([bad, valid])
    fake.responses["match_job"] = lambda _: next(answers)
    job_id = applications.get(ident)["job_id"]
    jobs.reanalyze(job_id)
    finish()
    assert jobs.get(job_id)["match_data"]["score"] == 88
    assert "Correct these validation errors" in fake.calls[-1][1]
    assert tasks.latest_for("job", job_id)["cost_usd"] == pytest.approx(0.02)
    fake.responses["match_job"] = bad
    jobs.reanalyze(job_id)
    tasks.run_pending_sync()
    failed = tasks.latest_for("job", job_id)
    assert failed["status"] == "error" and failed["cost_usd"] == pytest.approx(0.02)
    assert jobs.get(job_id)["match_data"]["score"] == 88


def test_review_cache_and_repair(scenario, monkeypatch):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    answers = iter([{**_result(3), "eligibility": []}, _result(3)])
    fake.responses["review_resume"] = lambda _: next(answers)
    client.post(f"{url}/workflow/review", data={"version": original})
    finish()
    assert "Correct these validation errors" in fake.calls[-2][1]
    fake.responses["review_resume"] = lambda _: _result(3)

    def check(expected):
        start = len(fake.calls)
        client.post(f"{url}/workflow/review", data={"version": original})
        finish()
        assert [t for t,_,_ in fake.calls[start:]] == ["review_resume"] * expected + ["verify_resume"]

    check(1)
    db.set_setting("model", "other-model")
    check(2)
    db.set_setting("effort", "medium")
    check(2)
    monkeypatch.setattr(reviews, "RUBRIC_VERSION", "next")
    check(2)
    builder = prompts.review_resume
    monkeypatch.setattr(prompts, "review_resume", lambda job, text: builder(job, text) + " Updated instructions.")
    check(2)
    db.execute("UPDATE jobs SET description=description || ' More details.' WHERE id=?",
               (applications.get(ident)["job_id"],))
    check(2)
    path = Path(db.get_setting("base_resume_path"))
    base = Document(path)
    base.add_paragraph("New qualification")
    base.save(path)
    check(2)
    check(1)
