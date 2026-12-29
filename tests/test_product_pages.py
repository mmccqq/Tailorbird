"""The product description in product/: links that open from disk, and prompt details that match jobdesk/prompts/."""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

from jobdesk import workflows
from jobdesk.ai import prompts

ROOT = Path(__file__).resolve().parent.parent
PRODUCT = ROOT / "product"
PROMPTS = ROOT / "jobdesk" / "prompts"
PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found += [value for name, value in attrs if name in ("href", "src") and value]


def local_links(page: Path) -> list[str]:
    parser = _Links()
    parser.feed(page.read_text())
    return [link for link in parser.found if not re.match(r"[a-z]+:", link) and not link.startswith("#")]


def prompt_data() -> dict:
    script = (PRODUCT / "product.js").read_text()
    return json.loads(re.search(r"^const DATA = (\{.*\});$", script, re.M).group(1))["prompts"]


def test_every_link_in_the_product_pages_opens_a_file():
    pages = sorted(PRODUCT.glob("*.html"))
    assert len(pages) >= 8
    broken = [(page.name, link) for page in pages for link in local_links(page)
              if not (page.parent / link.split("#")[0]).exists()]
    assert broken == []


def test_prompt_details_match_the_prompt_files():
    # The pages describe each prompt and link to its file, so a prompt change must update them too.
    data = prompt_data()
    files = {path.stem: path.read_text() for path in PROMPTS.glob("*.txt")}
    assert set(data) == set(files)
    shared = {key for key, item in data.items() if item["shared"]}
    for key, text in files.items():
        used = set(PLACEHOLDER.findall(text))
        assert set(data[key]["includes"]) == used & shared, key
        assert {name for name, _ in data[key]["vars"]} == used - shared, key


def test_prompt_details_say_the_same_as_the_app():
    script = (PRODUCT / "product.js").read_text()
    data = json.loads(re.search(r"^const DATA = (\{.*\});$", script, re.M).group(1))
    for key, item in data["prompts"].items():
        assert (item["title"], item["when"]) == (prompts.PROMPTS[key].title, prompts.PROMPTS[key].when)
        assert all(text == prompts.VARIABLES[name] for name, text in item["vars"]), key
    steps = {f"wf-{flow['id']}:{node}": dict(used) for flow in workflows.FLOWS for node, used in flow["prompts"].items()}
    assert data["notes"] == steps


def test_every_prompt_tag_in_the_diagrams_is_described():
    tags = {key for page in PRODUCT.glob("*.html")
            for group in re.findall(r'data-prompts="([^"]*)"', page.read_text()) for key in group.split()}
    assert tags and tags <= set(prompt_data())


def test_the_numbers_on_the_homepage_match_the_pages():
    shown = {name: number for number, name in re.findall(r"<b>([^<]*)</b><span>([^<]*)</span>", (PRODUCT / "index.html").read_text())}
    areas = [(PRODUCT / f"{name}.html").read_text() for name in ("library", "jobs", "application", "tracker", "setup")]
    prompts = prompt_data()
    assert int(shown["feature areas"]) == sum(page.count('<div class="card"><h3>') for page in areas)
    assert int(shown["screens"]) == sum(page.split(">Screens<")[1].count("<tr><td>") for page in areas)
    assert int(shown["AI prompts you can edit"]) == len(prompts)
    assert int(shown["AI assists"]) == sum(not item["shared"] for item in prompts.values())
    assert f"all {len(prompts)} prompts" in (PRODUCT / "setup.html").read_text()
