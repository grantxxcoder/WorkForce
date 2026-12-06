"""Sending a finished file to the owner by email."""

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

_TYPES = {
    ".pptx": ("application", "vnd.openxmlformats-officedocument.presentationml.presentation"),
    ".txt": ("text", "plain"),
}


class MailError(RuntimeError):
    pass


class Mailer(Protocol):
    def send(self, *, to: str, subject: str, body: str, attachments: list[Path]) -> None: ...


@dataclass(frozen=True)
class SmtpMailer:
    """Sends through an ordinary mail account, such as Gmail with an app password."""

    host: str
    port: int
    user: str
    password: str
    sender: str = ""

    def send(self, *, to: str, subject: str, body: str, attachments: list[Path]) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self.sender or self.user, to, subject
        message.set_content(body)
        for path in attachments:
            main, sub = _TYPES.get(path.suffix, ("application", "octet-stream"))
            message.add_attachment(
                path.read_bytes(), maintype=main, subtype=sub, filename=path.name
            )
        try:
            with smtplib.SMTP(self.host, self.port, timeout=30) as server:
                server.starttls(context=ssl.create_default_context())
                server.login(self.user, self.password)
                server.send_message(message)
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(f"{type(exc).__name__}: {exc}") from exc
