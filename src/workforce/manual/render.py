"""Build the binder: every section, in the fixed look, as one PDF."""

import re
from dataclasses import dataclass
from datetime import date
from html import escape
from pathlib import Path

from workforce.manual.sections import (
    COLOURS,
    DARK,
    Code,
    Figure,
    Items,
    Part,
    Section,
    Steps,
    Table,
    Text,
)
from workforce.manual.stale import Freshness

ASSETS = Path(__file__).parent / "assets"
_SYMBOLS = {"●": "full", "○": "ring", "◐": "half", "✕": "never"}


def _symbol(char: str) -> str:
    # Drawn as shapes: the bundled fonts have no glyphs for most of these.
    inner = "✕" if char == "✕" else ""
    return f'<span class="dot {_SYMBOLS[char]}">{inner}</span>'


@dataclass(frozen=True)
class Page:
    section: Section
    badger: str  # file stem in manual/badgers
    fresh: Freshness


def inline(text: str) -> str:
    """Plain text with `code` spans; nothing else is formatting."""
    parts = escape(text).split("`")
    joined = "".join(f"<code>{p}</code>" if i % 2 else p for i, p in enumerate(parts))
    return "".join(_symbol(c) if c in _SYMBOLS else c for c in joined)


def _paragraphs(text: str) -> str:
    return "".join(f"<p>{inline(p.strip())}</p>" for p in text.split("\n\n") if p.strip())


def _cell(text: str, index: int) -> str:
    if text in _SYMBOLS:
        return f'<td class="sym">{_symbol(text)}</td>'
    for kind in ("yes", "no"):
        if text.startswith(f"{kind}:"):
            return f'<td><span class="pill {kind}">{inline(text[len(kind) + 1 :])}</span></td>'
    return f"<td>{inline(text)}</td>"


def _part(part: Part, root: Path) -> str:
    body = _part_body(part, root)
    if isinstance(part, Text | Items):
        return body
    return f"<div class='part'>{body}</div>"


def _part_body(part: Part, root: Path) -> str:
    head = f"<h2>{inline(part.heading)}</h2><p class='intro'>{inline(part.intro)}</p>"
    if isinstance(part, Text):
        return head + f"<div class='prose'>{_paragraphs(part.text)}</div>"
    if isinstance(part, Figure):
        source = (root / "manual" / "figures" / part.figure).resolve().as_uri()
        caption = f"<figcaption>{inline(part.caption)}</figcaption>" if part.caption else ""
        return head + f"<figure><img src='{source}'>{caption}</figure>"
    if isinstance(part, Table):
        symbolic = [all(row[i] in _SYMBOLS for row in part.rows) for i in range(len(part.columns))]
        cols = "".join(
            f"<th{' class=sym' if symbolic[i] else ''}>{inline(c)}</th>"
            for i, c in enumerate(part.columns)
        )
        rows = "".join(
            "<tr>" + "".join(_cell(cell, i) for i, cell in enumerate(row)) + "</tr>"
            for row in part.rows
        )
        key = f"<p class='key'>{inline(part.key)}</p>" if part.key else ""
        return head + f"<table><thead><tr>{cols}</tr></thead><tbody>{rows}</tbody></table>{key}"
    if isinstance(part, Items):
        items = "".join(f"<li>{inline(i)}</li>" for i in part.items)
        return head + f"<ul class='plain'>{items}</ul>"
    if isinstance(part, Steps):
        steps = "".join(f"<li><b>{inline(s.title)}</b>{inline(s.text)}</li>" for s in part.steps)
        return head + f"<ol class='steps'>{steps}</ol>"
    assert isinstance(part, Code)
    code = re.sub(
        r"(?m)^\((\d+)\) ?", lambda m: f'<b class="pin">{m.group(1)}</b>', escape(part.code)
    )
    notes = "".join(f"<li>{inline(n)}</li>" for n in part.notes)
    notes_html = f"<ol class='notes'>{notes}</ol>" if notes else ""
    return head + f"<div class='code'><pre>{code}</pre>{notes_html}</div>"


def _tag(kind: str, label: str) -> str:
    return f'<span class="tag {kind}"><i></i>{label}</span>'


