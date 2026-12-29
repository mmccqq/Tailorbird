"""The five product workflows, drawn as swimlane SVGs for the Guide page.

Each AI step lists the prompts it sends as clickable chips (data-prompt="<key>"),
so the Guide can jump from a step to that prompt and back.
"""

from __future__ import annotations

from html import escape as e
from typing import Any

from .ai.prompts import PROMPTS

LANES = ["you", "ai", "app"]
LANE_TITLES = {"you": "You", "ai": "Claude (AI)", "app": "App"}
LW, GAP, PADX = 230, 10, 10          # lane width, gap between lanes, side padding
NW, NH, VGAP, HEAD = 190, 48, 36, 52  # node width, node text height, gap between rows, lane header
CHIP_H, CHIP_STEP = 18, 22
W = PADX * 2 + LW * 3 + GAP * 2

# Shorter chip labels where the prompt title would not fit inside a step.
CHIP_LABELS = {"shorten_resume": "Shorten to one page", "rating_repair": "Fix missing ratings"}

FLOWS: list[dict[str, Any]] = [
    {"id": "setup", "tab": "Set up", "title": "Set up, once",
     "caption": "Setup touches the AI once, for a tiny test prompt. The rest is you choosing files and the app preparing your Word template. It tailors the Summary, Skills, Projects and Experience of your resume. Put any other section, such as Certificates, right after Education, before the next of these headings. Anywhere else, it can get lost for now.",
     "nodes": {
         "a": (0, "you", "Choose base resume|and applications folder"),
         "b": (1, "app", "Copy your resume into|a template (original kept)"),
         "c": (2, "you", "Click Test AI connection|and Test PDF export"),
         "d": (3, "ai", "Answer a tiny|test prompt"),
         "e": (3, "app", "Make a test PDF|with Word"),
         "f": (4, "you", "Add the Chrome extension|and your Lark login", "opt"),
         "g": (5, "app", "Setup checklist|turns green", "end")},
     "edges": [("a", "b", {"text": "save settings"}), ("b", "c"),
               ("c", "d", {"text": "AI test", "at": "end"}), ("c", "e", {"text": "PDF test", "at": "end"}),
               ("d", "f"), ("e", "f"), ("f", "g")],
     "prompts": {"d": [("connection_test", "")]}},
    {"id": "library", "tab": "Library", "title": "Build and keep the library",
     "caption": "You write an entry, or the AI writes it from your folders, links and files. Either way, the other AI steps use it only when you have confirmed it, and a later read only suggests: you choose.",
     "nodes": {
         "a": (0, "you", "Write an entry, or import|folders, links and files"),
         "r": (1, "ai", "Read each one, and|write new entries", "opt"),
         "n": (2, "app", "Leave out what you have,|but name its new skills"),
         "c": (3, "you", "Is it true?|Confirm the entry", "gate"),
         "s": (4, "app", "List the skills of your|confirmed entries"),
         "p": (5, "ai", "Write your profile summary|from confirmed entries", "opt"),
         "d": (6, "you", "Add stories, personal notes|and basic information", "opt"),
         "e": (7, "you", "Later: edit an entry, or|click Read next to its Source"),
         "u": (8, "ai", "Look for what is new|in its folder, page or file", "opt"),
         "q": (9, "app", "Look up every quote; leave|out what you have or skipped"),
         "k": (10, "you", "Tick what is true,|skip the rest", "end")},
     "edges": [("a", "c", {"text": "by hand"}), ("a", "r", {"text": "import"}), ("r", "n", {"text": "new entries"}), ("n", "c", {"text": "not confirmed yet"}),
               ("c", "s", {"text": "confirmed"}), ("s", "p", {"text": "update profile"}), ("p", "d"),
               ("d", "e", {"text": "days later"}), ("e", "u", {"text": "Read"}), ("u", "q", {"text": "suggestions"}), ("q", "k")],
     "prompts": {
         "r": [("structure_document", "For a file, a Lark page or pasted text."),
               ("read_project", "For a project folder. The AI opens the files itself (read-only)."),
               ("read_course", "For a course folder: its documents, outside the projects. No file tools.")],
         "p": [("profile_summary", "When you click Update on the profile page.")],
         "u": [("suggest_from_text", "For a file, a Lark page or a course folder. No file tools."),
               ("suggest_from_folder", "For any other folder. The AI opens the files itself (read-only).")]}},
    {"id": "evaluate", "tab": "Evaluate a job", "title": "Evaluate a job",
     "caption": "Two short AI calls turn a posting into a score you can check: every rating carries a quote, and the app does the maths.",
     "nodes": {
         "a": (0, "you", "Paste the posting or|click the extension"),
         "b": (1, "ai", "Read company, dates,|keywords, requirements"),
         "c": (2, "you", "Check the details and|requirement quotes"),
         "d": (3, "ai", "Rate each requirement|0–4 with a quote"),
         "e": (4, "app", "Check every quote,|compute the fit score"),
         "f": (5, "you", "Go ahead|or skip?", "gate"),
         "g": (6, "you", "Skipped", "end"),
         "h": (6, "app", "Add to the tracker,|create its folder", "end")},
     "edges": [("a", "b", {"text": "link required"}), ("b", "c", {"text": "details"}),
               ("c", "d", {"text": "analyze"}), ("d", "e", {"text": "ratings + entries"}),
               ("e", "f", {"text": "score + advice"}), ("f", "g", {"text": "skip", "side": "left"}),
               ("f", "h", {"text": "go ahead"})],
     "prompts": {
         "b": [("extract_job", "")],
         "d": [("match_job", ""),
               ("rating_repair", "Only if a rating is missing, duplicated or unexpected: sent once, after the match prompt.")]}},
    {"id": "make", "tab": "Make the application", "title": "Make the application",
     "caption": "Two gates shape this flow: a revision is kept only if it scores higher with no failed claim, and the letter is written only from an approved resume. You can export at any step.",
     "nodes": {
         "a": (0, "you", "Pick layout options|and relevant courses", "opt"),
         "b": (1, "ai", "Write the resume|from the chosen entries"),
         "c": (2, "app", "When you export: Word|makes the PDF, count pages", "opt"),
         "d": (3, "you", "Edit in the app|or in Word", "opt"),
         "e": (4, "ai", "Score this resume and your|base resume, check claims"),
         "f": (5, "you", "Choose|suggested edits"),
         "g": (6, "ai", "Write|one revision"),
         "h": (7, "app", "Keep it only if the score|rises and no claim fails"),
         "i": (8, "you", "Approve|the resume", "gate"),
         "j": (9, "you", "Motivation, notes,|employer page", "opt"),
         "k": (10, "ai", "Write the letter from|the approved resume"),
         "l": (11, "ai", "Review the letter against|resume and library"),
         "m": (12, "you", "Approve|the letter", "gate")},
     "edges": [("a", "b", {"text": "generate"}), ("b", "c", {"text": "resume text"}),
               ("c", "b", {"text": "over 1 page: shorten", "loop": "right", "style": "dash"}),
               ("c", "d"), ("d", "e", {"text": "review"}),
               ("e", "f", {"text": "score + suggestions"}), ("f", "g", {"text": "chosen edits"}),
               ("g", "h", {"text": "candidate"}),
               ("h", "f", {"text": "held: choose again", "loop": "right", "style": "dash"}),
               ("f", "i", {"text": "no edits", "style": "dash"}), ("h", "i", {"text": "kept"}),
               ("i", "j", {"text": "approved"}), ("j", "k", {"text": "write letter"}), ("k", "l"),
               ("l", "m", {"text": "scores + fixes"})],
     "prompts": {
         "b": [("tailor_resume", "When you click Generate."),
               ("shorten_resume", "Only when you click Shorten with AI, after an exported PDF has more than one page (the dashed loop).")],
         "e": [("review_resume", "Scores this resume, and once per job your base resume."),
               ("verify_resume", "Checks every claim against your confirmed library."),
               ("rating_repair", "Only if a rating is missing, duplicated or unexpected.")],
         "g": [("tailor_resume", "The same prompt, with your chosen edits as revision instructions.")],
         "k": [("cover_letter", "")],
         "l": [("review_letter", "")]}},
    {"id": "apply", "tab": "Apply and prepare", "title": "Apply and prepare",
     "caption": "After you apply, the app keeps a copy of the files you exported; the AI helps between rounds until the final status.",
     "nodes": {
         "a": (0, "you", "Apply on the employer’s|site; set status Applied"),
         "b": (1, "app", "Record the date; copy the|exported files to Sent"),
         "c": (2, "you", "Save interview links|and rounds"),
         "d": (3, "ai", "Suggest likely|questions"),
         "e": (4, "ai", "Draft answers from|your best examples"),
         "f": (5, "you", "Edit answers; update|the status each round"),
         "g": (6, "you", "Offer, Rejected,|No response or Withdrawn", "end")},
     "edges": [("a", "b", {"text": "Applied"}), ("b", "c"), ("c", "d", {"text": "suggest"}), ("d", "e"),
               ("e", "f", {"text": "drafts"}), ("f", "g", {"text": "final status"}),
               ("f", "c", {"text": "next round", "loop": "left", "style": "dash"})],
     "prompts": {"d": [("suggest_questions", "")], "e": [("draft_answer", "")]}},
]

