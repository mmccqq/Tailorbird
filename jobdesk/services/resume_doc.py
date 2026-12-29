"""Word resume template: build it once from the base resume, then fill it for each job.

How the template works
----------------------
`build_template` copies the base resume and, in each tailored section
(summary, skills, projects, experience), replaces the content with one
placeholder paragraph per kind of line, for example `{{job.title}}` for a job
header and `{{job.bullet}}` / `{{job.bullet.bold}}` for a bullet. The
placeholder paragraphs keep the original paragraph and run formatting
(font, size, bullets, spacing), so they act as prototypes: `render` copies a
prototype for every line it writes. Education and the header (name, contact)
are left exactly as they are.

You can open the template in Word and change the formatting of a placeholder
paragraph; every generated line of that kind follows it.
"""

from __future__ import annotations

import io
import re
import subprocess
import threading
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Emu, Pt
from docx.table import Table
from docx.text.hyperlink import Hyperlink
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from pypdf import PdfReader

SECTION_WORDS = [
    ("summary", ("summary", "profile", "objective", "about me")),
    ("skills", ("skill",)),
    ("projects", ("project",)),
    ("experience", ("experience", "employment", "work history")),
    ("education", ("education",)),
]
TAILORED = ("summary", "skills", "projects", "experience")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")

M_SUMMARY = "{{summary}}"
M_SKILL_CAT, M_SKILL_ITEMS = "{{skill.category}}", "{{skill.items}}"
M_PROJ_NAME, M_PROJ_ROLE, M_PROJ_TECH = "{{project.name}}", "{{project.role}}", "{{project.tech}}"
M_PROJ_BULLET, M_PROJ_BULLET_BOLD = "{{project.bullet}}", "{{project.bullet.bold}}"
M_JOB_TITLE, M_JOB_COMPANY, M_JOB_DATES = "{{job.title}}", "{{job.company}}", "{{job.dates}}"
M_JOB_BULLET, M_JOB_BULLET_BOLD = "{{job.bullet}}", "{{job.bullet.bold}}"


class TemplateError(Exception):
    pass


# ------------------------------------------------------------ xml helpers


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def section_key(p: Paragraph) -> str | None:
    """A heading is a short paragraph whose text is all bold and names a known section."""
    text = _norm(p.text)
    if not text or len(text.split()) > 6:
        return None
    if any(r.text.strip() and not r.bold for r in p.runs):
        return None
    for key, words in SECTION_WORDS:
        if any(w in text for w in words):
            return key
    return None


def _is_numbered(p: Paragraph) -> bool:
    pPr = p._p.pPr
    return pPr is not None and pPr.numPr is not None


def _text_runs(p: Paragraph) -> list[Run]:
    return [r for r in p.runs if r.text.strip()]


def _protos(p: Paragraph) -> tuple[Any, Any]:
    """(normal run element, bold run element) to copy formatting from."""
    runs = _text_runs(p) or p.runs
    if not runs:
        raise TemplateError("Found an empty line where text was expected.")
    bold = next((r for r in runs if r.bold), None)
    normal = next((r for r in runs if not r.bold), None)
    normal_el = deepcopy((normal or runs[0])._r)
    bold_el = deepcopy((bold or runs[0])._r)
    Run(normal_el, None).bold = False if normal is None else normal.bold
    Run(bold_el, None).bold = True
    return normal_el, bold_el


def _clear(p_el: Any) -> None:
    for child in list(p_el):
        if child.tag != qn("w:pPr"):
            p_el.remove(child)


def _run(proto: Any, text: str, bold: bool | None = None) -> Any:
    r = deepcopy(proto)
    for child in list(r):
        if child.tag != qn("w:rPr"):
            r.remove(child)
    if bold is not None:
        Run(r, None).bold = bold
    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    r.append(t)
    return r


def _tab(proto: Any) -> Any:
    r = deepcopy(proto)
    for child in list(r):
        if child.tag != qn("w:rPr"):
            r.remove(child)
    r.append(OxmlElement("w:tab"))
    return r


