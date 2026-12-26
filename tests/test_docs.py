"""The README and docs/: each example is as a file can have it, its adapter does what it says, and links lead somewhere."""

import json
import re
import runpy
import sys
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
import sqlalchemy as sa

from conftest import source, text
from thence import Auth, Format, Reader
from thence.source import Request, Table
from thence.sources import without_comments

ROOT = Path(__file__).resolve().parent.parent
NAMED = [ROOT / name for name in ("README.md", "CHANGELOG.md", "CONTRIBUTING.md")]
PAGES = {path: path.read_text(encoding="utf-8") for path in [*NAMED, *sorted(ROOT.glob("docs/*.md"))]}
ALL = "\n".join(PAGES.values())
# As the README is on PyPI too, its links are whole.
HERE = "https://github.com/nicolindenlauf/thence/blob/HEAD/"
# Those that its examples name.
ADAPTERS = {
    "shop": lambda request, button="": "",
    "aws": Auth(lambda region="": httpx2.Auth()),
    "excel": Reader(lambda content, sheet="": []),
    "colour": Format(sa.String(7), str),
}


def examples() -> list[dict]:
    """The blocks of JSON, and what is shown of a file inside of a text, e.g. `"pages": { "url": "links.next" }`."""
    inside = [json.loads(f"{{{part}}}") for part in re.findall(r'`("\w+": [^`]+)`', ALL)]
    return [json.loads(without_comments(block)) for block in re.findall(r"```jsonc?\n(.+?)```", ALL, re.DOTALL)] + inside


@pytest.mark.parametrize("example", examples(), ids=lambda example: " ".join(example))
def test_an_example_can_be_loaded(load, example):
    table = {"from": "$", "key": "name", "columns": {"name": text("name"), "shop": text("shop"), "gone": {"from": False, "format": "bool"}}}
    whole = source({"it": table, "sale": table, "product": table})
    match list(example.items()):
        case [(name, _)] if name in Request.model_fields:
            whole["request"] |= example
        case [(name, _)] if name in Table.model_fields and name not in whole:
            whole["tables"]["it"] = table | example
        case [("format", _)]:
            whole["tables"]["it"] = table | {"columns": table["columns"] | {"other": {"from": "other", **example}}}
        case [(_, {"format": _})]:
            whole["tables"]["it"] = table | {"columns": table["columns"] | example}
        case _:
            whole |= example
    load(whole, adapters=ADAPTERS)


def test_the_schema_it_links_to_is_the_one_of_this_version():
    [linked] = re.findall(r"https://raw\.githubusercontent\.com/nicolindenlauf/thence/(\S+)/schema\.json", ALL)
    assert linked == f"v{version('thence')}"


def test_the_changelog_has_this_version():
    """So that none is published without what is new in it."""
    versions = re.findall(r"^## \[(\S+)\] - \d{4}-\d\d-\d\d$", PAGES[ROOT / "CHANGELOG.md"], re.MULTILINE)
    assert versions[0] == version("thence")


def test_links_lead_somewhere():
    def headings(page: Path) -> set[str]:
        """As GitHub names them in an address."""
        titles = re.findall(r"^#+ (.+)$", re.sub(r"```.+?```", "", PAGES[page], flags=re.DOTALL), re.MULTILINE)
        return {re.sub(r"[^\w\- ]", "", title).strip().lower().replace(" ", "-") for title in titles}

    lost = []
    for page, written in PAGES.items():
        for link in re.findall(r"\]\(([^)\s]+)\)", written):
            if link.startswith("http") and not link.startswith(HERE):
                continue
            assert link.startswith(HERE) or page.name != "README.md", f"{link} leads nowhere on PyPI"
            to, _, heading = link.removeprefix(HERE).partition("#")
            at = page if not to else ROOT / to if link.startswith(HERE) else (page.parent / to).resolve()
            if at not in PAGES or (heading and heading not in headings(at)):
                lost.append(f"{page.name}: {link}")
    assert lost == []


def test_the_example_of_a_page_reads_one(site, load, database, rows):
    [file] = [example for example in examples() if example.get("id") == "books"]
    book = '<li class="book"><a href="/{0}">Book  {0}</a> <span>£1{0}.50</span></li>'
    site["https://example.com/books"] = f'<ul>{book.format(1)}{book.format(2)}</ul><a rel="next" href="/books/2">Next</a>'
    site["https://example.com/books/2"] = f"<ul>{book.format(3)}</ul>"
    report = load(file).run("books", database)
    assert (report.failed, report.problems) == ([], [])
    assert [(*what, float(price)) for *what, price in rows("book", "address", "title", "price")] == [
        (f"/{n}", f"Book {n}", 10.5 + n) for n in (1, 2, 3)
    ]


def test_the_example_of_an_adapter_works_as_it_is_written(database, rows, tmp_path, monkeypatch):
    """In a browser that only takes down what is done with it."""
    did: list[object] = []
    page = SimpleNamespace(
        goto=did.append,
        get_by_text=lambda words: SimpleNamespace(click=lambda: did.append(words)),
        wait_for_selector=did.append,
        content=lambda: "<table class='prices'><tr><th>Fruit</th></tr><tr><td>Apple</td><td>0.50</td></tr></table>",
    )

    class Playwright:
        chromium = SimpleNamespace(launch=lambda: SimpleNamespace(new_page=lambda: page))

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None:
            did.append("closed")

    monkeypatch.setitem(sys.modules, "playwright", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=Playwright))
    monkeypatch.setattr("thence.asking.time.sleep", lambda seconds: None)
    [code] = [block for block in re.findall(r"```python\n(.+?)```", ALL, re.DOTALL) if "def shop" in block]
    [file] = [example for example in examples() if example.get("id") == "prices"]
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "prices.json").write_text(json.dumps(file))
    (tmp_path / "app.py").write_text(code)
    monkeypatch.chdir(tmp_path)
    assert runpy.run_path("app.py")["sources"].run("prices", database).failed == []
    assert did[:4] == ["https://example.com/eu", "Show all prices", "table.prices", "closed"]
    assert [(*what, float(price)) for *what, price in rows("price", "region", "product", "price")] == [
        ("eu", "Apple", 0.5),
        ("us", "Apple", 0.5),
    ]
