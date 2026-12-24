from __future__ import annotations

import os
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
