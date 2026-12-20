from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from docx import Document

from jobdesk import db, tasks
from jobdesk.ai import engine as ai_engine
from jobdesk.services import jobs, lark, library, projects, resume_doc


# ------------------------------------------------------------------ template


def test_template_keeps_header_and_education_and_fills_sections(env, tmp_path):
    template = tmp_path / "template.docx"
    info = resume_doc.build_template(env["resume"], template)
    assert {"summary", "skills", "projects", "experience", "education"} <= set(info["sections"])
    text = resume_doc.docx_text(template)
    assert "{{summary}}" in text and "{{job.title}}" in text and "{{project.bullet}}" in text
    assert "Example University" in text  # education untouched
    assert "Engineer who builds" not in text  # tailored content removed

    out = tmp_path / "out.docx"
    resume_doc.render(
        template,
        {
            "summary": "Backend engineer focused on **APIs**.",
            "skills": [{"category": "Languages", "items": "Python, Go"}],
            "projects": [{"name": "Word Counter", "role": "Developer", "tech": "Python", "bullets": ["Built a **fast** CLI.", "Wrote tests."]}],
            "experience": [{"title": "Software Engineer", "company": "Acme Corp", "location": "Vancouver", "dates": "Jan 2020 - Dec 2022", "bullets": ["Shipped **APIs**."]}],
        },
        out,
    )
    doc = Document(str(out))
    rendered = "\n".join(p.text for p in doc.paragraphs)
    assert "{{" not in rendered
    assert "Backend engineer focused on APIs." in rendered
    assert "Languages\tPython, Go" in rendered
    assert "Word Counter — Developer | Python" in rendered
    assert "Software Engineer\tAcme Corp, Vancouver\tJan 2020 - Dec 2022" in rendered
    assert rendered.index("Professional Experience") < rendered.index("Shipped APIs.") < rendered.index("Education")
    bullet = next(p for p in doc.paragraphs if p.text == "Built a fast CLI.")
    assert [r.text for r in bullet.runs if r.bold] == ["fast"]
    assert bullet._p.pPr.numPr is not None  # still a bullet


def test_empty_section_drops_heading(env, tmp_path):
    template = tmp_path / "template.docx"
    resume_doc.build_template(env["resume"], template)
    out = tmp_path / "out.docx"
    resume_doc.render(template, {"summary": "Hi.", "skills": [], "projects": [], "experience": []}, out)
    text = resume_doc.docx_text(out)
    assert "Projects" not in text and "Technical Skills" not in text
    assert "Education" in text


def test_cover_letter_uses_header(env, tmp_path):
    template = tmp_path / "template.docx"
    resume_doc.build_template(env["resume"], template)
    out = tmp_path / "cover.docx"
    resume_doc.render_cover_letter(
        template, {"greeting": "Dear Team,", "paragraphs": ["First.", "Second."], "closing": "Sincerely,"}, "Alex Example", "Nov 23, 2026", out
    )
    text = resume_doc.docx_text(out)
    assert text.startswith("Alex Example\nalex@example.com")
    assert "Dear Team," in text and "Second." in text and text.rstrip().endswith("Alex Example")
    assert "Education" not in text


# ------------------------------------------------------------------ keywords


@pytest.mark.parametrize(
    "kw,text,expected",
    [
        ("LLMs", "Built LLM-powered apps", True),
        ("Java", "JavaScript and React", False),
        ("C++", "Wrote C++ services", True),
        ("Kubernetes", "deployed on kubernetes", True),
        ("Go", "Good at Google stuff", False),
    ],
)
def test_keyword_in_text(kw, text, expected):
    assert resume_doc.keyword_in_text(kw, text) is expected


# --------------------------------------------------------------------- jobs


def test_normalize_url_strips_tracking():
    a = jobs.normalize_url("https://www.linkedin.com/jobs/view/123/?trk=abc&utm_source=x")
    b = jobs.normalize_url("linkedin.com/jobs/view/123")
    assert a == b


