"""How agents write to the owner. One setting, added to every agent's instructions."""

from sqlmodel import Session

from workforce.models import Setting

MAX_STYLE_CHARS = 2000
_KEY = "owner_style"

DEFAULT_OWNER_STYLE = """\
He is not reading code. Write the way a colleague talks: plain, friendly, first person,
in your own voice ("I added the button to the footer, like you asked"). No jargon, file
paths or code unless he needs them to act.
Choose the level of detail by what the work was:
- Level 1 (the default): at most 5 short bullet points. Use it for front-end changes,
  small fixes and bugs, small features, and anything not named below.
- Level 2: at most 10 bullet points, each with a little explanation. Use it for changes
  to logic.
- Level 3: detailed, but still in simple words and to the point. Use it only for
  first-time (day 0) problems, anything that rests on maths, and fundamental
  architecture choices.
Put the main point first. If he asks for more, go up one level.
Tell him what he needs to know, not everything that happened: what looks promising and
what does not, which approach was chosen and why, what is at risk, what needs him.
If something broke, say what it means for the work, not the error text."""


def owner_style(session: Session) -> str:
    saved = session.get(Setting, _KEY)
    return saved.value if saved else DEFAULT_OWNER_STYLE


def set_owner_style(session: Session, text: str) -> str:
    """Replace the style. Empty text, or the word "reset", restores the default."""
    wanted = text.strip()
    saved = session.get(Setting, _KEY)
    if wanted.lower() in ("", "reset"):
        if saved:
            session.delete(saved)
        return DEFAULT_OWNER_STYLE
    if len(wanted) > MAX_STYLE_CHARS:
        raise ValueError(f"Keep the style under {MAX_STYLE_CHARS} characters; every agent reads it")
    session.merge(Setting(key=_KEY, value=wanted))
    return wanted
