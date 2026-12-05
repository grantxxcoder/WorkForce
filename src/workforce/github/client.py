"""The small slice of the GitHub REST API the workforce needs."""

import re

import httpx

from workforce.github.auth import TokenProvider

_OK = 200
_UNPROCESSABLE = 422
_PR_URL = re.compile(r"/([^/]+)/([^/]+)/pull/(\d+)")


class GitHubError(RuntimeError):
    pass


class GitHubClient:
    def __init__(self, http: httpx.Client, tokens: TokenProvider, api_url: str) -> None:
        self._http = http
        self._tokens = tokens
        self._api_url = api_url.rstrip("/")

    def open_pull_request(
        self, *, owner: str, repo: str, head: str, base: str, title: str, body: str
    ) -> str:
        """Open a pull request and return its URL. Reuses the open one if it already exists."""
        response = self._http.post(
            f"{self._api_url}/repos/{owner}/{repo}/pulls",
            headers=self._headers(),
            json={"head": head, "base": base, "title": title, "body": body},
        )
        if response.status_code == _UNPROCESSABLE:
            existing = self._find_open_pull_request(owner=owner, repo=repo, head=head)
            if existing is not None:
                return existing
        response.raise_for_status()
        return str(response.json()["html_url"])

    def update_pull_request_body(self, pr_url: str, body: str) -> None:
        """Replace a pull request's description."""
        owner, repo, number = _parse_pr_url(pr_url)
        response = self._http.patch(
            f"{self._api_url}/repos/{owner}/{repo}/pulls/{number}",
            headers=self._headers(),
            json={"body": body},
        )
        if not response.is_success:
            reason = response.json().get("message", response.text)
            raise GitHubError(f"GitHub refused to update pull request {number}: {reason}")

    def merge_pull_request(self, pr_url: str) -> None:
        """Squash-merge the pull request at ``pr_url``. Raises ``GitHubError`` if refused."""
        owner, repo, number = _parse_pr_url(pr_url)
        response = self._http.put(
            f"{self._api_url}/repos/{owner}/{repo}/pulls/{number}/merge",
            headers=self._headers(),
            json={"merge_method": "squash"},
        )
        if response.status_code != _OK:
            reason = response.json().get("message", response.text)
            raise GitHubError(f"GitHub refused to merge pull request {number}: {reason}")

    def _find_open_pull_request(self, *, owner: str, repo: str, head: str) -> str | None:
        response = self._http.get(
            f"{self._api_url}/repos/{owner}/{repo}/pulls",
            headers=self._headers(),
            params={"head": f"{owner}:{head}", "state": "open"},
        )
        response.raise_for_status()
        pulls = response.json()
        return str(pulls[0]["html_url"]) if pulls else None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._tokens.token()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }


def _parse_pr_url(pr_url: str) -> tuple[str, str, str]:
    match = _PR_URL.search(pr_url)
    if match is None:
        raise GitHubError(f"Not a pull request link: {pr_url}")
    owner, repo, number = match.groups()
    return owner, repo, number