# Prompts that run only in some cases are drawn with a dashed chip.
CONDITIONAL = {"shorten_resume", "rating_repair"}


def lane_x(lane: str) -> float:
    return PADX + LANES.index(lane) * (LW + GAP)


class Node:
    def __init__(self, key: str, row: int, lane: str, text: str, kind: str = "step", prompts=()):
        self.key, self.row, self.lane, self.lines, self.kind = key, row, lane, text.split("|"), kind
        self.prompts = list(prompts)
        self.height = NH + (len(self.prompts) * CHIP_STEP + 4 if self.prompts else 0)
        self.cx = lane_x(lane) + LW / 2
        self.left, self.right = self.cx - NW / 2, self.cx + NW / 2

    def place(self, top: float) -> None:
        self.top = top
        self.cy = top + NH / 2  # middle of the step's text; side arrows point here
        self.bottom = top + self.height


def _label(x: float, y: float, text: str, anchor: str = "middle", rotate: bool = False) -> str:
    t = f' transform="rotate(-90 {x:.0f} {y:.0f})"' if rotate else ""
    return f'<text class="el" x="{x:.0f}" y="{y:.0f}" text-anchor="{anchor}"{t}>{e(text)}</text>'


def _edge(a: Node, b: Node, text="", style="", turn="early", at="mid", loop=None, side="right") -> str:
    cls = f' class="{style}"' if style else ""
    out = []
    if loop == "left":  # leave a on the left, run up the lane margin, enter b on the left
        track = lane_x(b.lane) + 6
        d = f"M{a.left:.0f} {a.cy:.0f}H{track}V{b.cy:.0f}H{b.left - 2:.0f}"
        if text:
            out.append(_label(track + 13, (a.cy + b.cy) / 2, text, rotate=True))
    elif loop == "right":  # leave a on the right, run up the right margin, enter b on the right
        track = W - PADX - 6
        d = f"M{a.right:.0f} {a.cy:.0f}H{track}V{b.cy:.0f}H{b.right + 2:.0f}"
        if text:
            out.append(_label((b.right + track) / 2, b.cy - 7, text))
    elif a.row == b.row:
        x1, x2 = (a.right, b.left - 2) if b.cx > a.cx else (a.left, b.right + 2)
        d = f"M{x1:.0f} {a.cy:.0f}H{x2:.0f}"
        if text:
            out.append(_label((x1 + x2) / 2, a.cy - 7, text))
    elif a.lane == b.lane:
        d = f"M{a.cx:.0f} {a.bottom:.0f}V{b.top - 2:.0f}"
        if text:
            y = (a.bottom + b.top) / 2 + 4 if b.row == a.row + 1 else b.top - VGAP + 2
            out.append(_label(a.cx - 8, y, text, "end") if side == "left" else _label(a.cx + 8, y, text, "start"))
    else:
        mid = a.bottom + VGAP / 2 if turn == "early" else b.top - VGAP / 2
        d = f"M{a.cx:.0f} {a.bottom:.0f}V{mid:.0f}H{b.cx:.0f}V{b.top - 2:.0f}"
        if text:
            if at == "end":
                out.append(_label(b.cx + 8, b.top - 6, text, "start"))
            else:
                out.append(_label((a.cx + b.cx) / 2, mid - 6, text))
    return f'<path{cls} d="{d}" marker-end="url(#ah-{{flow}})"/>' + "".join(out)


