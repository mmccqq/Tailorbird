from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

os.environ["JOBDESK_NO_WORKERS"] = "1"

from jobdesk import config, db  # noqa: E402
from jobdesk.ai import engine as ai_engine  # noqa: E402
from jobdesk.services import resume_doc  # noqa: E402


def _bullet(doc: Any, *runs: tuple[str, bool]) -> None:
    """A bulleted paragraph made of (text, bold) runs."""
    p = doc.add_paragraph()
    pPr = p._p.get_or_add_pPr()
    numPr = OxmlElement("w:numPr")
    ilvl, num = OxmlElement("w:ilvl"), OxmlElement("w:numId")
    ilvl.set(qn("w:val"), "0")
    num.set(qn("w:val"), "1")
    numPr.append(ilvl)
    numPr.append(num)
    pPr.append(numPr)
    for text, bold in runs:
        p.add_run(text).bold = bold


def _heading(doc: Any, text: str) -> None:
    doc.add_paragraph().add_run(text).bold = True


def make_resume(path: Path) -> Path:
    doc = Document()
    name = doc.add_paragraph()
    name.add_run("Alex Example").bold = True
    doc.add_paragraph("alex@example.com | +1 555 0100")
    _heading(doc, "Summary")
    doc.add_paragraph("Engineer who builds backend services.")
    _heading(doc, "Technical Skills")
    _bullet(doc, ("Backend", True), ("    Python, Go", False))
    _bullet(doc, ("Cloud", True), ("    AWS, Docker", False))
    _heading(doc, "Projects")
    head = doc.add_paragraph()
    head.add_run("Word Counter").bold = True
    head.add_run(" — Developer | Personal Project")
    _bullet(doc, ("Built a CLI that counts words. ", False), ("Fast", True))
    _heading(doc, "Professional Experience")
    job = doc.add_paragraph()
    job.add_run("Software Engineer").bold = True
    job.add_run("\tAcme Corp, Vancouver\tJan 2020 - Dec 2022")
    _bullet(doc, ("Shipped APIs used by ", False), ("1M users", True))
    _heading(doc, "Education")
    doc.add_paragraph("B.S. Computer Science\t2015 - 2019")
    doc.add_paragraph("Example University")
    doc.save(str(path))
    return path


def add_entry(type: str = "work", title: str = "Software Engineer", *, confirmed: bool = True, achievements: Any = (),
              drafts: Any = (), lessons: Any = (), own: Any = (), public: bool = False, sources: str = "", gaps: str = "", **texts: str) -> int:
    """An entry as the form saves it. texts: its fields by id, such as organization or skills. own: the user's own fields
    as (name, text, who may see it). drafts: achievements that nobody has confirmed. lessons: one text or several. Returns
    its number."""
    from jobdesk.services import entry_form

    ident = entry_form.save({
        **entry_form.blank(), "type": type, "title": title, "texts": texts, "public": public, "sources": sources, "gaps": gaps,
        "confirmed": confirmed, "achievements": [{"id": "", "text": text} for text in (*achievements, *drafts)],
        "lessons": [{"id": "", "text": text} for text in ([lessons] if isinstance(lessons, str) else lessons)],
        "own": [{"id": "", "field_type": "text", "name": n, "value": v, "seen_by": seen} for n, v, seen in own]})
    if drafts:
        fields = db.loads(db.one("SELECT fields FROM library_entries WHERE id = ?", (ident,))["fields"], [])
        for a in next(f for f in fields if f["id"] == "achievements")["value"]:
            a["confirmed"] = a["text"] not in drafts
        db.execute("UPDATE library_entries SET fields = ? WHERE id = ?", (db.dumps(fields), ident))
    return ident


def add_two_entries(confirmed: bool = True) -> None:
    """Entry 1, a job, and entry 2, a project."""
    add_entry("work", "Software Engineer", confirmed=confirmed, organization="Acme Corp", location="Vancouver",
              dates="Jan 2020 - Dec 2022", summary="I shipped APIs used by 1M users.", skills="Python, Go")
    add_entry("project", "Word Counter", confirmed=confirmed, organization="Personal Project", summary="I built a CLI.",
              skills="Python", gaps="no results")


def entry_form_data(page: str, form: str = "data-form") -> dict[str, list[str]]:
    """What a browser would send for the form on this page, before the user changes anything. form: a text in its tag."""
    form = re.sub(r"<template.*?</template>", "", page.split(form)[1].split("</form>")[0], flags=re.S)
    data: dict[str, list[str]] = {}
    for m in re.finditer(r"<input([^>]*)>|<textarea([^>]*)>(.*?)</textarea>|<select([^>]*)>(.*?)</select>", form, re.S):
        attributes = m[1] or m[2] or m[4] or ""
        name = re.search(r'name="([^"]*)"', attributes)[1]
        if m[1] is not None:
            value = re.search(r'value="([^"]*)"', attributes)
            if 'type="checkbox"' in attributes and "checked" not in attributes:
                continue
            value = value[1] if value else "on"
        elif m[2] is not None:
            value = m[3]
        else:
            chosen = re.search(r'<option value="([^"]*)" selected', m[5])
            value = chosen[1] if chosen else re.search(r'<option value="([^"]*)"', m[5])[1]
        data.setdefault(name, []).append(html.unescape(value))
    return data


def save_part(client: Any, entry_id: int, part: str, **changes: Any) -> Any:
    """Click Edit at one part of an entry, change some of what it shows, and save, as a browser would. part: such as
    "head", "summary" or "achievement:<id>". A field such as field-skills is written field__skills here."""
    page = client.get(f"/library/entries/{entry_id}", params={"edit": part}).text
    data = entry_form_data(page, 'class="editor')
    return client.post(f"/library/entries/{entry_id}", params={"part": part},
                       data={**data, **{key.replace("__", "-"): value for key, value in changes.items()}})


class FakeEngine:
    """Returns canned structured results per task kind and records prompts."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.responses: dict[str, Any] = {}

    def run(self, prompt: str, schema: dict[str, Any], *, task: str, **kwargs: Any) -> ai_engine.AIResult:
        self.calls.append((task, prompt, kwargs))
        resp = self.responses.get(task)
        if isinstance(resp, Exception):
            raise resp
        if callable(resp):
            resp = resp(prompt)
        if resp is None:
            raise AssertionError(f"No fake response for {task}")
        return ai_engine.AIResult(data=resp, cost_usd=0.01, duration_s=1.0)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    db.init_db()
    resume = make_resume(tmp_path / "Resume.docx")
    db.set_setting("base_resume_path", str(resume))
    db.set_setting("applications_dir", str(tmp_path / "applications"))
    fake = FakeEngine()
    ai_engine.set_engine_override(fake)
    from jobdesk.services import projects  # never start the real macOS folder chooser in tests
    monkeypatch.setattr(projects, "warm_chooser", lambda: None)

    def fake_pdf(docx: Path, pdf: Path, timeout: int = 120, force: bool = False) -> None:
        from pypdf import PdfWriter

        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        pdf.parent.mkdir(parents=True, exist_ok=True)
        with open(pdf, "wb") as fh:
            writer.write(fh)

    monkeypatch.setattr(resume_doc, "to_pdf", fake_pdf)
    yield {"tmp": tmp_path, "resume": resume, "fake": fake}
    ai_engine.set_engine_override(None)
