from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jobdesk import db, tasks
from jobdesk.main import app, templates
from conftest import add_two_entries

JD = """Huawei Canada has an immediate Co-op opening for an Engineer.
About the job: build AI infrastructure. Requirements: Experience in building large scale distributed systems.
Work experience in Kubernetes, Python, Go. Bachelors or Master degree in Computer Science."""

def extract(prompt: str) -> dict:
    return {
        "company": "Huawei Canada", "title": "Co-op Engineer", "location": "Vancouver", "job_type": "co-op",
        "posting_date": {"date": None, "evidence": "not stated"}, "deadline": {"date": None, "evidence": "not stated"},
        "keywords": ["distributed systems", "Kubernetes", "Python", "Go"],
    }


JOB_LINK = "https://www.linkedin.com/jobs/view/4123/"

MATCH = {
    "score": 58, "summary": ["Partial fit for the role.", "Main gap: Kubernetes."], "met": [{"requirement": "Python", "evidence": "Entry 1"}],
    "partial": [{"requirement": "distributed systems", "gap": "small scale"}],
    "missing": [{"requirement": "Kubernetes", "importance": "required", "how_to_address": "course"}],
    "deal_breakers": [], "recommendation": "apply_after_tailoring", "relevant_entry_ids": [1, 999],
}

RESUME = {
    "summary": "Engineer building **distributed systems** in Python and Go.",
    "skills": [{"category": "Backend", "items": "Python, Go"}, {"category": "Cloud", "items": "Kubernetes"}],
    "projects": [{"name": "Word Counter", "role": "Developer | Personal Project", "tech": "Python", "bullets": ["Built a **CLI**."]}],
    "experience": [{"title": "Software Engineer", "company": "Acme Corp", "location": "Vancouver", "dates": "Jan 2020 - Dec 2022",
                    "bullets": ["Shipped **APIs** used by 1M users."]}],
    "used_entry_ids": [1, 2], "notes": "No Kubernetes experience in the library.",
}


@pytest.fixture()
def client(env):
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        yield c


