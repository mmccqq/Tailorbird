"""Prompts load from text files, can be edited on the Guide page, and can be restored."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from jobdesk import db, workflows
from jobdesk.ai import prompts
from jobdesk.main import app

JOB = {"company": "Acme", "title": "Engineer", "description": "Build {{library}} things.", "keywords": "[]"}


def test_every_default_prompt_is_valid():
    for key, p in prompts.PROMPTS.items():
        assert (prompts.DEFAULTS_DIR / f"{key}.txt").is_file(), key
        assert prompts.problems(key, prompts.default(key)) == [], key
    assert set(prompts.VARIABLES) >= {v for p in prompts.PROMPTS.values() for v in p.variables}


def test_data_is_inserted_once_and_never_scanned_again(env):
    text = prompts.review_resume(JOB, "My resume mentions {{truth_rules}} and {{job}}.")
    assert "Build {{library}} things." in text  # the posting's braces stay as written
    assert "My resume mentions {{truth_rules}} and {{job}}." in text
    assert prompts.default("evidence_scale") in text  # the shared part was filled in


def test_edit_is_used_then_restore_brings_back_the_default(env):
    with TestClient(app) as client:
        edited = prompts.default("review_resume").replace("Independently review", "Carefully and independently review")
        r = client.post("/guide/prompts/review_resume", data={"content": edited.replace("\n", "\r\n") + "\r\n"})
        assert r.status_code == 200 and "saved" in r.text
        assert prompts.text("review_resume") == edited  # browser line endings normalized
        assert prompts.review_resume(JOB, "R").startswith("Carefully and independently review")
        row = next(p for p in prompts.overview() if p["key"] == "review_resume")
        assert row["edited"] and not row["newer_default"]
        client.post("/guide/prompts/review_resume", data={"action": "restore"})
    assert prompts.text("review_resume") == prompts.default("review_resume")
    assert not db.query("SELECT * FROM prompts")


def test_saving_the_default_text_is_not_an_edit(env):
    prompts.save("suggest_questions", prompts.default("suggest_questions") + "\n\n")
    assert not db.query("SELECT * FROM prompts")


@pytest.mark.parametrize("change, message", [
    (lambda t: t.replace("{{library}}", ""), "Keep {{library}}"),
    (lambda t: t + " {{salary}}", "Unknown placeholder: {{salary}}"),
    (lambda t: "   ", "The prompt is empty."),
])
def test_broken_edits_are_refused_and_the_typed_text_is_kept(env, change, message):
    draft = change(prompts.default("suggest_questions"))
    with TestClient(app) as client:
        r = client.post("/guide/prompts/suggest_questions", data={"content": draft})
    assert r.status_code == 200 and "was not saved" in r.text and message in r.text
    if draft.strip():
        assert draft.split()[-1] in r.text  # the user's text is still in the editor
    assert prompts.text("suggest_questions") == prompts.default("suggest_questions")


def test_shared_part_edit_reaches_every_prompt_that_includes_it(env):
    prompts.save("truth_rules", "Only use facts from the material.")
    assert "Only use facts from the material." in prompts.profile_summary([])
    assert "Only use facts from the material." in prompts.match_job(JOB, [], "")
    shared = next(p for p in prompts.overview() if p["key"] == "truth_rules")
    assert "Write the profile summary" in shared["used_in"]
    with pytest.raises(ValueError, match="Unknown placeholder"):
        prompts.save("truth_rules", "Use {{library}} only.")  # no placeholders inside shared parts
    prompts.save("suggest_questions", prompts.default("suggest_questions") + "\n{{truth_rules}}")
    assert "Only use facts from the material." in prompts.suggest_questions(JOB, [])


def test_newer_default_is_noticed(env):
    prompts.save("draft_answer", prompts.default("draft_answer") + "\nKeep it short.")
    db.execute("UPDATE prompts SET default_hash = 'older' WHERE key = 'draft_answer'")
    row = next(p for p in prompts.overview() if p["key"] == "draft_answer")
    assert row["edited"] and row["newer_default"]


def test_rating_repair_and_connection_test_come_from_files(env):
    prompts.save("rating_repair", "{{prompt}}\nFix: {{problems}}\nIDs: {{expected}}")
    assert prompts.rating_repair("P", ["a", "b"], {"ratings": ["R1"]}) == "P\nFix: a\nb\nIDs: {'ratings': ['R1']}"
    assert prompts.connection_test() == prompts.default("connection_test")


def test_guide_page_lists_every_prompt(env):
    with TestClient(app) as client:
        page = client.get("/guide").text
        for p in prompts.PROMPTS.values():
            assert f'id="prompt-{p.key}"' in page
            if p.group != "shared":  # every step prompt is a chip in a workflow and links back to it
                assert f'data-prompt="{p.key}"' in page
                assert f'id="prompt-{p.key}" data-flows=""' not in page
        for flow in workflows.FLOWS:
            assert f'id="flow-{flow["id"]}"' in page
        assert "<span>Size</span>" not in page and "words</span>" in page
        assert client.post("/guide/prompts/nope", data={"content": "x"}).status_code == 404
        assert client.post("/guide/rules/resume", data={"content": "x"}).status_code in (404, 405)


def test_writing_rules_live_inside_the_prompts(env):
    resume = prompts.tailor_resume(JOB | {"keywords": "[]"}, [], {"words": 400, "bullets": 10, "skill_lines": 4})
    assert "The user's resume rules:\n- Keep the resume to one page." in resume
    assert "Tell one story." in prompts.cover_letter(JOB, [], "Alex", "2026-12-20", "R", {})
    assert "STAR (Situation, Task, Action, Result)" in prompts.draft_answer("Why?", "behavioral", JOB, [])
    assert "guide" not in {v for p in prompts.PROMPTS.values() for v in p.variables}


def test_workflows_cover_every_step_prompt_and_draw_valid_svg():
    import xml.etree.ElementTree as ET

    steps = {k for k, p in prompts.PROMPTS.items() if p.group != "shared"}
    assert set(workflows.usage()) == steps
    for f in workflows.flows():
        ET.fromstring(f["svg"])  # well-formed
        assert "{flow}" not in f["svg"] and f'url(#ah-{f["id"]})' in f["svg"]
    assert {p.group for p in prompts.PROMPTS.values()} == {f["id"] for f in workflows.FLOWS} | {"shared"}
