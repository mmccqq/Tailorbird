from __future__ import annotations

import html
import io
import os
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.shared import Cm, Pt
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from jobdesk import db, tasks
from jobdesk.ai import prompts, schemas
from jobdesk.main import app
from jobdesk.services import applications, documents, jobs, library, resume_doc, reviews, scoring, versions
from conftest import add_entry, add_two_entries, entry_form_data
from test_flow import JOB_LINK, JD, MATCH, RESUME, extract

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
    add_entry("work", "Software Engineer", organization="Acme Corp", location="Vancouver", dates="Jan 2020 - Dec 2022",
              summary="I shipped APIs used by 1M users.", skills="Python, Go", achievements=["Library-only detail"])
    add_entry("project", "Word Counter", organization="Personal Project", summary="I built a CLI.", skills="Python",
              link="https://example.org/code", public=True)
    add_entry("course", "Networking")
    aid = library.get_entry(1)["achievements_list"][0]["id"]
    source = {"entries": [1, 999], "achievements": [aid, "bogus"], "requirements": ["R1", "R7"]}
    fake.responses.update({
        "extract_job": {**extract(""), "requirements": REQ},
        "match_job": {**deepcopy(MATCH), **ratings(), "plan": [{**source, "section": "Work", "words": 50,
                     "strength": "Python services"}], "exclusion": "Less relevant"},
        "tailor_resume": {**RESUME, "citations": [{**source, "bullet": "Shipped APIs used by 1M users."}]},
        "cover_letter": {"greeting": "Hello,", "paragraphs": ["A useful example."], "closing": "Thanks,"},
        "review_resume": lambda _: {**ratings(), "dimensions": dimensions(schemas.RESUME_DIMENSIONS),
                                    "suggestions": [{"part": "General", "text": "Explain a decision"}]},
        "verify_resume": {"issues": [{"part": "Skills", "source": "Entry 1", "claim": "Unsupported", "problem": "Check",
                                      "correction": "Remove"}], "opportunities": [{"part": "Summary", "text": "Mention APIs"}]},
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


def export(client, url, *files, kind="resume"):
    for file in files:
        client.post(f"{url}/export", data={"kind": kind, "file": file})


def current_word(ident, kind="resume"):
    """The Word file of the current text, which is in the version history before any export."""
    return versions.fetch(ident, versions.current(ident, kind)["id"])["docx"]


def folder_files(ident):
    folder = Path(applications.get(ident)["folder"])
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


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
    parts = [("In your resume", "Unsupported"), ("Problem", "Check"), ("Suggested fix", "Remove"), ("Source", "Entry 1")]
    assert "".join(f"<dt>{label}</dt><dd>{text}</dd>" for label, text in parts) in c.get(f"{url}/resume").text
    report = reviews.latest(old)
    assert report["score"] == report["baseline"]["score"] == 80
    state = lambda: reviews.workspace(applications.get(ident), documents.get(ident, "resume"), None)["resume"]
    assert state()["inspection"]["terms"]["Python"] == ["Summary", "Skills", "Projects"] and "One page" not in state()["inspection"]["checks"]
    assert len([t for t, _, _ in fake.calls if t == "review_resume"]) == 2
    for task, text, _ in fake.calls:
        if task == "review_resume":
            assert "Library-only detail" not in text and "Python services" not in text
        if task == "verify_resume":
            assert "Library-only detail" in text
    page = c.get(f"{url}/resume").text
    assert "Your base resume<strong>80" in page and "This resume<strong>80" in page
    assert "Explain a decision" in page and "Unsupported" in page and "Export the PDF to check its pages" in page
    export(c, url, "pdf")  # the checks of the file need no new review
    assert state()["inspection"]["checks"]["One page"] == "Pass" and "Export the PDF to check its pages" not in c.get(f"{url}/resume").text
    assert reviews.latest(old)["review_id"] == report["review_id"] and not state()["stale"]
    c.post(f"{url}/workflow/revise", data={"version": old, "changes": "0", "rounds": "2"})
    finish()
    history = versions.history(ident, "resume")
    assert len(history) == 2
    latest = history[0]["id"]
    assert "Explain a decision" in [p for t,p,_ in fake.calls if t == "tailor_resume"][-1]
    assert not reviews.latest(latest)  # the user asks for the review
    c.post(f"{url}/workflow/review", data={"version": latest})
    finish()
    assert reviews.latest(latest)["score"] == 80
    assert "Scoring breakdown" in c.get(f"{url}/versions/{latest}?compare={old}").text
    assert c.get(f"{url}/versions/{old}?file=pdf").content.startswith(b"%PDF")
    assert c.get(f"/applications/999/versions/{old}").status_code == 404
    c.post(f"{url}/workflow/restore", data={"version": old})
    assert len(versions.history(ident, "resume")) == 3


def _with_course_and_link(scenario):
    """An application's resume with a coursework line and a project link. Returns a way to read it again."""
    c, ident, url, _ = scenario
    c.post(f"{url}/preferences", data={"section": "resume", "links": "on", "courses": "3"})
    c.post(f"{url}/resume/generate")
    finish()
    return lambda: documents.get(ident, "resume")


def _shown(doc):
    """The coursework line and the links of the Word file."""
    word = Document(io.BytesIO(current_word(doc["application_id"])))
    return ([p.text for p in word.paragraphs if p.text.startswith("Relevant coursework")],
            [link.url for p in word.paragraphs for link in p.hyperlinks])


@pytest.mark.parametrize("imported_again", [False, True])
def test_an_edit_of_an_old_resume_keeps_what_came_from_entries_that_are_gone(scenario, imported_again):
    fake = scenario[3]
    [cite] = fake.responses["tailor_resume"]["citations"]
    fake.responses["tailor_resume"]["citations"] = [cite, {**cite, "entries": [2], "achievements": []}]  # one bullet, two rows
    resume = _with_course_and_link(scenario)
    before = resume()["content_data"]
    assert _shown(resume()) == (["Relevant coursework: Networking"], ["https://example.org/code"]) and [c["entries"] for c in before["citations"]] == [[1], [2]]
    for ident in (1, 2, 3):
        library.delete_entry(ident)
    if imported_again:  # new numbers, and an import never writes a link
        add_entry("project", "Word Counter")
        add_entry("course", "Networking")
    documents.save_resume_edits(scenario[1], {"summary": "One new line."})
    after = resume()["content_data"]
    assert after["summary"] == "One new line." and _shown(resume()) == (["Relevant coursework: Networking"], ["https://example.org/code"])
    assert after["citations"] == before["citations"] and after["used_entry_ids"] == before["used_entry_ids"]


def test_saving_the_resume_as_the_page_shows_it_changes_nothing(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    before = documents.get(ident, "resume")["content_data"]
    c.post(f"{url}/resume/save", data=entry_form_data(c.get(f"{url}/resume").text, "resume-form"))
    after = documents.get(ident, "resume")
    assert after["content_data"] == before and before["skills"] == RESUME["skills"]
    assert "Python, Go" in versions.word_text(current_word(ident))


def test_an_edit_follows_the_library_for_entries_that_are_there(scenario):
    resume = _with_course_and_link(scenario)
    c, ident, url, _ = scenario
    db.execute("UPDATE library_entries SET fields = replace(fields, '\"public\": true', '\"public\": false') WHERE id = 2")
    c.post(f"{url}/preferences", data={"section": "resume", "links": "on"})  # the course isn't ticked any more
    documents.save_resume_edits(ident, {"summary": "One new line."})
    assert _shown(resume()) == ([], [])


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
    c.post(f"{url}/preferences", data={"section":"resume", "first":"education", "summary":"off",
                                      "links":"on", "courses":"3", "limit":"1"})
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "docx")
    path = Path(documents.get(ident, "resume")["docx_path"])
    text = resume_doc.docx_text(path)
    assert "Summary" not in text and text.index("Education") < text.index("Technical Skills")
    assert "Relevant coursework: Networking" in text
    assert any(link.url == "https://example.org/code" for p in Document(path).paragraphs for link in p.hyperlinks)
    version = versions.current(ident, "resume")
    versions.approve(ident, "resume", version["id"])
    edited = Document(path)
    edited.add_paragraph("Edited in Word")
    edited.save(path)
    assert "Save snapshot" in c.get(f"{url}/resume").text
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


def test_a_word_file_without_default_styles_still_gets_its_checks(env):
    doc = Document()
    doc.add_paragraph("Python services")
    for style in list(doc.styles):
        if style.name in ("Normal", "Default Paragraph Font"):
            style.delete()
    out = io.BytesIO()
    doc.save(out)
    result = reviews.inspect_files(out.getvalue(), None, ["Python"])
    assert result["checks"]["10 pt or larger"] == "Unavailable" and result["terms"] == {"Python": ["Contact"]}


def test_a_review_reads_the_text_in_word_tables(env):
    doc = Document()
    doc.add_paragraph("Education")
    doc.add_table(rows=1, cols=2).rows[0].cells[1].text = "BSc Computer Science"
    out = io.BytesIO()
    doc.save(out)
    assert versions.word_text(out.getvalue()) == "Education\nBSc Computer Science"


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
    assert result["text"] == "Visible in the PDF" and result["checks"]["Selectable PDF text"] == "Pass"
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


def _no_word(*args, **kwargs):
    raise RuntimeError("Conversion unavailable")


def test_only_an_export_makes_files_and_only_the_pdf_needs_word(scenario, monkeypatch):
    c, ident, url, _ = scenario
    with monkeypatch.context() as changes:
        changes.setattr(resume_doc, "to_pdf", _no_word)
        c.post(f"{url}/resume/generate")
        finish()
        c.post(f"{url}/resume/save", data={"summary": "Only text."})
        assert folder_files(ident) == [] and "Not exported yet" in c.get(url).text
        assert "<h3>Edit the text</h3>" in c.get(f"{url}/resume").text
        approved = versions.current(ident, "resume")["id"]
        c.post(f"{url}/workflow/approve", data={"version": approved})
        c.post(f"{url}/cover/generate")
        finish()
        c.post(f"{url}/cover/save", data={"body": "Only a letter."})
        assert folder_files(ident) == [] and documents.get(ident, "cover_letter")["content_data"]["paragraphs"] == ["Only a letter."]
        export(c, url, "docx")
        assert folder_files(ident) == ["Resume.docx"]
        export(c, url, "docx", kind="cover_letter")
    export(c, url, "pdf", kind="cover_letter")
    assert folder_files(ident) == ["Cover Letter.docx", "Cover Letter.pdf", "Resume.docx"]
    export(c, url, "pdf")
    assert versions.approved_resume(ident)["id"] == approved  # an export changes no text, so the approval stays
    assert versions.disk(documents.get(ident, "resume"))[0] == current_word(ident)
    assert "Not exported yet" not in c.get(url).text and "newer than" not in c.get(url).text


def test_a_failed_pdf_export_says_why_and_keeps_the_last_files(scenario, monkeypatch):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "docx", "pdf")
    c.post(f"{url}/resume/save", data={"summary": "A newer text."})
    before, version = versions.disk(documents.get(ident, "resume")), versions.current(ident, "resume")
    with monkeypatch.context() as changes:
        changes.setattr(resume_doc, "to_pdf", _no_word)
        export(c, url, "pdf")
    page = c.get(url).text
    assert "The PDF wasn't exported." in page and "Conversion unavailable" in page
    assert "Your text is newer than Resume.docx and Resume.pdf." in page
    assert versions.disk(documents.get(ident, "resume")) == before and versions.current(ident, "resume") == version
    export(c, url, "pdf")
    page = c.get(url).text
    assert "Conversion unavailable" not in page and "Your text is newer than Resume.docx." in page
    now = versions.current(ident, "resume")
    assert now["id"] == version["id"] and now["has_pdf"] and versions.disk(documents.get(ident, "resume"))[1] is not None


def test_a_text_saved_while_word_works_gets_no_old_pdf(scenario, monkeypatch):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    make = resume_doc.to_pdf

    def slow(docx, pdf, timeout=60):
        make(docx, pdf)
        documents.save_resume_edits(ident, {"summary": "Saved meanwhile."})

    monkeypatch.setattr(resume_doc, "to_pdf", slow)
    export(c, url, "pdf")
    assert folder_files(ident) == [] and "The text changed while Word made the PDF" in c.get(url).text
    assert documents.get(ident, "resume")["content_data"]["summary"] == "Saved meanwhile."


def _edit_in_word(ident, line):
    path = versions.paths(ident, "resume")[0]
    word = Document(path)
    word.add_paragraph(line)
    word.save(path)


def test_a_word_edit_of_the_current_text_is_what_gets_exported(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "docx", "pdf")
    _edit_in_word(ident, "Edited in Word")
    assert "You edited the exported file in Word." in c.get(f"{url}/resume").text
    page = c.get(url).text.replace("&#39;", "'")
    assert "Resume.pdf doesn't have your Word edit. Mark" in page  # the question before Applied
    assert "<strong>Resume.pdf doesn't have your Word edit.</strong>" in page and "newer than" not in page and "ok-text" not in page
    export(c, url, "pdf")
    assert "have your Word edit" not in c.get(url).text
    assert versions.current(ident, "resume")["label"] == "External edit"
    assert "Edited in Word" in versions.word_text(current_word(ident)) and "This version was edited in Word" in c.get(f"{url}/resume").text
    assert versions.disk(documents.get(ident, "resume"))[0] == current_word(ident)
    c.post(f"{url}/resume/save", data={"summary": "From the app."})
    export(c, url, "docx")
    assert "Edited in Word" not in versions.word_text(versions.disk(documents.get(ident, "resume"))[0])


def test_a_word_edit_of_an_older_export_is_kept_but_the_newer_text_stays(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "docx")
    c.post(f"{url}/resume/save", data={"summary": "A newer text."})
    newer = versions.current(ident, "resume")["id"]
    c.post(f"{url}/workflow/approve", data={"version": newer})
    _edit_in_word(ident, "Edited the old file")
    page = c.get(url).text
    assert "Resume.docx was edited in Word, but your text here is newer." in page and "Save snapshot" not in c.get(f"{url}/resume").text
    export(c, url, "docx")
    kept = versions.history(ident, "resume")[0]
    assert (kept["label"], kept["publication"]) == ("Word edit of an older export", "held")
    assert "Edited the old file" in versions.word_text(versions.fetch(ident, kept["id"])["docx"])
    assert versions.approved_resume(ident)["id"] == newer and "A newer text." in versions.word_text(current_word(ident))
    assert versions.disk(documents.get(ident, "resume"))[0] == current_word(ident)
    c.post(f"{url}/workflow/restore", data={"version": kept["id"]})
    assert "Edited the old file" in versions.word_text(current_word(ident))
    assert len(versions.history(ident, "resume")) == 4  # draft, manual edit, Word edit, restored


def test_the_resume_and_the_letter_number_their_own_versions(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    c.post(f"{url}/workflow/approve", data={"version": versions.current(ident, "resume")["id"]})
    c.post(f"{url}/cover/generate")
    finish()
    c.post(f"{url}/resume/save", data={"summary": "The second text."})
    second = versions.current(ident, "resume")["id"]
    letter = versions.current(ident, "cover_letter")["id"]
    assert (letter, second) == (2, 3)  # one table, so the ids go on
    c.post(f"{url}/workflow/restore", data={"version": second})
    assert [(v["number"], v["label"]) for v in versions.history(ident, "resume")] == [(3, "Restored #2"), (2, "Manual edit"), (1, "AI draft")]
    assert [v["number"] for v in versions.history(ident, "cover_letter")] == [1]
    page = c.get(f"{url}/resume").text
    assert f'versions/{second}?compare=1">#2 · Manual edit' in page and "#3 · Draft" in page and "#4" not in page
    opened = c.get(f"{url}/versions/{second}?compare=1")
    assert "<h1>Resume #2</h1>" in opened.text and "selected>#1 · AI draft" in opened.text
    assert "<h1>Cover letter #1</h1>" in c.get(f"{url}/versions/{letter}").text
    assert 'filename="Resume-2.docx"' in c.get(f"{url}/versions/{second}?file=docx").headers["content-disposition"]


def test_a_pdf_from_elsewhere_is_kept_when_the_app_exports_its_own(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "pdf")
    versions.paths(ident, "resume")[1].write_bytes(b"%PDF my own")
    assert "Resume.pdf was changed outside Tailorbird." in c.get(url).text
    export(c, url, "pdf")
    [mine] = [n for n in folder_files(ident) if n.startswith("Resume (replaced ")]
    assert (Path(applications.get(ident)["folder"]) / mine).read_bytes() == b"%PDF my own"
    assert "changed outside" not in c.get(url).text and len(versions.history(ident, "resume")) == 1


def test_an_old_pdf_without_a_saved_page_count_still_shows(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "pdf")
    db.execute("UPDATE documents SET page_count = NULL")
    page = c.get(url)
    assert page.status_code == 200 and "Open Resume.pdf" in page.text and "shorten with AI" not in page.text


def test_restoring_the_exported_version_makes_the_files_current_again(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "docx", "pdf")
    first = versions.current(ident, "resume")["id"]
    c.post(f"{url}/resume/save", data={"summary": "Another text."})
    assert "newer than" in c.get(url).text
    c.post(f"{url}/workflow/restore", data={"version": first})
    assert "newer than" not in c.get(url).text
    word = versions.paths(ident, "resume")[0]
    os.utime(word, (0, datetime(2025, 3, 4, 5, 6).timestamp()))
    page = c.get(url).text
    assert "exported Mar 4, 2025, 05:06" in page and f"exported {datetime.now():%b %-d}, " in page  # the year only for an older file
    word.unlink()  # the user moved the file: the text is still here
    assert c.get(url).status_code == 200
    export(c, url, "docx")
    assert versions.disk(documents.get(ident, "resume"))[0] == current_word(ident)


def test_applied_copies_what_was_exported_and_asks_first(scenario):
    c, ident, url, _ = scenario
    asked = lambda: c.get(url).text.partition('data-warn="')[2].partition('"')[0]
    assert asked() == ""  # no resume from Tailorbird: nothing to ask
    c.post(f"{url}/resume/generate")
    finish()
    c.post(f"{url}/workflow/approve", data={"version": versions.current(ident, "resume")["id"]})
    assert "The resume was never exported." in asked().replace("&#39;", "'") and "approved" not in asked()
    assert "nothing was copied" in c.post(f"{url}/status", data={"status": "Applied"}).text
    export(c, url, "pdf")
    assert asked() == ""
    sent = versions.disk(documents.get(ident, "resume"))[1]
    c.post(f"{url}/resume/save", data={"summary": "Changed after sending."})
    text = asked().replace("&#39;", "'")
    assert "Resume.pdf isn't an export of your latest text." in text and "The resume isn't approved" in text
    c.post(f"{url}/status", data={"status": "Saved"})
    assert "Copied to the &#39;Sent&#39; folder: Resume.pdf." in c.post(f"{url}/status", data={"status": "Applied"}).text
    folder = Path(applications.get(ident)["folder"]) / "Sent"
    assert [p.name for p in folder.iterdir()] == ["Resume.pdf"] and (folder / "Resume.pdf").read_bytes() == sent


def _two_pages(scenario, monkeypatch):
    c, ident, url, fake = scenario
    monkeypatch.setattr(resume_doc, "page_count", lambda path: 2)
    c.post(f"{url}/resume/generate")
    finish()
    assert "shorten with AI" not in c.get(url).text  # nobody knows the pages yet
    export(c, url, "pdf")
    assert "PDF has 2 pages." in c.get(url).text and "shorten with AI" in c.get(url).text
    return versions.current(ident, "resume")["id"]


def test_shorten_with_ai_is_one_run_after_a_click(scenario, monkeypatch):
    c, ident, url, fake = scenario
    def writer(text):
        if "Shorten it." in text:
            assert JD in text and "Python services" in text and "R1" in text and "renders to 2 pages" in text
            return {**RESUME, "summary": "Short.", "citations":[]}
        return {**RESUME, "citations":[{"bullet":"Built a CLI.", "entries":[2], "requirements":["R1"]}]}
    fake.responses["tailor_resume"] = writer
    runs = lambda: len([t for t,_,_ in fake.calls if t == "tailor_resume"])
    long = _two_pages(scenario, monkeypatch)
    assert runs() == 1  # neither writing nor exporting shortens by itself
    c.post(f"{url}/workflow/shorten", data={"version": long})
    assert "shorten with AI" not in c.get(url).text and "waiting to start" in c.get(url).text
    assert "waiting to start" in c.get(f"{url}/resume").text
    finish()
    assert runs() == 2
    doc, version = documents.get(ident, "resume"), versions.current(ident, "resume")
    assert "Check coverage after shortening: Python" in doc["notes"] and doc["content_data"]["summary"] == "Short."
    assert version["label"] == "Shortened with AI" and not version["has_pdf"] and versions.fetch(ident, long)["pdf"]
    page = c.get(url).text
    assert f"/versions/{version['id']}?compare={long}" in page and "shorten with AI" not in page
    assert "Your text is newer than Resume.pdf." in page
    assert "Export the PDF first" in c.post(f"{url}/workflow/shorten", data={"version": version["id"]}).text and runs() == 2


def test_shortening_never_replaces_a_newer_text_or_a_word_edit(scenario, monkeypatch):
    c, ident, url, fake = scenario
    long = _two_pages(scenario, monkeypatch)
    calls = len(fake.calls)
    c.post(f"{url}/workflow/shorten", data={"version": long})
    c.post(f"{url}/resume/save", data={"summary": "Keep my edits."})
    tasks.run_pending_sync()
    assert "The text changed" in tasks.latest_for("application", ident, "shorten_resume")["error"]
    assert len(fake.calls) == calls and documents.get(ident, "resume")["content_data"]["summary"] == "Keep my edits."
    export(c, url, "docx")
    _edit_in_word(ident, "Edited in Word")
    export(c, url, "pdf")
    page = c.get(url).text
    assert "Shorten the text in Word" in page and "shorten with AI" not in page
    r = c.post(f"{url}/workflow/shorten", data={"version": versions.current(ident, "resume")["id"]})
    assert "edited in Word. Shorten it there" in r.text and len(fake.calls) == calls


def test_a_shorten_task_stays_on_the_page_when_the_text_changes(scenario, monkeypatch):
    c, ident, url, fake = scenario
    long = _two_pages(scenario, monkeypatch)
    page = lambda: c.get(url).text
    c.post(f"{url}/workflow/shorten", data={"version": long})
    c.post(f"{url}/resume/save", data={"summary": "Saved while the AI waits."})
    assert "waiting to start" in page()
    tasks.run_pending_sync()
    assert "The text changed. Export the PDF first" in page()
    c.post(f"{url}/resume/save", data={"summary": "Saved after the user saw it."})
    db.execute("UPDATE versions SET created_at = '2999-01-01T00:00:00' WHERE id = ?", (versions.current(ident, "resume")["id"],))
    assert "The text changed" not in page()


def test_a_shorten_task_that_waited_works_on_the_text_of_now(scenario, monkeypatch):
    c, ident, url, fake = scenario
    long = _two_pages(scenario, monkeypatch)
    c.post(f"{url}/workflow/shorten", data={"version": long})
    c.post(f"{url}/resume/save", data={"summary": "The newer text."})
    export(c, url, "pdf")
    assert "PDF has 2 pages." not in c.get(url).text  # the task is on the page, and it is for this text too
    finish()
    assert "The newer text." in fake.calls[-1][1] and versions.current(ident, "resume")["label"] == "Shortened with AI"


def test_a_failed_shortening_goes_away_when_the_pdf_fits_on_a_page(scenario, monkeypatch):
    c, ident, url, fake = scenario
    long = _two_pages(scenario, monkeypatch)
    c.post(f"{url}/workflow/shorten", data={"version": long})

    def save_meanwhile(text):
        c.post(f"{url}/resume/save", data={"summary": "Saved while the AI works."})
        return RESUME
    fake.responses["tailor_resume"] = save_meanwhile
    tasks.run_pending_sync()
    assert "Your newer draft was kept." in c.get(url).text
    monkeypatch.setattr(resume_doc, "page_count", lambda path: 1)
    export(c, url, "pdf")
    assert "Your newer draft was kept." not in c.get(url).text
    assert "fits on one page" in c.post(f"{url}/workflow/shorten", data={"version": versions.current(ident, "resume")["id"]}).text


def test_shortening_keeps_the_coursework_and_link_of_entries_that_are_gone(scenario, monkeypatch):
    resume = _with_course_and_link(scenario)
    c, ident, url, _ = scenario
    monkeypatch.setattr(resume_doc, "page_count", lambda path: 2)
    export(c, url, "pdf")
    for entry in (2, 3):
        library.delete_entry(entry)
    c.post(f"{url}/workflow/shorten", data={"version": versions.current(ident, "resume")["id"]})
    finish()
    assert _shown(resume()) == (["Relevant coursework: Networking"], ["https://example.org/code"])


def test_upgrading_pre_review_tables(env):
    # Simulate the columns in a pre-upgrade database with saved user data.
    add_two_entries()
    job_id = jobs.create(JD, JOB_LINK)
    with db.tx() as conn:
        for table, columns in db.ADDITIONS.items():
            for column in columns:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.init_db()
    db.init_db()
    assert library.get_entry(1)["confirmed"] == 1 and jobs.get(job_id)["description"].startswith(JD[:40])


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
    export(client, url, "docx", "pdf")
    version = versions.current(ident, "resume")["id"]
    client.post(f"{url}/workflow/review", data={"version": version})
    finish()
    versions.approve(ident, "resume", version)
    fake.responses["tailor_resume"] = {**RESUME, "summary": "Revised Python and Go engineer."}
    return version


def _result(rating):
    return {**ratings(), "dimensions": {k: {"rating": rating, "reason": "Test"} for k in schemas.RESUME_DIMENSIONS},
            "suggestions": [{"part": "General", "text": "Unselected change A"}, {"part": "Summary", "text": "Unselected change B"}]}


def test_a_revision_becomes_the_draft_without_a_review(scenario):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    before = versions.fetch(ident, original)
    page = client.get(f"{url}/resume").text
    assert ">Revise with AI</button>" in page and "The AI revised" not in page and "Unsupported" in page
    assert page.index("Scoring breakdown") < page.index("Edit the text") < page.index("Optional improvements") < page.index("Unsupported")
    start = len(fake.calls)
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    finish()
    assert [kind for kind, _, _ in fake.calls[start:]] == ["tailor_resume"]
    new, old = versions.history(ident, "resume")
    assert (new["label"], new["publication"], new["approved_at"]) == ("Revised with AI", "published", None) and old["approved_at"]
    assert versions.current(ident, "resume")["id"] == new["id"] and "Revised Python" in versions.word_text(current_word(ident))
    page = client.get(f"{url}/resume").text
    assert "The AI revised your resume." in page and f"/versions/{new['id']}?compare={original}" in page and "click Review resume" in page
    assert "Unsupported" not in page and "Optional improvements" not in page  # they were about the old text
    assert "The AI revised your resume." in client.get(url).text
    client.post(f"{url}/workflow/review", data={"version": new["id"]})
    finish()
    page = client.get(f"{url}/resume").text
    assert "The AI revised your resume." in page and "click Review resume" not in page and "Unsupported" in page and "Optional improvements" in page
    assert versions.disk(documents.get(ident, "resume")) == (before["docx"], before["pdf"])
    client.post(f"{url}/status", data={"status": "Applied"})
    assert (Path(applications.get(ident)["folder"]) / "Sent/Resume.docx").read_bytes() == before["docx"]
    client.post(f"{url}/workflow/restore", data={"version": original})
    assert versions.current(ident, "resume")["fingerprint"] == before["fingerprint"]


def test_a_revision_needs_no_pdf_and_leaves_the_exported_files(scenario, monkeypatch):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    before = versions.disk(documents.get(ident, "resume"))
    monkeypatch.setattr(resume_doc, "to_pdf", _no_word)
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    finish()
    assert versions.current(ident, "resume")["id"] != original
    assert "Revised Python" in versions.word_text(current_word(ident))
    assert versions.disk(documents.get(ident, "resume")) == before
    assert "Your text is newer than Resume.docx and Resume.pdf." in client.get(url).text


def test_each_revision_needs_a_review_and_a_new_selection(scenario):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    fake.responses["review_resume"] = lambda _: _result(4)
    fake.responses["verify_resume"] = {"issues": [], "opportunities": [{"part": "Skills", "text": "Unselected change C"}]}
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0", "rounds": "2"})
    finish()
    assert len(versions.history(ident, "resume")) == 2
    current = versions.current(ident, "resume")
    assert current["id"] != original and not current["approved_at"]
    assert versions.fetch(ident, original)["approved_at"]
    assert "Revised Python" in versions.word_text(current_word(ident))
    client.post(f"{url}/workflow/revise", data={"version": current["id"], "changes": "1"})
    finish()
    assert versions.current(ident, "resume")["id"] == current["id"]  # nothing to choose from before its review
    client.post(f"{url}/workflow/review", data={"version": current["id"]})
    finish()
    assert reviews.latest(current["id"])["score"] == 95
    page = client.get(f"{url}/resume").text
    assert "Unselected change A" in page and 'name="rounds"' not in page
    client.post(f"{url}/workflow/revise", data={"version": current["id"], "changes": "1"})
    finish()
    writers = [p for t,p,_ in fake.calls if t == "tailor_resume"]
    assert len(writers) == 3
    assert "Unselected change B" in writers[-1] and "Unselected change A" not in writers[-1]


@pytest.mark.parametrize("pause", [False, True])
def test_a_failed_revision_keeps_the_resume_and_can_be_retried(scenario, pause):
    from jobdesk.ai.engine import UsageLimitError
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    good, fake.responses["tailor_resume"] = fake.responses["tailor_resume"], UsageLimitError("limit") if pause else RuntimeError("No answer")
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    tasks.run_pending_sync()
    task = tasks.latest_for("application", ident, "revise_resume")
    assert task["status"] == ("waiting" if pause else "error")
    assert versions.approved_resume(ident)["id"] == original and len(versions.history(ident, "resume")) == 1
    fake.responses["tailor_resume"] = good
    tasks.retry_now(task["id"])
    finish()
    assert tasks.get(task["id"])["status"] == "done"
    assert versions.current(ident, "resume")["label"] == "Revised with AI" and len(versions.history(ident, "resume")) == 2


def test_user_edit_during_a_revision_wins(scenario):
    client, ident, url, fake = scenario
    original = _prepare_revision(scenario)

    def user_edit(_):
        documents.save_resume_edits(ident, {"summary": "Keep this manual draft."})
        return RESUME

    fake.responses["tailor_resume"] = user_edit
    client.post(f"{url}/workflow/revise", data={"version": original, "changes": "0"})
    tasks.run_pending_sync()
    assert "Your newer draft was kept." in tasks.latest_for("application", ident, "revise_resume")["error"]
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


# ------------------------------------------------- the preview and the resume's own page


def _paper(page):
    """The text of the preview, without its tags."""
    return html.unescape(re.sub(r"<[^>]+>", "", page.partition('<article class="paper"')[2].partition("</article>")[0].partition(">")[2]))


def test_the_application_page_shows_the_preview_and_the_export_of_the_resume(scenario):
    c, ident, url, _ = scenario
    section = lambda: c.get(url).text.partition('id="resume"')[2].partition("</section>")[0]
    assert "No resume yet." in section() and "Generate with AI" in section() and f'href="{url}/resume">Details' in section()
    first = c.get(f"{url}/resume").text
    assert "Generate with AI" in first and "<details open><summary>Resume format" in first and "Edit the text" not in first
    c.post(f"{url}/resume/generate")
    assert "waiting to start" in section() and "waiting to start" in c.get(f"{url}/resume").text
    finish()
    assert "Built a CLI." in _paper(section()) and "Export PDF" in section() and "AI notes" not in section()
    page = c.get(f"{url}/resume").text
    assert _paper(page) == _paper(section())
    for part in ("Regenerate with AI", "Resume format and coursework", "AI notes", "Job keywords", "Edit the text",
                 "Review resume", "Approve resume", "Version history"):
        assert part in page and part not in section()
    assert "Export PDF" not in page
    c.post(f"{url}/resume/save", data={"summary": "Saves <b> & **keeps** it."})
    assert "Saves <b> & keeps it." in _paper(section()) and '<span class="p-bold">keeps</span>' in section()
    assert c.get("/applications/999/resume").status_code == 404


def test_the_resume_page_says_which_entries_are_chosen_for_the_job(scenario):
    c, ident, url, _ = scenario
    page = lambda: c.get(f"{url}/resume").text
    job = applications.get(ident)["job_id"]
    assert "Entries chosen for this job</summary>" in page() and "Entries chosen for this job · 1 strength<" in c.get(f"/jobs/{job}").text
    add_entry("project", "A newer project")
    assert "Your library or this posting changed." in page() and "Entries chosen for this job</summary>" not in page()
    db.execute("UPDATE jobs SET match = ''")
    assert "No entries are chosen for this job yet." in page() and "posting changed" not in page()


def test_a_working_review_is_on_the_line_of_its_button(scenario):
    c, ident, url, fake = scenario
    c.post(f"{url}/resume/generate")
    finish()
    part = lambda: c.get(f"{url}/resume").text.partition('data-live="resume"')[2]
    line = lambda: part().partition('class="actions"')[2].partition("</div>")[0]
    c.post(f"{url}/workflow/review", data={"version": versions.current(ident, "resume")["id"]})
    assert "Waiting to start" in line() and '<button class="btn small" disabled>Review resume' in line() and 'class="task ' not in part()
    fake.responses["review_resume"] = lambda _: {}
    tasks.run_pending_sync()
    assert "data-text" not in line() and "disabled" not in line() and "Review resume</strong>" in part() and "Try again now" in part()


def typed(c, url, **changed):
    """What the browser sends when the user changes the text and clicks Save."""
    return entry_form_data(c.get(f"{url}/resume").text, "resume-form") | changed


def slots(page):
    """The points of a review on the resume's page: for each place its text, without tags."""
    out = {}
    for part in page.split('<div data-slot="')[1:]:
        name, _, rest = part.partition('">')
        text = re.split(r"<label>|<h3>|<p class=\"muted small\">|<label class=\"check small\">|</fieldset>|<small class=\"muted\">|</form>|</section>", rest)[0]
        out[name] = " ".join(html.unescape(re.sub(r"<[^>]*>", " ", text)).split())
    return out


def test_each_point_of_a_review_is_beside_the_text_it_is_about(scenario):
    c, ident, url, fake = scenario
    tip = lambda part, text: {"part": part, "text": text}
    issue = lambda part, claim: {"part": part, "claim": claim, "problem": "Not there", "correction": "Correct it", "source": "Entry 1"}
    fake.responses["review_resume"] = lambda _: {**_result(3), "suggestions": [tip("General", "Tip one"), tip("Projects", "Tip two"), tip("acme corp", "Tip three")]}
    fake.responses["verify_resume"] = {"issues": [issue("Skills", "Claim one"), issue("Word Counter", "Claim two"), issue("Education", "Claim three"),
                                                  issue("Moon Base", "Claim four")], "opportunities": [tip("Summary", "Tip four"), tip("Education", "Tip five")]}
    original = _prepare_revision(scenario)
    page = c.get(f"{url}/resume").text
    found = {name: re.findall(r"(?:Claim|Tip) \w+", text) for name, text in slots(page).items()}
    assert found == {"general": ["Claim three", "Claim four", "Tip one", "Tip five"], "summary": ["Tip four"], "skills": ["Claim one"],
                     "projects": ["Tip two"], "projects-0": ["Claim two"], "experience": [], "experience-0": ["Tip three"], "revise": [], "revise-state": []}
    # Education comes from the base resume: the AI can't change it, so there is nothing to tick.
    assert page.count("The AI can't change Education.") == 2 and page.count('name="changes"') == 7 and page.count("checked>Apply this fix") == 3
    assert slots(page)["revise"] == "Revise with AI 3 items ticked" and page.count(">Discard</button>") == 9
    assert "Claim" not in page.partition('data-live="resume"')[2].partition("Edit the text")[0]  # only once, beside the text
    assert "<details><summary>Evidence by requirement" in page
    c.post(f"{url}/workflow/revise", data={"version": original, "changes": ["2", "5"]})
    finish()
    sent = [p for t, p, _ in fake.calls if t == "tailor_resume"][-1]
    assert '{"part": "acme corp", "text": "Tip three"}, {"part": "Skills", "claim": "Claim one", "correction": "Correct it"}' in sent


def test_where_a_point_goes():
    content = {"projects": [{"name": "Trail **Finder**"}, {"name": "Study Planner"}],
               "experience": [{"title": "Teaching Assistant", "company": "Example College"}, {"title": "Teaching Assistant", "company": "Example University"}]}
    for part, where in {"General": "", "SKILLS": "skills", "Technical Skills": "skills", "Projects": "projects", "Trail Finder (project)": "projects-0",
                        "Trail Finder and Study Planner": "projects", "Example University": "experience-1", "Teaching Assistant, Example College": "experience-0",
                        "Teaching Assistant": "experience", "Trail Finder, Example College": "", "Moon Base": "", "": ""}.items():
        assert reviews.place(part, content) == where, part
    assert reviews.place("Trail Finder", {}) == ""


def test_a_discarded_point_is_gone_for_this_review_only(scenario):
    c, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    review = reviews.latest(original)["review_id"]
    page = lambda: c.get(f"{url}/resume").text
    discard = lambda n, review: c.post(f"{url}/workflow/discard", data={"review_id": review, "point": n})
    assert "Unsupported" in page() and "Explain a decision" in page() and "1 item ticked" in page()
    calls = len(fake.calls)
    assert "Unsupported" not in discard(2, review).text and "Explain a decision" not in discard(0, review).text
    assert len(fake.calls) == calls and reviews.latest(original)["score"] == 80 and versions.fetch(ident, original)["approved_at"]
    assert "Mention APIs" in page() and "0 items ticked" in page() and "flagged no discrepancies" not in page()
    assert "Unsupported" not in c.get(f"{url}/versions/{original}").text
    c.post(f"{url}/resume/save", data=typed(c, url, summary="Typed by hand."))
    assert "Unsupported" not in page() and "Mention APIs" in page()  # also after an edit
    current = versions.current(ident, "resume")["id"]
    c.post(f"{url}/workflow/revise", data={"version": current, "review_id": review, "changes": ["0", "2"]})
    assert not tasks.latest_for("application", ident, "revise_resume")  # nothing left that was ticked
    c.post(f"{url}/workflow/review", data={"version": current})
    finish()
    assert "Unsupported" in page() and "Explain a decision" in page()
    assert "Unsupported" not in "".join(p for t, p, _ in fake.calls[calls:] if t in ("review_resume", "verify_resume"))
    assert "There is a newer review." in discard(1, review).text and "Mention APIs" in page()


def test_the_points_stay_after_the_user_edits_the_text(scenario):
    c, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    page = lambda: c.get(f"{url}/resume").text
    assert "You changed the text after this review." not in page()
    for text in ("First edit.", "Second edit."):
        c.post(f"{url}/resume/save", data=typed(c, url, summary=text))
    assert "You changed the text after this review." in page() and "This resume<strong>80" in page()
    assert "Unsupported" in slots(page())["skills"] and "0 items ticked" in page() and "checked>Apply" not in page()
    current = versions.current(ident, "resume")
    assert current["id"] != original and not current["approved_at"]
    c.post(f"{url}/workflow/revise", data={"version": current["id"], "review_id": reviews.latest(original)["review_id"], "changes": "2"})
    finish()
    sent = [p for t, p, _ in fake.calls if t == "tailor_resume"][-1]
    assert "Second edit." in sent and '"claim": "Unsupported"' in sent
    assert "Unsupported" not in page() and "You changed the text" not in page()  # the AI's text needs a new review
    c.post(f"{url}/resume/save", data=typed(c, url, summary="Third edit."))
    assert "Unsupported" not in page()


def test_a_note_for_the_ai_goes_into_the_revision(scenario):
    c, ident, url, fake = scenario
    c.post(f"{url}/resume/generate")
    finish()
    page = lambda: c.get(f"{url}/resume").text
    revise = lambda **data: c.post(f"{url}/workflow/revise", data={"version": versions.current(ident, "resume")["id"], **data})
    sent = lambda: [p for t, p, _ in fake.calls if t == "tailor_resume"][-1]
    assert "Your note for the AI" in page() and 'form="revise" disabled>Revise with AI' in page() and "ticked</span>" not in page()
    start = len(fake.calls)
    assert "Tick at least one point, or write a note for the AI." in revise(note="  ").text
    assert 'data-last="" data-sent=""' in page() and len(fake.calls) == start
    fake.responses["tailor_resume"] = {**RESUME, "summary": "Revised Python and Go engineer."}
    revise(note="Shorter bullets.\r\nLess <b>bold</b>.")  # a note alone needs no review
    finish()
    assert [t for t, _, _ in fake.calls[start:]] == ["tailor_resume"]
    assert '"changes": [{"user_note": "Shorter bullets.\\nLess <b>bold</b>."}]' in sent() and "Revised Python" in versions.word_text(current_word(ident))
    task = tasks.latest_for("application", ident, "revise_resume")
    assert f'data-last="{task["id"]}" data-sent="Shorter bullets.\nLess &lt;b&gt;bold&lt;/b&gt;."' in page()  # so the browser forgets it
    c.post(f"{url}/workflow/review", data={"version": versions.current(ident, "resume")["id"]})
    finish()
    review = reviews.shown(ident)[0]["review_id"]
    assert "1 item ticked" in page()
    revise(note="And my own idea.", changes="2", review_id=review)
    finish()
    assert '"changes": [{"part": "Skills", "claim": "Unsupported", "correction": "Remove"}, {"user_note": "And my own idea."}]' in sent()


def test_a_note_works_when_the_review_is_out_of_date_and_survives_a_failure(scenario):
    c, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    review = reviews.latest(original)["review_id"]
    db.set_setting("effort", "low")
    good, fake.responses["tailor_resume"] = fake.responses["tailor_resume"], RuntimeError("Claude Code didn't answer.")
    c.post(f"{url}/workflow/revise", data={"version": original, "review_id": review, "note": "My own idea."})
    tasks.run_pending_sync()
    page = c.get(f"{url}/resume").text
    task = tasks.latest_for("application", ident, "revise_resume")
    assert task["status"] == "error" and "answer." in page and 'data-last="" data-sent=""' in page  # so the browser keeps the note
    fake.responses["tailor_resume"] = good
    c.post(f"/tasks/{task['id']}/retry")
    finish()
    assert '{"user_note": "My own idea."}' in [p for t, p, _ in fake.calls if t == "tailor_resume"][-1]
    assert versions.current(ident, "resume")["label"] == versions.REVISED


def test_a_review_from_before_the_parts_shows_its_points_above_the_text(scenario):
    c, ident, url, fake = scenario
    original = _prepare_revision(scenario)
    report = reviews.latest(original)
    ident_ = report.pop("review_id")
    report["suggestions"] = ["Explain a decision"]
    report["verification"]["opportunities"] = ["Mention APIs"]
    del report["verification"]["issues"][0]["part"]
    db.execute("UPDATE reviews SET report=? WHERE id=?", (db.dumps(report), ident_))
    page = lambda: c.get(f"{url}/resume").text
    assert all(text in slots(page())["general"] for text in ("Explain a decision", "Mention APIs", "Unsupported")) and "1 item ticked" in page()
    db.set_setting("effort", "low")  # out of date: still there to read, with nothing to tick
    assert "Refresh the review" in page() and "Unsupported" in slots(page())["general"] and 'name="changes"' not in page() and 'form="revise" disabled>Revise with AI' in page()
    assert "Discard" in slots(page())["general"]


def test_each_fix_is_shown_once_with_its_checkbox_in_its_box(scenario):
    c, ident, url, fake = scenario
    aid = library.get_entry(1)["achievements_list"][0]["id"]
    issue = {"part": "Skills", "claim": "Unsupported", "problem": f"Not in (Entry 1, {aid})", "correction": f"Remove the claim ({aid})", "source": "Entry 1"}
    fake.responses["verify_resume"] = {"issues": [issue, {**issue, "correction": "2023 - 2025"}],
                                       "opportunities": [{"part": "General", "text": f"Work (entry 1 achievement {aid}): Mention APIs"}]}
    original = _prepare_revision(scenario)
    page = c.get(f"{url}/resume").text
    boxes = page.split('<div class="callout warn" data-point>')[1:]
    assert [f'name="changes" value="{n}" form="revise" checked>Apply this fix' in box for n, box in zip((2, 3), boxes, strict=True)] == [True, True]
    assert "Not in (Entry 1, achievement 1)" in boxes[0] and "Remove the claim (Entry 1, achievement 1)" in boxes[0]
    edits = page.partition("Optional improvements")[2].partition("<form")[0]
    assert 'value="0" form="revise">Explain a decision' in edits and 'value="1" form="revise">Work (Entry 1, achievement 1): Mention APIs' in edits
    assert "2023 - 2025" not in edits and "checked" not in edits
    old = c.get(f"{url}/versions/{original}").text
    assert aid not in page + old and "Entry 1, achievement 1" in old and "Apply this fix" not in old
    two = add_entry("project", "Tide Clock", achievements=["Built a clock", "Measured the tide"])
    names = library.achievement_names()  # the same numbers as on the entry's page
    assert [names[a["id"]] for a in library.get_entry(two)["achievements_list"]] == [f"Entry {two}, achievement 1", f"Entry {two}, achievement 2"]
    assert "Measured the tide" in c.get(f"/library/entries/{two}").text.partition("<h4>Achievement 2</h4>")[2]
    library.delete_entry(two)  # so the review is up to date again
    c.post(f"{url}/workflow/revise", data={"version": original, "changes": ["0", "3"]})
    chosen = db.loads(tasks.latest_for("application", ident, "revise_resume")["options"], {})["chosen"]
    assert chosen == [{"part": "General", "text": "Explain a decision"}, {"part": "Skills", "claim": "Unsupported", "correction": "2023 - 2025"}]


def test_a_review_with_only_other_edits_ticks_nothing(scenario):
    c, _, url, fake = scenario
    fake.responses["verify_resume"] = {"issues": [], "opportunities": [{"part": "Experience", "text": "Mention APIs"}]}
    _prepare_revision(scenario)
    page = c.get(f"{url}/resume").text
    assert "Mention APIs" in slots(page)["experience"] and " checked" not in page.partition("Edit the text")[2]
    assert "0 items ticked" in page and "flagged no discrepancies" in page and re.search(r'form="revise" disabled>Revise with AI', page)


def test_only_the_resume_page_tucks_the_menu_away(scenario):
    c, _, url, _ = scenario
    page = c.get(f"{url}/resume").text
    assert 'popovertarget="menu"' in page and re.search(r'<aside class="sidebar" id="menu" popover', page)
    assert "popover" not in c.get(url).text
    assert '<main class="wide stay">' in page and '<main class="stay">' in c.get(url).text  # app.js keeps the place after a click


def test_every_resume_button_comes_back_to_its_page(scenario, monkeypatch):
    c, ident, url, _ = scenario
    opened = []
    monkeypatch.setattr("jobdesk.main.subprocess.run", lambda cmd, **kwargs: opened.append(cmd))
    def place(path, **data):
        return re.sub(r"\?[^#]*", "", c.post(f"{url}/{path}", data=data, follow_redirects=False).headers["location"])
    assert place("resume/generate") == f"{url}/resume"
    finish()
    version = versions.current(ident, "resume")["id"]
    for path, data in (("export", {"file": "docx"}), ("export", {"file": "pdf"}), ("open", {"name": "Resume.docx", "back": "resume"}),
                       ("workflow/shorten", {"version": version}), ("workflow/shorten", {"version": 999})):
        assert place(path, **data) == f"{url}#resume", path
    for path, data in (("preferences", {"section": "resume"}), ("workflow/review", {"version": version}),
                       ("workflow/approve", {"version": version}), ("workflow/approve", {"version": 999}),
                       ("workflow/restore", {"version": version}), ("workflow/capture", {}), ("resume/save", {"summary": "New."})):
        assert place(path, **data) == f"{url}/resume", path
    assert 'name="back" value="resume"' in c.get(url).text
    folder = Path(applications.get(ident)["folder"]).resolve()
    assert place("open", name="Resume.pdf", back="resume", reveal="yes") == f"{url}#resume"
    assert place("open", name="Resume.docx", back="cover_letter", reveal="yes") == f"{url}#cover"
    assert opened == [["open", "-a", "Microsoft Word", str(folder / "Resume.docx")], ["open", "-R", str(folder / "Resume.pdf")],
                      ["open", "-R", str(folder / "Resume.docx")]]
    assert place("open", name="Resume.docx") == f"{url}#files" and place("cover/generate") == f"{url}#cover"
    assert place("workflow/capture", kind="cover_letter") == f"{url}#cover" == place("preferences", section="cover")
    assert f'href="{url}/resume">← Resume' in c.get(f"{url}/versions/{version}").text


def test_the_preview_shows_a_word_edit_before_it_is_saved(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    export(c, url, "docx")
    _edit_in_word(ident, "Edited in Word")
    assert "Edited in Word" in _paper(c.get(url).text) and len(versions.history(ident, "resume")) == 1


def test_a_word_file_that_cannot_be_read_leaves_the_page_usable(scenario):
    c, ident, url, _ = scenario
    c.post(f"{url}/resume/generate")
    finish()
    db.execute("UPDATE versions SET docx = ?", (b"not a Word file",))
    for path in (url, f"{url}/resume"):
        page = c.get(path)
        assert page.status_code == 200 and "The preview can" in page.text and "read this resume" in page.text
    c.post(f"{url}/resume/save", data={"summary": "Works again."})
    assert "Works again." in _paper(c.get(url).text)


def test_the_preview_has_all_text_of_a_word_file():
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Alex Example"
    doc.add_paragraph().add_run("Experience").bold = True
    row = doc.add_paragraph()
    row.paragraph_format.tab_stops.add_tab_stop(Cm(5), WD_TAB_ALIGNMENT.LEFT)
    row.paragraph_format.tab_stops.add_tab_stop(Cm(15), WD_TAB_ALIGNMENT.RIGHT)
    row.add_run("Engineer").italic = True
    row.add_run("\tAcme\t2026")
    doc.add_paragraph("Built it", style="List Bullet")
    doc.add_paragraph("Tested it", style="List Bullet")
    big = doc.add_paragraph()
    big.alignment = WD_ALIGN_PARAGRAPH.CENTER
    big.add_run("Large").font.size = Pt(22)
    doc.add_table(rows=1, cols=2).rows[0].cells[1].text = "BSc in a table"
    out = io.BytesIO()
    doc.save(out)
    name, heading, line, bullets, large, table = resume_doc.preview(out.getvalue())
    text = lambda block: [[part["text"] for part in column["parts"]] for column in block["columns"]]
    assert text(name) == [["Alex Example"]] and heading["kind"] == "heading" and heading["columns"][0]["parts"][0]["bold"]
    assert text(line) == [["Engineer"], ["Acme"], ["2026"]] and line["columns"][0]["parts"][0]["italic"]
    assert [(column["right"], column["wide"] > 0) for column in line["columns"]] == [(False, True), (False, False), (True, False)]
    assert [text(item) for item in bullets["items"]] == [[["Built it"]], [["Tested it"]]]
    assert large["center"] and large["columns"][0]["parts"][0]["size"] == 2 and text(table) == [["BSc in a table"]]
