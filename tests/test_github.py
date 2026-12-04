import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from workforce.github.auth import AppTokenProvider, StaticTokenProvider
from workforce.github.client import GitHubClient

API = "https://api.github.test"


def client(handler) -> GitHubClient:
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return GitHubClient(http, StaticTokenProvider("tok"), API)


def open_pr(github: GitHubClient) -> str:
    return github.open_pull_request(
        owner="acme", repo="demo", head="wf/a/task-1", base="main", title="T", body="B"
    )


def test_open_pull_request_returns_its_url():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/pulls"
        assert request.headers["Authorization"] == "Bearer tok"
        return httpx.Response(201, json={"html_url": "https://x/pull/1"})

    assert open_pr(client(handler)) == "https://x/pull/1"


def test_existing_open_pull_request_is_reused():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(422, json={"message": "Validation Failed"})
        assert request.url.params["head"] == "acme:wf/a/task-1"
        return httpx.Response(200, json=[{"html_url": "https://x/pull/2"}])

    assert open_pr(client(handler)) == "https://x/pull/2"


def test_app_token_is_minted_with_a_signed_jwt_and_cached():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app/installations/42/access_tokens"
        bearer = request.headers["Authorization"].removeprefix("Bearer ")
        claims = jwt.decode(bearer, key.public_key(), algorithms=["RS256"])
        calls.append(claims["iss"])
        return httpx.Response(201, json={"token": "installation-token"})

    provider = AppTokenProvider(
        app_id="1234",
        installation_id="42",
        private_key_pem=pem,
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        api_url=API,
    )
    assert provider.token() == "installation-token"
    assert provider.token() == "installation-token"
    assert calls == ["1234"]
