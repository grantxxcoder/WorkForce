"""GitHub credentials: a GitHub App installation (preferred) or a static token."""

import time
from pathlib import Path
from typing import Protocol

import httpx
import jwt

from workforce.config import Settings

_JWT_LIFETIME_SECONDS = 540
_REFRESH_MARGIN_SECONDS = 300
_INSTALLATION_TOKEN_LIFETIME_SECONDS = 3600


class TokenProvider(Protocol):
    def token(self) -> str:
        """Return a token that is currently valid for the GitHub API and git over HTTPS."""
        ...


class StaticTokenProvider:
    def __init__(self, token: str) -> None:
        self._token = token

    def token(self) -> str:
        return self._token


class AppTokenProvider:
    """Mints short-lived installation tokens for a GitHub App and caches them."""

    def __init__(
        self,
        *,
        app_id: str,
        installation_id: str,
        private_key_pem: str,
        http: httpx.Client,
        api_url: str,
    ) -> None:
        self._app_id = app_id
        self._installation_id = installation_id
        self._private_key_pem = private_key_pem
        self._http = http
        self._api_url = api_url.rstrip("/")
        self._cached: str | None = None
        self._refresh_at = 0.0

    def token(self) -> str:
        if self._cached is None or time.time() >= self._refresh_at:
            self._cached = self._mint()
            lifetime = _INSTALLATION_TOKEN_LIFETIME_SECONDS - _REFRESH_MARGIN_SECONDS
            self._refresh_at = time.time() + lifetime
        return self._cached

    def _mint(self) -> str:
        now = int(time.time())
        claims = {"iat": now - 60, "exp": now + _JWT_LIFETIME_SECONDS, "iss": self._app_id}
        app_jwt = jwt.encode(claims, self._private_key_pem, algorithm="RS256")
        response = self._http.post(
            f"{self._api_url}/app/installations/{self._installation_id}/access_tokens",
            headers={"Authorization": f"Bearer {app_jwt}", "Accept": "application/vnd.github+json"},
        )
        response.raise_for_status()
        return str(response.json()["token"])


def build_token_provider(settings: Settings, http: httpx.Client) -> TokenProvider:
    if settings.github_app_id:
        key_path: Path | None = settings.github_app_private_key_path
        if not settings.github_app_installation_id or key_path is None:
            raise ValueError("GitHub App needs an installation id and a private key path")
        return AppTokenProvider(
            app_id=settings.github_app_id,
            installation_id=settings.github_app_installation_id,
            private_key_pem=key_path.read_text(),
            http=http,
            api_url=settings.github_api_url,
        )
    if settings.github_token:
        return StaticTokenProvider(settings.github_token)
    raise ValueError("No GitHub credentials configured; see secrets.env.example")
