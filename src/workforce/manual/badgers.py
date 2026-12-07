"""Section medallions: the brand's engraved honey badger, framed and coloured.

There is one engraving, so variety comes from how it is framed (whole body, head,
stride), which way it faces, and the colours of the disc and the ink. New engravings
can be added as ``manual/badgers/*.svg``; any file there is used as it is.
"""

from pathlib import Path

_LOGO = (Path(__file__).parent / "assets" / "badger-logo.svg").read_text()
_INNER = _LOGO[_LOGO.index(">", _LOGO.index("<svg")) + 1 : _LOGO.rindex("</svg>")]
_WIDTH = 767.41

FRAMES = {
    "full": "-100 -140 967 913",
    "portrait": "330 -40 450 450",
    "stride": "-20 120 640 640",
}
INK, BONE = "#2A2E23", "#F7F5ED"
# Disc colours from the Smart Operator palette, each with the ink that reads on it.
DISCS = [
    ("#A7B08A", INK),  # Sage
    ("#E4DEC7", INK),  # Bone 3
    ("#B86B3F", BONE),  # Clay
    ("#5A6048", BONE),  # Olive
    ("#C48B2B", INK),  # Amber
    ("#3E4433", BONE),  # Moss
    ("#EFEAD9", INK),  # Bone 2
    ("#8E3B1A", BONE),  # Rust
]
COUNT = 20


def medallion(disc: str, ink: str, frame: str, *, mirror: bool = False) -> str:
    flip = f' transform="translate({_WIDTH} 0) scale(-1 1)"' if mirror else ""
    rings = "".join(
        f'<circle cx="100" cy="100" r="{r}" fill="none" stroke="{ink}" stroke-opacity=".16" '
        f'stroke-width="{0.9 if r < 60 else 0.6}"/>'
        for r in range(8, 100, 7)
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="200" height="200">'
        '<defs><clipPath id="disc"><circle cx="100" cy="100" r="99"/></clipPath></defs>'
        f'<circle cx="100" cy="100" r="99" fill="{disc}"/>{rings}'
        '<g clip-path="url(#disc)">'
        f'<svg viewBox="{FRAMES[frame]}" width="200" height="200" '
        'preserveAspectRatio="xMidYMid meet">'
        f'<g fill="{ink}"{flip}>{_INNER}</g></svg></g>'
        '<circle cx="100" cy="100" r="98.5" fill="none" stroke="#2A2E23" stroke-opacity=".18"/>'
        "</svg>\n"
    )


def variants() -> list[str]:
    """Twenty medallions; neighbours always differ in colour and in framing."""
    frames = list(FRAMES)
    return [
        medallion(
            *DISCS[index % len(DISCS)],
            frames[index % len(frames)],
            mirror=(index // len(frames)) % 2 == 1,
        )
        for index in range(COUNT)
    ]


def write_all(folder: Path) -> list[Path]:
    """Write the generated medallions as 01.svg to 20.svg, keeping any already there."""
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for number, svg in enumerate(variants(), start=1):
        path = folder / f"{number:02}.svg"
        if not path.exists():
            path.write_text(svg)
            written.append(path)
    return written


def available(folder: Path) -> list[str]:
    """Every medallion in the folder, by file stem."""
    return sorted(path.stem for path in folder.glob("*.svg"))