def _remove(p_el: Any) -> None:
    parent = p_el.getparent()
    if parent is not None:
        parent.remove(p_el)


def _set_tabs(p: Paragraph, stops: list[tuple[Emu, WD_TAB_ALIGNMENT]]) -> None:
    pPr = p._p.get_or_add_pPr()
    old = pPr.find(qn("w:tabs"))
    if old is not None:
        pPr.remove(old)
    for position, alignment in stops:
        p.paragraph_format.tab_stops.add_tab_stop(position, alignment)


def _rich(p_el: Any, text: str, normal: Any, bold: Any) -> None:
    """Append runs for text with **bold** markers."""
    pos = 0
    for m in BOLD_RE.finditer(text):
        if m.start() > pos:
            p_el.append(_run(normal, text[pos : m.start()]))
        p_el.append(_run(bold, m.group(1), bold=True))
        pos = m.end()
    if pos < len(text):
        p_el.append(_run(normal, text[pos:]))


def plain(text: str) -> str:
    return BOLD_RE.sub(r"\1", text)


# --------------------------------------------------------- template build


def _sections(doc: Any) -> list[tuple[str, int, int]]:
    paras = doc.paragraphs
    heads = [(i, key) for i, p in enumerate(paras) if (key := section_key(p))]
    out = []
    for n, (i, key) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(paras)
        out.append((key, i, end))
    return out


def measure_budget(src: Path) -> dict[str, int]:
    """How much text the base resume fits on one page (used as the AI's length budget)."""
    doc = Document(str(src))
    paras = doc.paragraphs
    words = bullets = skill_lines = 0
    for key, start, end in _sections(doc):
        if key not in TAILORED:
            continue
        for p in paras[start + 1 : end]:
            if not p.text.strip():
                continue
            words += len(p.text.split())
            if key == "skills":
                skill_lines += 1
            elif _is_numbered(p):
                bullets += 1
    return {"words": max(words, 150), "bullets": max(bullets, 4), "skill_lines": max(skill_lines, 2)}


def build_template(src: Path, dst: Path) -> dict[str, Any]:
    doc = Document(str(src))
    paras = doc.paragraphs
    sections = _sections(doc)
    found = {key for key, _, _ in sections}
    missing = [k for k in ("experience",) if k not in found]
    if missing:
        raise TemplateError(
            "Couldn't find these section headings in the base resume: " + ", ".join(missing)
            + ". Headings must be short, bold lines such as 'Summary' and 'Professional Experience'."
        )
    section = doc.sections[0]
    text_width = section.page_width - section.left_margin - section.right_margin

    for key, start, end in sections:
        if key not in TAILORED:
            continue
        body = [p for p in paras[start + 1 : end]]
        filled = [p for p in body if p.text.strip()]
        keep: list[Paragraph] = []
        if key == "summary":
            p = filled[0]
            normal, _ = _protos(p)
            _clear(p._p)
            p._p.append(_run(normal, M_SUMMARY))
            keep = [p]
        elif key == "skills":
            p = filled[0]
            normal, bold = _protos(p)
            _clear(p._p)
            _set_tabs(p, [(Cm(3.4), WD_TAB_ALIGNMENT.LEFT)])
            p._p.append(_run(bold, M_SKILL_CAT, bold=True))
            p._p.append(_tab(normal))
            p._p.append(_run(normal, M_SKILL_ITEMS))
            keep = [p]
        else:
            header = next((p for p in filled if not _is_numbered(p)), None)
            bullet = next((p for p in filled if _is_numbered(p)), None)
            if header is None or bullet is None:
                raise TemplateError(f"The {key} section needs at least one header line and one bullet.")
            h_normal, h_bold = _protos(header)
            b_normal, b_bold = _protos(bullet)
            _clear(header._p)
            _clear(bullet._p)
            if key == "projects":
                header._p.append(_run(h_bold, M_PROJ_NAME, bold=True))
                header._p.append(_run(h_normal, f" — {M_PROJ_ROLE} | "))
                header._p.append(_run(h_bold, M_PROJ_TECH, bold=True))
                bullet._p.append(_run(b_normal, M_PROJ_BULLET))
                bullet._p.append(_run(b_bold, M_PROJ_BULLET_BOLD, bold=True))
            else:
                _set_tabs(
                    header,
                    [(Cm(5.4), WD_TAB_ALIGNMENT.LEFT), (Emu(int(text_width)), WD_TAB_ALIGNMENT.RIGHT)],
                )
                header._p.append(_run(h_bold, M_JOB_TITLE, bold=True))
                header._p.append(_tab(h_normal))
                header._p.append(_run(h_normal, M_JOB_COMPANY))
                header._p.append(_tab(h_normal))
                header._p.append(_run(h_normal, M_JOB_DATES))
                bullet._p.append(_run(b_normal, M_JOB_BULLET))
                bullet._p.append(_run(b_bold, M_JOB_BULLET_BOLD, bold=True))
            keep = [header, bullet]
        keep_ids = {id(p._p) for p in keep}
        for p in body:
            if id(p._p) not in keep_ids:
                _remove(p._p)

    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    return {"sections": sorted(found), "budget": measure_budget(src)}