def _section(page: Page, root: Path) -> str:
    s = page.section
    no = f"{s.number:02}"
    status = _tag("current", "Current") if page.fresh.current else _tag("revisit", "Needs revisit")
    badger = (root / "manual" / "badgers" / f"{page.badger}.svg").resolve().as_uri()
    quick = "".join(f"<li>{inline(q)}</li>" for q in s.quick)
    covers = " · ".join(escape(c) for c in s.covers)
    done = "".join(f"<li>{inline(d)}</li>" for d in s.done)
    use = "".join(
        f"<li><code>{escape(u.how)}</code><span>{inline(u.does)}</span></li>" for u in s.use
    )
    todo = (
        "".join(
            f"<li>{_tag(r.tag, 'Planned' if r.tag == 'planned' else 'Needs revisit')}"
            f"<span>{inline(r.text)}</span></li>"
            for r in s.revisit
        )
        or "<li><span></span><span class='none'>Nothing outstanding.</span></li>"
    )
    return f"""
<section class="section s{no}" id="s{no}">
  <div class="top"><span class="over">Section {no} · {escape(s.group)}</span>{status}</div>
  <h1 data-no="{no} · ">{inline(s.title)}</h1>
  <p class="strap">{inline(s.strap)}</p>
  <div class="hero">
    <img class="medallion" src="{badger}">
    <div>
      <p class="over">About</p>
      <p class="lede">{inline(s.about)}</p>
      <dl><dt>Status</dt><dd>{escape(page.fresh.summary)} {s.reviewed:%-d %b %Y}.</dd>
          <dt>Covers</dt><dd class="mono">{covers}</dd></dl>
    </div>
  </div>
  <div class="quick"><p class="over">If you read nothing else</p><ol>{quick}</ol></div>
  {"".join(_part(p, root) for p in s.parts)}
  <h2>What's been done</h2><p class="intro">Everything below is in the code today.</p>
  <ul class="done">{done}</ul>
  <h2>How to use it</h2><p class="intro">The few things you do with this part of the company.</p>
  <ul class="use">{use}</ul>
  <div class="todo"><p class="over">Needs revisiting</p>
    <p class="intro">Where this part of the company is thinner than it should be.</p>
    <ul>{todo}</ul></div>
</section>"""


def _ink(colour: str) -> str:
    return "#F7F5ED" if colour in DARK else "#2A2E23"


def _page_rules(pages: list[Page]) -> str:
    rules = []
    for page in pages:
        s = page.section
        no = f"{s.number:02}"
        ink = _ink(s.colour)
        rules.append(
            f".s{no} {{ page: s{no}; }} @page s{no} {{ @right-top {{ content: '{no}'; "
            f"background: {COLOURS[s.colour]}; color: {ink}; font: 500 10pt Fraunces; "
            "width: 9mm; height: 28mm; margin-top: 8mm; vertical-align: middle; "
            "text-align: center; border-radius: 3mm 0 0 3mm; } }"
        )
    return "\n".join(rules)


def html(pages: list[Page], root: Path, *, built: date) -> str:
    toc = "".join(
        f"<li><span class='no' style='background:{COLOURS[p.section.colour]};"
        f"color:{_ink(p.section.colour)}'>{p.section.number:02}</span>"
        f"<span class='t'><a href='#s{p.section.number:02}'><b>{inline(p.section.title)}</b></a>"
        f"<span>{inline(p.section.strap)}</span></span>"
        + (_tag("current", "Current") if p.fresh.current else _tag("revisit", "Needs revisit"))
        + f"<a class='pg' href='#s{p.section.number:02}'></a></li>"
        for p in pages
    )
    cover_svg = (ASSETS / "cover-badger.svg").as_uri()
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="{(ASSETS / "binder.css").as_uri()}">
<style>{_page_rules(pages)}</style></head><body>
<div class="cover"><div class="inner"><p class="over">Field manual</p>
  <h1>WorkForce<br>The Binder</h1>
  <p class="strap">How the company works, what has been built, and what still needs doing.</p></div>
  <img src="{cover_svg}">
  <p class="meta">Kept by the Archivist · Built {built:%-d %B %Y}</p></div>
<div class="contents"><p class="over">Contents</p><h1>In this binder</h1>
  <ul class="toc">{toc}</ul></div>
{"".join(_section(p, root) for p in pages)}
</body></html>"""


def pdf(document: str, out: Path) -> None:
    import weasyprint  # type: ignore[import-untyped,import-not-found,unused-ignore]  # only the binder needs it

    weasyprint.HTML(string=document, base_url=str(ASSETS)).write_pdf(out)