def test_full_flow(env, client):
    fake = env["fake"]
    fake.responses.update(
        {
            "extract_job": extract,
            "match_job": MATCH,
            "tailor_resume": RESUME,
            "cover_letter": {"greeting": "Dear Hiring Manager,", "paragraphs": ["I want this co-op.", "I built APIs."], "closing": "Sincerely,"},
            "suggest_questions": {"questions": [{"question": "Tell me about a hard bug.", "kind": "behavioral", "why": "common"}]},
            "draft_answer": {"answer": "Situation… Result…", "used_entry_ids": [1], "notes": ""},
            "profile_summary": {"summary": "Backend engineer.", "gaps": ["More numbers"]},
        }
    )

    # Library: two entries, not confirmed yet.
    add_two_entries(confirmed=False)

    # The job link is required.
    r = client.post("/jobs", data={"description": JD, "url": "", "source": "LinkedIn"})
    assert "Add the job link" in r.text

    # Matching refuses to run without confirmed entries.
    r = client.post("/jobs", data={"description": JD, "url": JOB_LINK, "source": ""}, follow_redirects=False)
    job_url = r.headers["location"]
    tasks.run_pending_sync()
    page = client.get(job_url).text
    assert "Check the details" in page and "Huawei Canada" in page and "not stated" in page

    # The posting date and link are required; the deadline isn't.
    r = client.post(f"{job_url}/review", data={"company": "Huawei Canada", "title": "Co-op Engineer", "source": "LinkedIn"})
    assert "Posting date is required" in r.text and "Job link is required" in r.text
    assert "deadline" not in r.text.split("Check the details")[0].lower()

    form = {"company": "Huawei Canada", "title": "Co-op Engineer", "location": "Vancouver", "job_type": "co-op",
            "source": "LinkedIn", "posting_date": db.today(), "deadline": "", "url": JOB_LINK}
    client.post(f"{job_url}/review", data=form)
    tasks.run_pending_sync()
    job_id = int(job_url.rsplit("/", 1)[1])
    assert "no confirmed entries" in tasks.latest_for("job", job_id)["error"]

    for ident in (1, 2):
        client.post(f"/library/entries/{ident}/confirm", data={"value": "1"})
    client.post(f"{job_url}/reanalyze")
    tasks.run_pending_sync()
    page = client.get(job_url).text
    assert "Apply after tailoring" in page and "Go ahead: add to tracker" in page
    assert "Entry 1" in page or "#1" in page
    assert "<li>Main gap: Kubernetes.</li>" in page  # the summary is shown as bullet points

    # Edit details from the match analysis: Cancel goes back, and Save keeps the analysis.
    page = client.get(f"{job_url}?edit=1").text
    assert "Edit the details" in page and f'href="{job_url}">Cancel' in page and "Save and analyze again" in page
    matches_before = len([c for c in fake.calls if c[0] == "match_job"])
    r = client.post(f"{job_url}/review", data={**form, "location": "Burnaby", "deadline": "2026-12-15", "analyze": "0"})
    assert "The match analysis is unchanged" in r.text and "Go ahead: add to tracker" in r.text
    tasks.run_pending_sync()
    assert len([c for c in fake.calls if c[0] == "match_job"]) == matches_before
    job_id = int(job_url.rsplit("/", 1)[1])
    assert db.one("SELECT location, deadline, stage FROM jobs WHERE id = ?", (job_id,)) == {
        "location": "Burnaby", "deadline": "2026-12-15", "stage": "analyzed"}
    # A form with problems saves nothing and shows what was typed.
    r = client.post(f"{job_url}/review", data={**form, "location": "Typed here", "url": "", "analyze": "0"})
    assert "Job link is required" in r.text and 'value="Typed here"' in r.text
    assert db.one("SELECT location FROM jobs WHERE id = ?", (job_id,))["location"] == "Burnaby"

    # Duplicate check: the same job pasted again is flagged.
    r = client.post("/jobs", data={"description": JD, "url": JOB_LINK + "?trk=feed", "source": "LinkedIn"}, follow_redirects=False)
    tasks.run_pending_sync()
    assert "may already be saved" in client.get(r.headers["location"]).text

    # Go ahead → tracker.
    r = client.post(f"{job_url}/track", follow_redirects=False)
    app_url = r.headers["location"].split("?")[0]
    app_id = int(app_url.rsplit("/", 1)[1])
    assert "Co-op Engineer" in client.get("/tracker").text

    # Tailored resume: the text, then Word + PDF in the application's folder on export, keyword report, fact warnings.
    client.post(f"{app_url}/resume/generate")
    tasks.run_pending_sync()
    for file in ("docx", "pdf"):
        client.post(f"{app_url}/export", data={"kind": "resume", "file": file})
    page = client.get(app_url).text
    assert "1 page" in page and "Open Resume.pdf" in page
    page = client.get(f"{app_url}/resume").text
    assert "Kubernetes" in page  # appears in found keywords
    warnings = db.loads(db.one("SELECT warnings FROM documents WHERE application_id = ? AND kind = 'resume'", (app_id,))["warnings"], [])
    assert 'Skill "Kubernetes" was not found in the library.' in warnings
    assert "Check before sending" in page
    folder = Path(db.one("SELECT folder FROM applications WHERE id = ?", (app_id,))["folder"])
    assert (folder / "Resume.docx").is_file() and (folder / "Resume.pdf").is_file()
    assert "Engineer building distributed systems" in "\n".join(
        p.text for p in __import__("docx").Document(str(folder / "Resume.docx")).paragraphs
    )
    tailor_prompt = next(p for t, p, _ in fake.calls if t == "tailor_resume")
    assert "words in total" in tailor_prompt and "Kubernetes" in tailor_prompt

    # Editing without AI.
    edit = {"summary": "Edited summary.", "skills": "Backend: Python, Go", "proj-0-name": "Word Counter", "proj-0-role": "",
            "proj-0-tech": "Python", "proj-0-bullets": "Built a CLI.", "exp-0-title": "Software Engineer", "exp-0-company": "Acme Corp",
            "exp-0-location": "Vancouver", "exp-0-dates": "Jan 2020 - Dec 2022", "exp-0-bullets": "Shipped APIs.\nMentored interns."}
    client.post(f"{app_url}/resume/save", data=edit)
    saved = db.loads(db.one("SELECT content FROM documents WHERE application_id = ? AND kind = 'resume'", (app_id,))["content"], {})
    assert saved["summary"] == "Edited summary." and saved["experience"][0]["bullets"] == ["Shipped APIs.", "Mentored interns."]

    # The letter must use the approved edited version.
    assert "Approve the current resume" in client.post(f"{app_url}/cover/generate").text
    assert tasks.latest_for("application", app_id, "cover_letter") is None
    version = db.one("SELECT MAX(id) AS id FROM versions WHERE application_id=?", (app_id,))
    client.post(f"{app_url}/workflow/approve", data={"version": version["id"]})
    # Cover letter.
    client.post(f"{app_url}/cover/generate")
    tasks.run_pending_sync()
    client.post(f"{app_url}/export", data={"kind": "cover_letter", "file": "docx"})
    assert (folder / "Cover Letter.docx").is_file()
    assert "Edited summary." in next(p for t, p, _ in fake.calls if t == "cover_letter")
    assert "I want this co-op." in client.get(app_url).text

    # Interview: suggested questions, AI draft, manual question.
    client.post(f"{app_url}/questions/suggest")
    tasks.run_pending_sync()
    q = db.one("SELECT * FROM interview_questions WHERE application_id = ?", (app_id,))
    assert q["question"] == "Tell me about a hard bug."
    client.post(f"/questions/{q['id']}/draft")
    tasks.run_pending_sync()
    assert db.one("SELECT answer FROM interview_questions WHERE id = ?", (q["id"],))["answer"].startswith("Situation")
    client.post(f"{app_url}/links", data={"url": "https://www.interndb.io/reviews", "title": "InternDB", "notes": "2 rounds"})
    client.post(f"{app_url}/rounds", data={"name": "Phone screen", "date": "2026-12-01", "notes": "Asked about Go."})
    page = client.get(app_url).text
    assert "InternDB" in page and "Phone screen" in page

    # Status → Applied: applied date set, history kept, sent files copied.
    client.post(f"{app_url}/status", data={"status": "Applied"})
    row = db.one("SELECT * FROM applications WHERE id = ?", (app_id,))
    assert row["status"] == "Applied" and row["applied_date"] == db.today()
    assert (folder / "Sent" / "Resume.pdf").is_file() and (folder / "Sent" / "Cover Letter.docx").is_file()
    history = [h["status"] for h in db.query("SELECT status FROM status_history WHERE application_id = ? ORDER BY id", (app_id,))]
    assert history == ["Saved", "Applied"]

    # File download is limited to the application's folder.
    assert client.get(f"{app_url}/file", params={"name": "Resume.pdf"}).status_code == 200
    assert client.get(f"{app_url}/file", params={"name": "../../data/jobdesk.db"}).status_code == 404

    # Analyzing a tracked job again keeps it in the tracker.
    client.post(f"{job_url}/reanalyze")
    tasks.run_pending_sync()
    assert db.one("SELECT stage FROM jobs WHERE id = ?", (job_id,))["stage"] == "tracked"
    assert "This job is in your tracker" in client.get(job_url).text

    # Every page renders.
    for url in ["/", "/library", "/jobs", "/jobs/new", "/tracker", "/guide", "/settings", "/tasks", app_url, job_url]:
        assert client.get(url).status_code == 200, url


