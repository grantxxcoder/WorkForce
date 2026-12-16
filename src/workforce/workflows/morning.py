"""The morning brief: when asked for, and daily at the owner's hour if he turned that on.

The clock is checked by code."""

import logging
from collections.abc import Callable
from datetime import datetime, time, timedelta
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Engine
from sqlmodel import Session

from workforce import brief
from workforce.agents.prompts import morning_prompt
from workforce.agents.protocol import MorningPoints
from workforce.chain import ChainOfCommand
from workforce.db import session_scope
from workforce.models import Notification, Setting, utcnow
from workforce.workflows.base import Job, Staff, load_actor

log = logging.getLogger(__name__)
_LAST = "morning_brief_last"  # the day the latest brief was for
_SINCE = "morning_brief_since"  # the moment it covered up to
_WANTED = "morning_brief_wanted"  # set when the owner asks for one now


def ask_for_one_now(session: Session) -> None:
    session.merge(Setting(key=_WANTED, value="yes"))


class Morning:
    def __init__(
        self,
        engine: Engine,
        staff: Staff,
        *,
        at: time,
        timezone: str,
        briefs_dir: Path,
        monthly_cap_usd: float = 0.0,
        daily: bool = True,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._engine, self._staff, self._folder = engine, staff, briefs_dir
        self._at, self._zone = at, ZoneInfo(timezone)
        self._cap, self._clock, self._daily = monthly_cap_usd, clock, daily

    def pending(self, session: Session) -> list[Job]:
        local = self._clock().astimezone(self._zone)
        today = local.date().isoformat()
        asked = session.get(Setting, _WANTED) is not None
        last = session.get(Setting, _LAST)
        due = self._daily and local.time() >= self._at and (last is None or last.value != today)
        if not (due or asked):
            return []
        captain = ChainOfCommand(session).captain()
        run = partial(self.run, today)
        return [Job(f"morning:{today}", captain.id if captain else None, run)]

    def run(self, today: str) -> None:
        """Never raises, and never tries the same morning twice."""
        now = self._clock()
        with session_scope(self._engine) as session:
            asked = session.get(Setting, _WANTED)
            marked = session.get(Setting, _SINCE)
            since = datetime.fromisoformat(marked.value) if marked else now - timedelta(days=1)
            facts = brief.gather(session, since, monthly_cap_usd=self._cap)
            captain = ChainOfCommand(session).captain()
            actor = load_actor(session, captain.id) if captain and captain.id else None
            if asked is not None:
                session.delete(asked)
            session.merge(Setting(key=_LAST, value=today))
            session.merge(Setting(key=_SINCE, value=now.isoformat()))
        owner = self._staff.deps.owner_name
        key = f"morning:{today}:{now.isoformat()}"
        if facts.quiet:
            # Nothing to weigh up, so nobody is asked and no report is made.
            self._send(key, brief.chat_text(owner, [brief.QUIET], attached=False), "")
            return
        points = brief.fallback_bullets(facts)
        try:
            if actor is not None:
                points = (
                    self._staff.consult(
                        actor,
                        morning_prompt(facts.as_text(), owner=owner),
                        MorningPoints,
                        about=f"morning:{today}",
                        model=self._staff.deps.chat_model,
                    )
                    .require()
                    .points
                )
        except Exception:
            log.exception("The Captain could not pick the morning points; using the first few")
        attachment = ""
        try:
            local = now.astimezone(self._zone)
            path = self._folder / f"brief-{today}.pdf"
            brief.render_pdf(
                path,
                title="WorkForce morning brief",
                date=f"{local:%A} {local.day} {local:%B %Y}",
                bullets=points,
                facts=facts,
            )
            attachment = str(path)
        except Exception:
            log.exception("The morning brief could not be laid out; sending the points alone")
        self._send(key, brief.chat_text(owner, points, attached=bool(attachment)), attachment)

    def _send(self, key: str, text: str, attachment: str) -> None:
        with session_scope(self._engine) as session:
            session.add(Notification(dedupe_key=key, text=text, attachment=attachment, urgent=True))