def test_duplicates_by_company_and_title(env):
    stamp = db.now()
    first = db.execute(
        "INSERT INTO jobs (stage, company, title, description, created_at, updated_at) VALUES ('review', 'Huawei Canada', 'Co-op Engineer', 'x', ?, ?)",
        (stamp, stamp),
    )
    second = db.execute(
        "INSERT INTO jobs (stage, company, title, description, created_at, updated_at) VALUES ('review', 'huawei canada', 'Co-op  Engineer', 'y', ?, ?)",
        (stamp, stamp),
    )
    dupes = jobs.find_duplicates(jobs.get(second))
    assert [d["id"] for d in dupes] == [first]


def test_review_rules(env):
    """Posting date and link are required; the deadline is optional."""
    stamp = db.now()
    job_id = db.execute(
        "INSERT INTO jobs (stage, company, title, description, created_at, updated_at) VALUES ('review', 'A', 'B', 'x', ?, ?)",
        (stamp, stamp),
    )
    problems = jobs.save_review(job_id, {"company": "A", "title": "B", "location": "Typed"})
    assert any("Posting date" in p for p in problems) and any("Job link" in p for p in problems)
    assert not any("deadline" in p.lower() for p in problems)
    job = jobs.get(job_id)
    assert job["stage"] == "review" and job["location"] == ""  # nothing saved while there are problems
    ok = {"company": "A", "title": "B", "posting_date": "2026-11-20", "url": "https://jobs.example.com/1"}
    assert jobs.save_review(job_id, ok) == []
    job = jobs.get(job_id)
    assert job["stage"] == "analyzing" and job["deadline"] is None and job["source"] == "Company website"


def test_edit_details_keeps_match_unless_asked(env):
    stamp = db.now()
    job_id = db.execute(
        "INSERT INTO jobs (stage, company, title, description, url, posting_date, match, created_at, updated_at) "
        "VALUES ('tracked', 'A', 'B', 'x', 'https://a.example.com/1', '2026-11-20', ?, ?, ?)",
        (db.dumps({"score": 60, "summary": ["Good fit."]}), stamp, stamp),
    )
    form = {"company": "A", "title": "B", "posting_date": "2026-11-20", "url": "https://a.example.com/1", "deadline": "2026-12-01"}
    assert jobs.save_review(job_id, form, analyze=False) == []
    job = jobs.get(job_id)
    assert job["stage"] == "tracked" and job["deadline"] == "2026-12-01" and tasks.latest_for("job", job_id) is None
    # Analyzing again keeps a tracked job in the tracker, before and after the analysis.
    env["fake"].responses["extract_job"] = {"requirements": [{"text": "x", "importance": "required"}]}
    env["fake"].responses["match_job"] = {"ratings": [{"id": "R1", "rating": 3, "quote": "Engineer", "reason": "Role"}],
                                          "summary": ["Better."], "met": [], "partial": [], "missing": [],
                                          "deal_breakers": [], "recommendation": "apply", "relevant_entry_ids": []}
    db.execute("INSERT INTO source_docs (kind, ref, title, created_at, updated_at) VALUES ('manual', 'n', 'n', ?, ?)", (stamp, stamp))
    db.execute("INSERT INTO library_entries (source_doc_id, type, title, confirmed, created_at, updated_at) "
               "VALUES (1, 'work', 'Engineer', 1, ?, ?)", (stamp, stamp))
    assert jobs.save_review(job_id, form, analyze=True) == []
    assert jobs.get(job_id)["stage"] == "tracked"
    tasks.run_pending_sync()
    job = jobs.get(job_id)
    assert job["stage"] == "tracked" and job["match_data"]["score"] == 75


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", ""),
        ("not a link", ""),
        ("javascript:alert(1)", ""),
        ("careers.example.com/job/1", "https://careers.example.com/job/1"),
        ("https://www.linkedin.com/jobs/search/?currentJobId=4123&keywords=sdet", "https://www.linkedin.com/jobs/view/4123/"),
        ("https://www.linkedin.com/jobs/view/4123/", "https://www.linkedin.com/jobs/view/4123/"),
    ],
)
def test_clean_url(raw, expected):
    assert jobs.clean_url(raw) == expected


def test_guess_source():
    assert jobs.guess_source("https://www.linkedin.com/jobs/view/1/") == "LinkedIn"
    assert jobs.guess_source("https://northeastern-csm.symplicity.com/students/") == "Co-op portal"
    assert jobs.guess_source("https://boards.greenhouse.io/acme/jobs/1") == "Company website"


