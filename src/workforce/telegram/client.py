"""The two Telegram Bot API calls the workforce needs. Long polling: nothing is exposed."""

from dataclasses import dataclass
from typing import Any

import httpx

_MAX_MESSAGE_CHARS = 4000  # Telegram's limit is 4096


@dataclass(frozen=True)
class Incoming:
    update_id: int
    chat_id: int
    text: str
    reply_to_message_id: int | None


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    def __init__(
        self, http: httpx.Client, token: str, api_url: str = "https://api.telegram.org"
    ) -> None:
        self._http = http
        self._base = f"{api_url}/bot{token}"

    def get_updates(self, *, offset: int, timeout: int) -> list[Incoming]:
        """Wait up to ``timeout`` seconds for new text messages after ``offset``."""
        result = self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout, "allowed_updates": ["message"]},
            read_timeout=timeout + 10,
        )
        incoming: list[Incoming] = []
        for update in result:
            message = update.get("message") or {}
            reply_to = message.get("reply_to_message") or {}
            incoming.append(
                Incoming(
                    update_id=update["update_id"],
                    chat_id=(message.get("chat") or {}).get("id", 0),
                    text=message.get("text") or "",
                    reply_to_message_id=reply_to.get("message_id"),
                )
            )
        return incoming

    def send_message(self, chat_id: int, text: str) -> int:
        """Send plain text, split if long. Returns the id of the first message sent."""
        chunks = [
            text[start : start + _MAX_MESSAGE_CHARS]
            for start in range(0, len(text), _MAX_MESSAGE_CHARS)
        ] or [""]
        ids = [
            self._call("sendMessage", {"chat_id": chat_id, "text": chunk})["message_id"]
            for chunk in chunks
        ]
        return int(ids[0])

    def _call(self, method: str, payload: dict[str, object], read_timeout: float = 30) -> Any:
        response = self._http.post(f"{self._base}/{method}", json=payload, timeout=read_timeout)
        body = response.json()
        if not body.get("ok"):
            raise TelegramError(f"Telegram {method} failed: {body.get('description', body)}")
        return body["result"]
