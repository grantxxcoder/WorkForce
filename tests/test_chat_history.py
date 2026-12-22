from datetime import UTC, datetime, timedelta

from sqlmodel import Session

from workforce.models import ChatMessage, ChatStatus
from workforce.workflows import briefing
from workforce.workflows.briefing import CHAT_HISTORY_LIMIT, same_day


def local(day: int, hour: int, minute: int = 0) -> datetime:
    """A moment on June ``day`` 2026 by the server's own clock, as the database keeps it (UTC)."""
    return datetime(2026, 6, day, hour, minute).astimezone().astimezone(UTC)


def say(
    session: Session,
    when: datetime,
    text: str = "q",
    *,
    agent_id: int | None = None,
    status: ChatStatus = ChatStatus.ANSWERED,
) -> ChatMessage:
    chat = ChatMessage(
        text=text, reply=f"re {text}", status=status, agent_id=agent_id, created_at=when
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def test_same_day_exchange_is_included_with_its_reply(engine):
    with Session(engine) as session:
        say(session, local(10, 9), "morning")
        new = say(session, local(10, 15), "now", status=ChatStatus.OPEN)
        assert briefing._earlier(session, new) == [("morning", "re morning")]


def test_previous_day_is_excluded(engine):
    with Session(engine) as session:
        say(session, local(9, 22), "yesterday")
        new = say(session, local(10, 8), "now", status=ChatStatus.OPEN)
        assert briefing._earlier(session, new) == []


def test_first_message_has_no_history(engine):
    with Session(engine) as session:
        new = say(session, local(10, 8), "first", status=ChatStatus.OPEN)
        assert briefing._earlier(session, new) == []


def test_only_the_latest_exchanges_up_to_the_limit_oldest_first(engine):
    total = CHAT_HISTORY_LIMIT + 5
    with Session(engine) as session:
        start = local(10, 0, 1)
        for n in range(total):
            say(session, start + timedelta(minutes=n), f"m{n}")
        new = say(session, local(10, 23), "now", status=ChatStatus.OPEN)
        got = briefing._earlier(session, new)
        assert [text for text, _ in got] == [
            f"m{n}" for n in range(total - CHAT_HISTORY_LIMIT, total)
        ]


def test_other_agents_never_appear_and_do_not_use_the_cap(engine, ids):
    with Session(engine) as session:
        say(session, local(10, 8), "captain talk")
        for n in range(CHAT_HISTORY_LIMIT + 3):
            say(session, local(10, 9, n), f"lead{n}", agent_id=ids.lena)
        new = say(session, local(10, 12), "now", status=ChatStatus.OPEN)
        assert briefing._earlier(session, new) == [("captain talk", "re captain talk")]
        lead_new = say(session, local(10, 13), "now", agent_id=ids.lena, status=ChatStatus.OPEN)
        got = briefing._earlier(session, lead_new)
        assert len(got) == CHAT_HISTORY_LIMIT
        assert all(text.startswith("lead") for text, _ in got)


def test_open_and_failed_messages_are_excluded(engine):
    with Session(engine) as session:
        say(session, local(10, 8), "open", status=ChatStatus.OPEN)
        say(session, local(10, 9), "failed", status=ChatStatus.FAILED)
        say(session, local(10, 10), "good")
        new = say(session, local(10, 12), "now", status=ChatStatus.OPEN)
        assert briefing._earlier(session, new) == [("good", "re good")]


def test_midnight_splits_days_by_local_date():
    assert not same_day(local(9, 23, 59), local(10, 0, 1))
    assert same_day(local(10, 0, 0), local(10, 23, 59))


def test_naive_datetimes_count_as_utc():
    aware = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    assert same_day(aware.replace(tzinfo=None), aware)