# ---------------------------------------------------------------- render


def _find(doc: Any, marker: str) -> Paragraph | None:
    return next((p for p in doc.paragraphs if marker in p.text), None)


def _marker_run(p: Paragraph, marker: str) -> Any:
    for r in p.runs:
        if marker in r.text:
            return r._r
    raise TemplateError(f"Template line is missing {marker}")


def _drop_section(doc: Any, placeholder: Paragraph, key: str) -> None:
    """Remove an empty section's heading along with its placeholders."""
    el = placeholder._p.getprevious()
    while el is not None:
        if el.tag == qn("w:p"):
            p = Paragraph(el, placeholder._parent)
            if section_key(p) == key:
                _remove(el)
                return
        el = el.getprevious()


def render(template: Path, content: dict[str, Any], out: Path) -> None:
    doc = Document(str(template))

    layout = content.get("layout", {})
    sections = _sections(doc)
    paragraphs = doc.paragraphs
    for key, start, end in sections:
        if key == "education" and layout.get("courses"):
            course = deepcopy(paragraphs[end - 1]._p)
            _clear(course)
            Paragraph(course, paragraphs[end - 1]._parent).add_run("Relevant coursework: " + ", ".join(layout["courses"]))
            paragraphs[end - 1]._p.addnext(course)
    first = layout.get("first")
    if first in ("education", "experience") and sections and sections[0][0] != first:
        paragraphs = doc.paragraphs
        anchor = paragraphs[sections[0][1]]._p
        for key, start, end in _sections(doc):
            if key == first:
                for paragraph in paragraphs[start:end]:
                    anchor.addprevious(paragraph._p)
                break
    p = _find(doc, M_SUMMARY)
    if p is not None and (layout.get("summary") == "off" or not content.get("summary")):
        _drop_section(doc, p, "summary")
        _remove(p._p)
        p = None
    if p is not None:
        normal = _marker_run(p, M_SUMMARY)
        bold = deepcopy(normal)
        Run(bold, None).bold = True
        _clear(p._p)
        _rich(p._p, content.get("summary", ""), normal, bold)

    p = _find(doc, M_SKILL_CAT)
    if p is not None:
        cat, items = _marker_run(p, M_SKILL_CAT), _marker_run(p, M_SKILL_ITEMS)
        for skill in content.get("skills", []):
            new = deepcopy(p._p)
            _clear(new)
            new.append(_run(cat, skill.get("category", "")))
            new.append(_tab(items))
            new.append(_run(items, skill.get("items", "")))
            p._p.addprevious(new)
        if not content.get("skills"):
            _drop_section(doc, p, "skills")
        _remove(p._p)

    _render_entries(
        doc,
        content.get("projects", []),
        "projects",
        (M_PROJ_NAME, M_PROJ_BULLET, M_PROJ_BULLET_BOLD),
        _project_header,
    )
    _render_entries(
        doc,
        content.get("experience", []),
        "experience",
        (M_JOB_TITLE, M_JOB_BULLET, M_JOB_BULLET_BOLD),
        _job_header,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))


