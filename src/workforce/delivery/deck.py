"""Slides written by agents as plain text, built into a PowerPoint file by the system.

Agents cannot produce a .pptx themselves, and should not: they write the words in a small
fixed format, and this module, which no agent can change, does the layout.

    # Slide title
    - A point
      - A detail under it
    Notes:
    What the speaker says.
    ---
    # Next slide
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Inches, Pt

_BREAK = re.compile(r"^\s*---+\s*$", re.MULTILINE)
_NOTES = re.compile(r"^\s*(speaker\s+)?notes\s*:\s*", re.IGNORECASE)
_BULLET = re.compile(r"^(\s*)[-*•]\s+(.*)$")
_INK, _MUTED, _ACCENT, _PAPER = "1F2A24", "5F6B63", "3E6B52", "FBF9F2"
_WIDTH, _HEIGHT = Inches(13.333), Inches(7.5)


class DeckError(ValueError):
    """The slide text cannot be built; the message says which file and why."""


@dataclass(frozen=True)
class Slide:
    title: str
    points: tuple[tuple[int, str], ...] = ()  # (level, text): 0 is a point, 1 a detail
    subtitle: str = ""
    notes: str = ""


@dataclass
class Deck:
    slides: list[Slide] = field(default_factory=list)

    @property
    def title(self) -> str:
        return self.slides[0].title if self.slides else "Presentation"

    @property
    def without_notes(self) -> int:
        return sum(not slide.notes for slide in self.slides)


def parse(files: list[tuple[str, str]]) -> Deck:
    """Read slide files in the order given. Each is (name, text)."""
    deck = Deck()
    for name, text in files:
        for number, chunk in enumerate(_BREAK.split(text), start=1):
            if chunk.strip():
                deck.slides.append(_slide(chunk, f"{name}, slide {number}"))
    if not deck.slides:
        raise DeckError("There are no slides: no slide file has any content")
    return deck


def _slide(chunk: str, where: str) -> Slide:
    title, subtitle, notes = "", [], []
    points: list[tuple[int, str]] = []
    in_notes = False
    for raw in chunk.splitlines():
        line = raw.rstrip()
        if in_notes:
            notes.append(line.strip())
        elif _NOTES.match(line):
            in_notes = True
            notes.append(_NOTES.sub("", line).strip())
        elif line.startswith("#"):
            if title:
                raise DeckError(f"{where} has two titles; separate slides with a line of ---")
            title = line.lstrip("#").strip()
        elif bullet := _BULLET.match(line):
            points.append((1 if len(bullet.group(1)) >= 2 else 0, bullet.group(2).strip()))
        elif line.strip():
            subtitle.append(line.strip())
    if not title:
        raise DeckError(f"{where} has no title; a slide starts with a line such as '# Title'")
    spoken = "\n".join(notes).strip()
    return Slide(title, tuple(points), " ".join(subtitle), spoken)


def build(deck: Deck, path: Path) -> Path:
    """Write the deck as a 16:9 PowerPoint file with its speaker notes."""
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = _WIDTH, _HEIGHT
    blank = presentation.slide_layouts[6]
    for number, slide in enumerate(deck.slides, start=1):
        page = presentation.slides.add_slide(blank)
        page.background.fill.solid()
        page.background.fill.fore_color.rgb = RGBColor.from_string(_PAPER)
        if slide.points:
            _content(page, slide)
        else:
            _cover(page, slide)
        _text(page, str(number), Inches(12.2), Inches(6.95), Inches(0.8), Inches(0.35),
              size=11, colour=_MUTED, align=PP_ALIGN.RIGHT)  # fmt: skip
        if slide.notes:
            page.notes_slide.notes_text_frame.text = slide.notes
    path.parent.mkdir(parents=True, exist_ok=True)
    presentation.save(str(path))
    return path


def notes_document(deck: Deck) -> str:
    """The speaker notes on their own, slide by slide, for reading or printing."""
    parts = [f"{deck.title}\nSpeaker notes\n"]
    for number, slide in enumerate(deck.slides, start=1):
        parts.append(f"Slide {number}: {slide.title}\n{slide.notes or '(no notes)'}\n")
    return "\n".join(parts)


def _cover(page: Any, slide: Slide) -> None:
    _bar(page, Inches(0.9), Inches(2.55), Inches(0.14), Inches(1.9))
    _text(page, slide.title, Inches(1.3), Inches(2.3), Inches(10.8), Inches(1.8),
          size=40, bold=True, anchor=MSO_ANCHOR.BOTTOM)  # fmt: skip
    if slide.subtitle:
        _text(page, slide.subtitle, Inches(1.3), Inches(4.2), Inches(10.8), Inches(1.2),
              size=20, colour=_MUTED)  # fmt: skip


def _content(page: Any, slide: Slide) -> None:
    _text(page, slide.title, Inches(0.8), Inches(0.5), Inches(11.7), Inches(1.1),
          size=30, bold=True, anchor=MSO_ANCHOR.BOTTOM)  # fmt: skip
    _bar(page, Inches(0.8), Inches(1.7), Inches(1.4), Inches(0.07))
    frame = page.shapes.add_textbox(Inches(0.8), Inches(2.0), Inches(11.7), Inches(4.7)).text_frame
    frame.word_wrap = True
    length = sum(len(text) for _, text in slide.points)
    size = 24 if length < 260 and len(slide.points) <= 5 else 20 if length < 480 else 16
    for index, (level, text) in enumerate(slide.points):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        run = paragraph.add_run()
        run.text = ("-  " if level else "•  ") + text
        run.font.size = Pt(size - 3 if level else size)
        run.font.color.rgb = RGBColor.from_string(_MUTED if level else _INK)
        paragraph.level = level
        paragraph.space_after = Pt(6 if level else 12)


def _bar(page: Any, left: Emu, top: Emu, width: Emu, height: Emu) -> None:
    bar = page.shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, height)
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor.from_string(_ACCENT)
    bar.line.fill.background()


def _text(page: Any, text: str, left: Emu, top: Emu, width: Emu, height: Emu, *, size: int,
          bold: bool = False, colour: str = _INK, align: PP_ALIGN = PP_ALIGN.LEFT,
          anchor: MSO_ANCHOR = MSO_ANCHOR.TOP) -> None:  # fmt: skip
    frame = page.shapes.add_textbox(left, top, width, height).text_frame
    frame.word_wrap, frame.vertical_anchor = True, anchor
    paragraph = frame.paragraphs[0]
    paragraph.alignment = align
    run = paragraph.add_run()
    run.text = text
    run.font.size, run.font.bold = Pt(size), bold
    run.font.color.rgb = RGBColor.from_string(colour)
