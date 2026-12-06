"""The three Discord calls the workforce needs. Plain HTTPS polling: nothing is exposed."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

_MAX_MESSAGE_CHARS = 1900  # Discord's limit is 2000
_PAGE = 50


@dataclass(frozen=True)
class Incoming:
    message_id: int
    author_id: int
    text: str
    reply_to_message_id: int | None


class DiscordError(RuntimeError):
    pass


class DiscordClient:
    def __init__(
        self, http: httpx.Client, token: str, api_url: str = "https://discord.com/api/v10"
    ) -> None:
        self._http = http
        self._base = api_url
        self._headers = {"Authorization": f"Bot {token}"}

    def open_conversation(self, user_id: int) -> int:
        """The private channel between the bot and one person. Safe to call repeatedly."""
        channel = self._call("POST", "/users/@me/channels", json={"recipient_id": str(user_id)})
        return int(channel["id"])

    def recent(self, channel_id: int, *, after: int | None = None) -> list[Incoming]:
        """Up to the latest 50 messages, oldest first; only those after ``after`` if given."""
        params: dict[str, str | int] = {"limit": _PAGE}
        if after is not None:
            params["after"] = str(after)
        found = self._call("GET", f"/channels/{channel_id}/messages", params=params)
        incoming = [
            Incoming(
                message_id=int(message["id"]),
                author_id=int((message.get("author") or {}).get("id", 0)),
                text=message.get("content") or "",
                reply_to_message_id=_referenced(message),
            )
            for message in found
        ]
        return sorted(incoming, key=lambda message: message.message_id)

    def send_message(self, channel_id: int, text: str) -> int:
        """Send plain text, split if long. Returns the id of the first message sent."""
        chunks = [
            text[start : start + _MAX_MESSAGE_CHARS]
            for start in range(0, len(text), _MAX_MESSAGE_CHARS)
        ] or [""]
        ids = [
            self._call("POST", f"/channels/{channel_id}/messages", json={"content": chunk})["id"]
            for chunk in chunks
        ]
        return int(ids[0])

    def send_file(self, channel_id: int, text: str, file: Path) -> int:
        """Send a message with one file attached. Returns the message's id."""
        payload = {"content": text[:_MAX_MESSAGE_CHARS]}
        with file.open("rb") as handle:
            sent = self._call(
                "POST",
                f"/channels/{channel_id}/messages",
                data={"payload_json": json.dumps(payload)},
                files={"files[0]": (file.name, handle, "application/octet-stream")},
            )
        return int(sent["id"])

    def _call(self, method: str, path: str, **options: Any) -> Any:
        response = self._http.request(
            method, f"{self._base}{path}", headers=self._headers, timeout=30, **options
        )
        if response.status_code >= 400:
            raise DiscordError(
                f"Discord {method} {path} failed: {response.status_code} {_reason(response)}"
            )
        return response.json()


def _reason(response: httpx.Response) -> str:
    """Discord's own explanation, which never contains the token."""
    try:
        body = response.json()
    except ValueError:
        return ""
    return f"{body.get('message', '')} (code {body.get('code', '?')})"


def _referenced(message: dict[str, Any]) -> int | None:
    reference = (message.get("message_reference") or {}).get("message_id")
    return int(reference) if reference else None