def _project_header(head_p: Paragraph, item: dict[str, Any]) -> Any:
    name_r, role_r, tech_r = (_marker_run(head_p, m) for m in (M_PROJ_NAME, M_PROJ_ROLE, M_PROJ_TECH))
    new = deepcopy(head_p._p)
    _clear(new)
    name = _run(name_r, item.get("name", ""))
    if item.get("link"):
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        link = OxmlElement("w:hyperlink")
        link.set(qn("r:id"), head_p.part.relate_to(item["link"], RT.HYPERLINK, is_external=True))
        link.append(name)
        new.append(link)
    else:
        new.append(name)
    if item.get("role"):
        new.append(_run(role_r, f" — {item['role']}"))
    if item.get("tech"):
        new.append(_run(role_r, " | "))
        new.append(_run(tech_r, item["tech"]))
    return new


def _job_header(head_p: Paragraph, item: dict[str, Any]) -> Any:
    title_r, company_r, dates_r = (_marker_run(head_p, m) for m in (M_JOB_TITLE, M_JOB_COMPANY, M_JOB_DATES))
    company = item.get("company", "")
    if item.get("location"):
        company = f"{company}, {item['location']}" if company else item["location"]
    new = deepcopy(head_p._p)
    _clear(new)
    new.append(_run(title_r, item.get("title", "")))
    new.append(_tab(company_r))
    new.append(_run(company_r, company))
    new.append(_tab(dates_r))
    new.append(_run(dates_r, item.get("dates", "")))
    return new


def _render_entries(doc: Any, items: list[dict[str, Any]], key: str, markers: tuple[str, str, str], header_fn: Any) -> None:
    head_marker, bullet_marker, bold_marker = markers
    head_p, bullet_p = _find(doc, head_marker), _find(doc, bullet_marker)
    if head_p is None or bullet_p is None:
        return
    normal, bold = _marker_run(bullet_p, bullet_marker), _marker_run(bullet_p, bold_marker)
    for item in items:
        head_p._p.addprevious(header_fn(head_p, item))
        for text in item.get("bullets", []):
            new = deepcopy(bullet_p._p)
            _clear(new)
            _rich(new, text, normal, bold)
            head_p._p.addprevious(new)
    if not items:
        _drop_section(doc, head_p, key)
    _remove(head_p._p)
    _remove(bullet_p._p)


# ----------------------------------------------------------- cover letter


def header_lines(template: Path) -> list[str]:
    """Name and contact lines at the top of the resume."""
    doc = Document(str(template))
    lines = []
    for p in doc.paragraphs:
        if section_key(p):
            break
        if p.text.strip():
            lines.append(p.text.strip())
    return lines


def render_cover_letter(template: Path, letter: dict[str, Any], name: str, date_text: str, out: Path) -> None:
    """Cover letter in the resume's fonts: the resume header, then the letter."""
    doc = Document(str(template))
    body_proto = _find(doc, M_JOB_BULLET) or _find(doc, M_PROJ_BULLET)
    if body_proto is None:
        raise TemplateError("Template has no bullet line to copy the body font from.")
    proto_p = deepcopy(body_proto._p)
    normal = deepcopy(_marker_run(body_proto, M_JOB_BULLET if M_JOB_BULLET in body_proto.text else M_PROJ_BULLET))
    pPr = proto_p.find(qn("w:pPr"))
    if pPr is not None and pPr.find(qn("w:numPr")) is not None:
        pPr.remove(pPr.find(qn("w:numPr")))
    ind = pPr.find(qn("w:ind")) if pPr is not None else None
    if ind is not None:
        pPr.remove(ind)

    # Keep the header (everything before the first section heading); drop the rest.
    body = doc.element.body
    started = False
    for p in list(doc.paragraphs):
        if not started and section_key(p):
            started = True
        if started:
            _remove(p._p)
    for tbl in body.findall(qn("w:tbl")):
        body.remove(tbl)
    sect = body.find(qn("w:sectPr"))

    def add(text: str) -> None:
        new = deepcopy(proto_p)
        _clear(new)
        if text:
            _rich(new, text, normal, normal)
        if sect is not None:
            sect.addprevious(new)
        else:
            body.append(new)

    add("")
    add(date_text)
    add("")
    add(letter.get("greeting", "Dear Hiring Manager,"))
    add("")
    for para in letter.get("paragraphs", []):
        add(para)
        add("")
    add(letter.get("closing", "Sincerely,"))
    add(name)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))