def test_rejects_other_hosts_and_cross_site_posts(env, client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403
    r = client.post("/library/profile", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.post("/library/profile", headers={"origin": "http://127.0.0.1:8765"}, follow_redirects=False).status_code == 303


def test_browser_checks_static_files_before_reusing_them(env, client):
    # Without this, a normal refresh after an update can keep the old CSS and JS.
    for path in ["/static/style.css", "/static/app.js"]:
        first = client.get(path)
        assert first.status_code == 200 and first.headers["cache-control"] == "no-cache", path
        again = client.get(path, headers={"if-none-match": first.headers["etag"]})
        assert again.status_code == 304 and again.headers["cache-control"] == "no-cache", path


EXT = {"origin": "chrome-extension://abcdefghijklmnop"}


def test_chrome_extension_api(env, client):
    assert client.get("/api/ping").json() == {"app": "Job Desk", "ok": True}
    job = {"description": JD, "url": "https://www.linkedin.com/jobs/search/?currentJobId=777&keywords=ai", "source": ""}
    r = client.post("/api/jobs", json=job, headers=EXT)
    assert r.status_code == 201
    body = r.json()
    assert body["page"] == f"http://127.0.0.1:8765/jobs/{body['id']}"
    row = db.one("SELECT url, source, stage FROM jobs WHERE id = ?", (body["id"],))
    assert row == {"url": "https://www.linkedin.com/jobs/view/777/", "source": "LinkedIn", "stage": "extracting"}

    # The same link again is reported, unless forced.
    r = client.post("/api/jobs", json={**job, "url": "https://linkedin.com/jobs/view/777"}, headers=EXT)
    assert r.status_code == 409 and r.json()["existing"][0]["page"].endswith(f"/jobs/{body['id']}")
    assert client.post("/api/jobs", json={**job, "force": True}, headers=EXT).status_code == 201

    # Missing link or short text: a clear error.
    r = client.post("/api/jobs", json={**job, "url": ""}, headers=EXT)
    assert r.status_code == 400 and "job link" in r.json()["error"]
    assert client.post("/api/jobs", json={**job, "description": "too short"}, headers=EXT).status_code == 400

    # Websites can't add jobs, and the extension can't use the other forms.
    assert client.post("/api/jobs", json=job, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/library/profile", headers=EXT).status_code == 403


def test_ai_test_on_settings_and_dashboard(env, client, monkeypatch):
    from jobdesk.ai import engine as ai_engine

    assert "Not tested yet" in client.get("/").text
    monkeypatch.setattr(ai_engine, "find_claude", lambda *_: "/fake/claude")
    monkeypatch.setattr(ai_engine, "cli_status", lambda _p: {"version": "2.1.325", "logged_in": True,
                                                            "auth_method": "claude.ai", "subscription": "max"})
    env["fake"].responses["ai_test"] = {"reply": "OK"}
    r = client.post("/settings/ai-test")
    assert "Testing the AI connection" in r.text
    tasks.run_pending_sync()
    page = client.get("/settings").text
    assert "Test AI connection" in page and "Connected: claude-opus-5-5" in page
    assert "chrome-extension" in page  # where to load the extension from
    assert "Connected: claude-opus-5-5" in client.get("/").text


def test_copy_label_shows_in_sidebar_and_title(client, monkeypatch):
    monkeypatch.setitem(templates.env.globals, "copy_label", "dev")
    page = client.get("/library").text
    assert "<title>Library · Tailorbird (dev)</title>" in page
    assert '<span class="tag">dev</span>' in page.split("</aside>")[0]
    monkeypatch.setitem(templates.env.globals, "copy_label", "")
    page = client.get("/library").text
    assert "<title>Library · Tailorbird</title>" in page
    assert 'class="tag"' not in page.split("</aside>")[0]


def test_copy_label_comes_from_the_environment():
    show = [sys.executable, "-c", "from jobdesk import config; print(repr(config.COPY_LABEL))"]
    env = {k: v for k, v in os.environ.items() if k != "JOBDESK_LABEL"}
    root = Path(__file__).parent.parent
    assert subprocess.check_output(show, env=env, cwd=root, text=True).strip() == "''"
    assert subprocess.check_output(show, env={**env, "JOBDESK_LABEL": "test"}, cwd=root, text=True).strip() == "'test'"


def test_a_job_can_be_removed_unless_that_loses_an_application(env, client):
    env["fake"].responses.update({"extract_job": extract, "match_job": MATCH})
    add_two_entries()
    job_url = client.post("/jobs", data={"description": JD, "url": JOB_LINK, "source": "LinkedIn"}, follow_redirects=False).headers["location"].split("?")[0]
    button, saved = "Remove job…", lambda: db.query("SELECT stage FROM jobs")

    # While the AI reads the posting: no button, and an old page can't remove the job either.
    assert button not in client.get(job_url).text
    assert "The AI is working on this job." in client.post(f"{job_url}/delete").text and saved()

    # Check the details, Match ready and Skipped have one button, and it asks first.
    tasks.run_pending_sync()
    assert "Check the details" in (page := client.get(job_url).text) and page.count(button) == 1
    assert 'data-confirm="Remove this job? Its details go too.' in page
    client.post(f"{job_url}/review", data={"company": "Huawei Canada", "title": "Co-op Engineer", "source": "LinkedIn", "url": JOB_LINK, "posting_date": "2026-12-01"})
    tasks.run_pending_sync()
    assert "Go ahead: add to tracker" in (page := client.get(job_url).text) and page.count(button) == 1
    assert "Its details and match analysis go too." in page
    client.post(f"{job_url}/skip")
    assert client.get(job_url).text.count(button) == 1

    # In the tracker: removing the job would remove its application.
    client.post(f"{job_url}/restore")
    client.post(f"{job_url}/track")
    assert button not in client.get(job_url).text
    assert "This job is in your tracker" in client.post(f"{job_url}/delete").text and saved() and db.query("SELECT id FROM applications")

    # Out of the tracker again, it can go.
    client.post(f"/applications/{db.one('SELECT id FROM applications')['id']}/delete")
    assert client.get(job_url).text.count(button) == 1
    assert "Job removed." in client.post(f"{job_url}/delete").text and saved() == []


def test_a_posting_that_could_not_be_read_can_be_removed(env, client):
    env["fake"].responses["extract_job"] = lambda prompt: 1 / 0
    job_url = client.post("/jobs", data={"description": JD, "url": JOB_LINK, "source": "LinkedIn"}, follow_redirects=False).headers["location"].split("?")[0]
    tasks.run_pending_sync()
    page = client.get(job_url).text
    assert "Try again" in page and page.count("Remove job…") == 1