def svg(flow: dict[str, Any]) -> str:
    nodes = {k: Node(k, *v, prompts=flow.get("prompts", {}).get(k, ())) for k, v in flow["nodes"].items()}
    rows = max(n.row for n in nodes.values()) + 1
    top = HEAD + 12
    for r in range(rows):
        in_row = [n for n in nodes.values() if n.row == r]
        for n in in_row:
            n.place(top)
        top += max((n.height for n in in_row), default=NH) + VGAP
    height = top - VGAP + 16
    steps = "; ".join(" ".join(n.lines) for n in nodes.values())
    parts = [f'<svg class="wf" viewBox="0 0 {W} {height:.0f}" role="img" aria-label="{e(flow["title"])}: {e(steps)}.">',
             '<defs><marker id="ah-{flow}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" '
             'markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path class="ah" d="M0 0L10 5L0 10z"/></marker></defs>']
    for lane in LANES:
        x = lane_x(lane)
        parts.append(f'<rect class="lane {lane}" x="{x}" y="8" width="{LW}" height="{height - 16:.0f}" rx="10"/>'
                     f'<text class="lh {lane}" x="{x + LW / 2:.0f}" y="34" text-anchor="middle">{LANE_TITLES[lane]}</text>')
    for a, b, *rest in flow["edges"]:
        parts.append(_edge(nodes[a], nodes[b], **(rest[0] if rest else {})))
    for n in nodes.values():
        rx = NH / 2 if n.kind == "end" else 8
        parts.append(f'<g class="node" data-node="{n.key}">'
                     f'<rect class="nd {n.lane} {n.kind}" x="{n.left:.0f}" y="{n.top:.0f}" width="{NW}" height="{n.height:.0f}" rx="{rx:.0f}"/>')
        ys = [n.cy + 5] if len(n.lines) == 1 else [n.cy - 3, n.cy + 14]
        for y, line in zip(ys, n.lines):
            parts.append(f'<text class="nt {n.kind}" x="{n.cx:.0f}" y="{y:.0f}" text-anchor="middle">{e(line)}</text>')
        for i, (key, note) in enumerate(n.prompts):
            y = n.top + NH - 2 + i * CHIP_STEP
            label = CHIP_LABELS.get(key, PROMPTS[key].title)
            cls = "pchip cond" if key in CONDITIONAL else "pchip"
            tip = PROMPTS[key].title + (f" — {note}" if note else "")
            parts.append(f'<g class="{cls}" role="button" tabindex="0" data-prompt="{key}" '
                         f'aria-label="Show the prompt: {e(PROMPTS[key].title)}"><title>{e(tip)}</title>'
                         f'<rect x="{n.left + 8:.0f}" y="{y:.0f}" width="{NW - 16}" height="{CHIP_H}" rx="9"/>'
                         f'<text x="{n.left + 18:.0f}" y="{y + 13:.0f}">{e(label)}</text></g>')
        parts.append("</g>")
    parts.append("</svg>")
    return "".join(parts).replace("{flow}", flow["id"])