# --------------------------------------------------------------- preview


def paragraphs(part: Any) -> list[Paragraph]:
    """All paragraphs with text of a Word file in their order, also in tables, which many resumes and syllabuses use."""
    found: list[Paragraph] = []
    for block in part.iter_inner_content():
        if isinstance(block, Table):
            cells = {id(c._tc): c for row in block.rows for c in row.cells}  # a merged cell comes back once for each column
            found += [p for c in cells.values() for p in paragraphs(c)]
        elif block.text.strip():
            found.append(block)
    return found


def normal_style(doc: Any) -> Any:
    return doc.styles["Normal"] if "Normal" in doc.styles else None  # a file that Word didn't make can lack it


def font_values(run: Run, paragraph: Paragraph, normal: Any, *names: str) -> dict[str, Any]:
    """Font properties of a run, from itself or its styles. None when the file doesn't say."""
    fonts = [s.font for s in (run, run.style, paragraph.style, normal) if s is not None]
    return {name: next((v for font in fonts if (v := getattr(font, name)) is not None), None) for name in names}


def _columns(p: Paragraph, normal: Any) -> list[list[dict[str, Any]]]:
    """The pieces of text of a paragraph, split at its tabs."""
    columns: list[list[dict[str, Any]]] = [[]]
    for item in p.iter_inner_content():
        for r in item.runs if isinstance(item, Hyperlink) else [item]:
            look = font_values(r, p, normal, "bold", "italic", "size") if r.text else {}
            for n, text in enumerate(r.text.split("\t")):
                if n:
                    columns.append([])
                if text:
                    columns[-1].append({"text": text, **look})
    return columns


def _tab_places(p: Paragraph, columns: list[Any], width: int) -> list[dict[str, Any]]:
    """Each column with the share of the line that it takes, and whether its tab moves it to the right edge."""
    stops = list(p.paragraph_format.tab_stops)
    out, start = [], 0
    for n, parts in enumerate(columns):
        stop = stops[n] if n < len(stops) else None
        left = stop is not None and stop.alignment != WD_TAB_ALIGNMENT.RIGHT
        moved = n > 0 and (n > len(stops) or stops[n - 1].alignment == WD_TAB_ALIGNMENT.RIGHT)
        if parts:
            out.append({"parts": parts, "right": moved, "wide": round(100 * (stop.position - start) / width) if left else 0})
        start = stop.position if left else start
    return out


def preview(word: bytes) -> list[dict[str, Any]]:
    """What a Word file says, as simple blocks for a page: headings, lines and bullet lists. This doesn't open Word, so fonts,
    line breaks and page breaks can differ from the real document."""
    doc = Document(io.BytesIO(word))
    section = doc.sections[0]
    width = section.page_width - section.left_margin - section.right_margin
    top = [] if section.header.is_linked_to_previous else paragraphs(section.header)  # some resumes have the name there
    normal = normal_style(doc)
    lines = [(p, _columns(p, normal)) for p in [*top, *paragraphs(doc)]]
    usual = doc.styles.element.xpath("w:docDefaults/w:rPrDefault/w:rPr/w:sz/@w:val")  # in half points
    sizes: Counter[int] = Counter()
    for part in (part for _, columns in lines for column in columns for part in column):
        part["size"] = part["size"] or Pt(int(usual[0]) / 2 if usual else 10)
        sizes[part["size"]] += len(part["text"])
    body = max(sizes, key=sizes.__getitem__, default=None)
    blocks: list[dict[str, Any]] = []
    for p, columns in lines:
        for part in (part for column in columns for part in column):
            part["size"] = round(part["size"] / body, 2) if part["size"] != body else None
        border = p._p.pPr is not None and p._p.pPr.find(f"{qn('w:pBdr')}/{qn('w:bottom')}") is not None
        line = {"kind": "heading" if section_key(p) or border else "line", "columns": _tab_places(p, columns, width),
                "center": WD_ALIGN_PARAGRAPH.CENTER == (p.alignment if p.alignment is not None or p.style is None
                                                        else p.style.paragraph_format.alignment)}
        if line["kind"] == "line" and (_is_numbered(p) or (p.style is not None and (p.style.name or "").startswith("List"))):
            if not blocks or blocks[-1]["kind"] != "list":
                blocks.append({"kind": "list", "items": []})
            blocks[-1]["items"].append(line)
        else:
            blocks.append(line)
    return blocks