def test_match_summary_points():
    assert jobs.summary_points(["Strong Python.", " ", "Gap: Kubernetes."]) == ["Strong Python.", "Gap: Kubernetes."]
    # Older analyses stored a paragraph: it is split into sentences.
    old = "A partial fit (score 60). Strength: Python. Main gap: no Java projects."
    assert jobs.summary_points(old) == ["A partial fit (score 60).", "Strength: Python.", "Main gap: no Java projects."]


# ------------------------------------------------------------------- engine


def _payload(**kw):
    base = {"type": "result", "subtype": "success", "is_error": False, "result": "", "total_cost_usd": 0.02, "duration_ms": 1500}
    base.update(kw)
    return json.dumps(base)


def test_parse_output_success():
    res = ai_engine.parse_output(_payload(structured_output={"ok": True}), "", 1.0)
    assert res.data == {"ok": True} and res.cost_usd == 0.02


def test_parse_output_missing_structured_output():
    with pytest.raises(ai_engine.AIError):
        ai_engine.parse_output(_payload(), "", 1.0)


def test_parse_output_usage_limit():
    with pytest.raises(ai_engine.UsageLimitError):
        ai_engine.parse_output(_payload(subtype="error", is_error=True, result="You've hit your limit · resets 5pm"), "", 1.0)


def test_command_is_read_only_and_safe():
    eng = ai_engine.ClaudeCodeEngine("/bin/claude", "claude-opus-5-5", "high")
    cmd = eng.build_command({"type": "object"}, ("Read", "Glob", "Grep"), True)
    assert "--safe-mode" in cmd and "--no-session-persistence" in cmd
    assert cmd[cmd.index("--tools") + 1] == "Read,Glob,Grep"
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert "Read(**/.env*)" in cmd[cmd.index("--disallowedTools") + 1]
    no_tools = eng.build_command({"type": "object"}, (), False)
    assert no_tools[no_tools.index("--tools") + 1] == "" and "--disallowedTools" not in no_tools


def test_child_env_drops_api_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "x")
    child = ai_engine.child_env()
    assert "ANTHROPIC_API_KEY" not in child and "CLAUDECODE" not in child and "CLAUDE_CODE_ENTRYPOINT" not in child


def test_usage_limit_task_waits(env):
    env["fake"].responses["structure_doc"] = ai_engine.UsageLimitError("limit reached")
    doc_id = library.add_manual("Notes", "I built a web scraper in Python for a course project.")
    tasks.run_pending_sync()
    task = tasks.latest_for("source_doc", doc_id)
    assert task["status"] == "waiting" and task["retry_at"]


def _fake_cli(monkeypatch, **status):
    info = {"version": "2.1.325", "logged_in": True, "auth_method": "claude.ai", "subscription": "pro"}
    info.update(status)
    monkeypatch.setattr(ai_engine, "find_claude", lambda *_: "/fake/claude")
    monkeypatch.setattr(ai_engine, "cli_status", lambda _path: info)


def test_ai_connection_test_passes(env, monkeypatch):
    from jobdesk.services import ai_check

    _fake_cli(monkeypatch)
    env["fake"].responses["ai_test"] = {"reply": "OK"}
    ai_check.queue()
    tasks.run_pending_sync()
    task = ai_check.last()
    assert task["status"] == "done"
    assert "Connected" in task["progress"] and "Claude plan (pro)" in task["progress"]


def test_ai_connection_test_reports_problems(env, monkeypatch):
    from jobdesk.services import ai_check

    _fake_cli(monkeypatch, logged_in=False)
    ai_check.queue()
    tasks.run_pending_sync()
    task = ai_check.last()
    assert task["status"] == "error" and "not signed in" in task["error"]
    assert env["fake"].calls == []  # no AI call when signed out

    _fake_cli(monkeypatch)
    env["fake"].responses["ai_test"] = ai_engine.UsageLimitError("limit reached")
    ai_check.queue()
    tasks.run_pending_sync()
    task = ai_check.last()
    assert task["status"] == "error" and "usage limit" in task["error"]  # reported now, not retried later