def flows() -> list[dict[str, Any]]:
    """The workflows for the Guide page: title, caption, facts and the drawn SVG."""
    out = []
    for f in FLOWS:
        lanes = [n[1] for n in f["nodes"].values()]
        gates = sum(1 for n in f["nodes"].values() if len(n) > 3 and n[3] == "gate")
        used = {k for ps in f["prompts"].values() for k, _ in ps}
        facts = (f'{lanes.count("you")} steps for you · {lanes.count("ai")} for the AI · {lanes.count("app")} for the app'
                 f' · {gates} decision{"s" if gates != 1 else ""} · {len(used)} prompt{"s" if len(used) != 1 else ""}')
        out.append({"id": f["id"], "tab": f["tab"], "title": f["title"], "caption": f["caption"], "facts": facts,
                    "svg": svg(f)})
    return out


def usage() -> dict[str, list[dict[str, str]]]:
    """For each prompt: the workflow steps that send it, with a note on when."""
    used: dict[str, list[dict[str, str]]] = {}
    for f in FLOWS:
        for node, items in f["prompts"].items():
            step = f["nodes"][node][2].replace("|", " ")
            for key, note in items:
                used.setdefault(key, []).append({"flow": f["id"], "flow_tab": f["tab"], "node": node,
                                                 "step": step, "note": note})
    return used