# ------------------------------------------------------------ PDF + text

_JXA = r"""
function run(argv) {
  var input = argv[0], output = argv[1];
  var word = Application("Microsoft Word");
  var wasRunning = word.running();
  word.open(Path(input));
  var doc = word.activeDocument;
  try {
    doc.saveAs({fileName: output, fileFormat: "format PDF"});
  } catch (e) {
    word.saveAs(doc, {fileName: output, fileFormat: "format PDF"});
  }
  try { doc.close({saving: "no"}); } catch (e) { word.close(doc, {saving: "no"}); }
  if (!wasRunning) { word.quit(); }
  return "ok";
}
"""


def word_available() -> bool:
    return Path("/Applications/Microsoft Word.app").exists()


_word = threading.Lock()  # one export at a time: the script saves the document that is active in Word

WORD_DIALOG_HELP = (
    "Word didn't respond. It is probably showing a 'Grant File Access' dialog: click Select…, choose your "
    "applications folder, then Grant Access. Then use Settings → Test PDF export, or press 'Export PDF' again."
)


def to_pdf(docx: Path, pdf: Path, timeout: int = 60) -> None:
    """Convert with Microsoft Word on this Mac (keeps fonts and layout exactly)."""
    if not word_available():
        raise RuntimeError("Microsoft Word is not installed, so the PDF can't be made automatically.")
    pdf.parent.mkdir(parents=True, exist_ok=True)
    if pdf.exists():
        pdf.unlink()
    try:
        with _word:
            proc = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", _JXA, str(docx.resolve()), str(pdf.resolve())],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(WORD_DIALOG_HELP) from exc
    if proc.returncode != 0 or not pdf.exists():
        detail = (proc.stderr or proc.stdout).strip()[-300:]
        hint = ""
        if "-1743" in detail or "Not authorized" in detail:
            hint = " Allow this app to control Microsoft Word in System Settings → Privacy & Security → Automation."
        raise RuntimeError(f"Word couldn't make the PDF. {detail}{hint}".strip())


def page_count(pdf: Path) -> int:
    return len(PdfReader(str(pdf)).pages)


def docx_text(path: Path) -> str:
    return "\n".join(p.text for p in Document(str(path)).paragraphs)


# --------------------------------------------------------------- keywords


def keyword_in_text(keyword: str, text: str) -> bool:
    """Whole-term, case-insensitive match; also accepts a simple plural/singular form."""
    kw = keyword.strip().lower()
    if not kw:
        return False
    hay = text.lower()
    variants = {kw}
    for group in ({"aws", "amazon web services"}, {"gcp", "google cloud platform"},
                  {"ci/cd", "continuous integration/continuous delivery"}, {"postgres", "postgresql"}):
        if kw in group:
            variants.update(group)
    if kw.endswith("s") and len(kw) > 3:
        variants.add(kw[:-1])
    else:
        variants.add(kw + "s")
    for v in variants:
        if re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", hay):
            return True
    return False


def keyword_report(keywords: list[str], text: str) -> dict[str, list[str]]:
    found = [k for k in keywords if keyword_in_text(k, text)]
    missing = [k for k in keywords if k not in found]
    return {"found": found, "missing": missing}
