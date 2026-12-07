"""The small slice of the GitHub REST API the workforce needs."""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import httpx

from workforce.github.auth import TokenProvider

_OK = 200
_UNPROCESSABLE = 422
_PR_URL = re.compile(r"/([^/]+)/([^/]+)/pull/(\d+)")


class ChecksState(StrEnum):
    """Where a pull request's own checks stand, as GitHub reports them."""

    WAITING = "waiting"  # queued or still running
    PASSED = "passed"
    FAILED = "failed"
    NONE = "none"  # the repository runs no checks on a pull request


@dataclass(frozen=True)
class ChecksVerdict:
    state: ChecksState
    report: str = ""  # for a failure: which checks, and where to read the output


_BAD = frozenset({"failure", "timed_out", "action_required", "cancelled", "stale"})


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

    def checks_on(self, pr_url: str) -> ChecksVerdict:
        """What the repository's own checks say about the latest commit of a pull request.

        Two calls: the pull request, for the commit its checks ran on, then that commit's
        check runs. A repository with no checks reports none, which is not a failure.
        """
        owner, repo, number = _parse_pr_url(pr_url)
        pull = self._get(f"/repos/{owner}/{repo}/pulls/{number}")
        head = str(pull.get("head", {}).get("sha", ""))
        if not head:
            raise GitHubError(f"Pull request {number} has no commit to check")
        runs = self._get(f"/repos/{owner}/{repo}/commits/{head}/check-runs").get("check_runs", [])
        if not runs:
            return ChecksVerdict(ChecksState.NONE)
        if any(run.get("status") != "completed" for run in runs):
            return ChecksVerdict(ChecksState.WAITING)
        failed = sorted(str(run.get("name", "?")) for run in runs if run.get("conclusion") in _BAD)
        if not failed:
            return ChecksVerdict(ChecksState.PASSED)
        return ChecksVerdict(
            ChecksState.FAILED,
            f"{', '.join(failed)} failed on GitHub. Read the output under Checks on "
            f"{pr_url}, put it right and report again.",
        )

    def _get(self, path: str) -> dict[str, Any]:
        response = self._http.get(f"{self._api_url}{path}", headers=self._headers())
        if not response.is_success:
            raise GitHubError(f"GitHub refused {path}: {response.status_code}")
        found = response.json()
        return found if isinstance(found, dict) else {}

    def open_pull_request_from(self, *, owner: str, repo: str, prefix: str) -> str | None:
        """An open pull request whose branch starts with ``prefix``, if there is one."""
        response = self._http.get(
            f"{self._api_url}/repos/{owner}/{repo}/pulls",
            headers=self._headers(),
            params={"state": "open", "per_page": 100},
        )
        response.raise_for_status()
        for pull in response.json():
            if str(pull["head"]["ref"]).startswith(prefix):
                return str(pull["html_url"])
        return None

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