# ----------------------------------------------------------------- projects


def test_project_scan_skips_secrets_and_deps(tmp_path):
    root = tmp_path / "proj"
    (root / "node_modules" / "x").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "README.md").write_text("# Proj")
    (root / "src" / "app.py").write_text("print(1)")
    (root / ".env").write_text("SECRET=1")
    (root / "server.pem").write_text("key")
    (root / "logo.png").write_bytes(b"\x89PNG")
    info = projects.scan(root)
    assert sorted(info["readable"]) == ["README.md", "src/app.py"]
    skipped = " ".join(info["skipped"])
    assert ".env (secret)" in skipped and "server.pem (secret)" in skipped and "node_modules" in skipped and "logo.png" in skipped


def test_project_read_uses_read_only_tools(env, tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "README.md").write_text("# Word counter\nCounts words.")
    env["fake"].responses["read_project"] = {
        "entry": {"type": "project", "title": "Word counter", "organization": "Personal", "location": "", "dates": "",
                  "what_i_did": "I built a word counter.", "results": [], "skills": ["Python"], "stories": [], "summary": "CLI.", "gaps": ["no results"]},
        "files_consulted": ["README.md"],
    }
    doc_id = projects.add_folder(str(root))
    tasks.run_pending_sync()
    task, prompt, kwargs = env["fake"].calls[-1]
    assert task == "read_project" and kwargs["tools"] == ("Read", "Glob", "Grep") and kwargs["block_secrets"] is True
    assert Path(kwargs["cwd"]) == root.resolve()
    entries = library.list_entries(doc_id)
    assert entries[0]["title"] == "Word counter" and entries[0]["confirmed"] == 0
    assert library.get_doc(doc_id)["status"] == "ready"
    # Unchanged folder: no new read queued.
    assert projects.check_all() == 0
    (root / "NOTES.md").write_text("Added tests: 12 passing")
    assert projects.check_all() == 1


# --------------------------------------------------------------------- lark


def test_lark_sync_reads_pages_and_skips_unchanged(env):
    db.set_setting("lark_app_id", "cli_x")
    db.set_setting("lark_app_secret", "secret")
    db.set_setting("lark_space", "https://team.larksuite.com/wiki/NodeRoot123")
    pages = {"docA": "Product Manager at Klook. Grew SEO traffic from 7% to 15%.", "docB": "Course: Distributed Systems."}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-1"})
        assert request.headers["Authorization"] == "Bearer t-1"
        if path.endswith("/spaces/get_node"):
            return httpx.Response(200, json={"code": 0, "data": {"node": {"space_id": "sp1"}}})
        if path.endswith("/spaces/sp1/nodes"):
            if request.url.params.get("parent_node_token") == "n1":
                items = [{"node_token": "n2", "obj_token": "docB", "obj_type": "docx", "title": "Course", "has_child": False}]
            else:
                items = [
                    {"node_token": "n1", "obj_token": "docA", "obj_type": "docx", "title": "Klook", "has_child": True},
                    {"node_token": "n3", "obj_token": "sheet", "obj_type": "sheet", "title": "Sheet", "has_child": False},
                ]
            return httpx.Response(200, json={"code": 0, "data": {"items": items, "has_more": False}})
        if "/docx/v1/documents/" in path:
            doc = path.split("/documents/")[1].split("/")[0]
            return httpx.Response(200, json={"code": 0, "data": {"content": pages[doc]}})
        return httpx.Response(404, json={"code": 1, "msg": "not found"})

    client = lark.client_from_settings(http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert lark.sync(client) == {"pages": 2, "changed": 2}
    docs = {d["ref"]: d for d in library.list_docs()}
    assert {"lark:n1", "lark:n2"} <= set(docs)
    # Mark them processed; a second sync with the same content changes nothing.
    db.execute("UPDATE source_docs SET processed_hash = content_hash")
    client2 = lark.client_from_settings(http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert lark.sync(client2) == {"pages": 2, "changed": 0}


def test_lark_error_message(env):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 10014, "msg": "app secret invalid"})

    client = lark.LarkClient("https://open.larksuite.com", "a", "b", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(lark.LarkError, match="app secret invalid"):
        client.token()
