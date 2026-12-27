"""X OAuth uses the current api.x.com and x.com hosts."""

import asyncio
import base64

import httpx
import pytest

from gaius.auth.x_oauth import (
    AUTHORIZE_URL,
    TOKEN_URL,
    USERS_ME_URL,
    XOAuthConfig,
    XOAuthError,
    exchange_code_for_token,
    get_authorization_url,
    refresh_access_token,
)


def test_authorize_url_uses_the_current_host() -> None:
    config = XOAuthConfig(
        client_id="client",
        client_secret="secret",
        redirect_uri="https://gaius.zndx.org/x-callback",
        scopes=["bookmark.read", "users.read", "tweet.read", "offline.access"],
    )
    url, verifier = get_authorization_url("state-1", config)
    assert url.startswith("https://x.com/i/oauth2/authorize?")
    assert "redirect_uri=https%3A%2F%2Fgaius.zndx.org%2Fx-callback" in url
    assert "code_challenge_method=S256" in url
    assert "client_id=client" in url
    assert verifier


def test_token_and_user_hosts() -> None:
    assert TOKEN_URL == "https://api.x.com/2/oauth2/token"
    assert USERS_ME_URL == "https://api.x.com/2/users/me"
    assert AUTHORIZE_URL.startswith("https://x.com/")


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.content = b"{}"

    def json(self) -> dict:
        return self._payload

    @property
    def text(self) -> str:
        return str(self._payload)


class _FakeClient:
    captured: dict = {}

    def __init__(self, *_args, **_kwargs) -> None:
        pass

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *_args) -> None:
        return None

    async def post(self, url, data, headers, timeout):
        _FakeClient.captured = {
            "url": url,
            "data": dict(data),
            "headers": dict(headers),
            "timeout": timeout,
        }
        return _FakeResponse(200, {"access_token": "token", "token_type": "bearer"})


def _patch_client(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeClient.captured = {}
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr("gaius.auth.x_oauth.httpx.AsyncClient", _FakeClient)


def test_confidential_exchange_uses_basic_and_omits_client_id(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_client(monkeypatch)
    config = XOAuthConfig(
        client_id="client",
        client_secret="secret",
        redirect_uri="https://gaius.zndx.org/x-callback",
        scopes=["bookmark.read"],
        app="legacy",
    )
    asyncio.run(exchange_code_for_token("code-1", "verifier-1", config))
    sent = _FakeClient.captured
    assert sent["url"] == TOKEN_URL
    assert "client_id" not in sent["data"]
    assert sent["data"]["grant_type"] == "authorization_code"
    assert sent["data"]["code"] == "code-1"
    assert sent["data"]["code_verifier"] == "verifier-1"
    assert sent["data"]["redirect_uri"] == "https://gaius.zndx.org/x-callback"
    assert sent["headers"]["Authorization"] == "Basic " + base64.b64encode(b"client:secret").decode()


def test_confidential_refresh_uses_basic_and_omits_client_id(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_client(monkeypatch)
    config = XOAuthConfig(
        client_id="client",
        client_secret="secret",
        redirect_uri="https://gaius.zndx.org/x-callback",
        scopes=["bookmark.read"],
        app="xapi",
    )
    asyncio.run(refresh_access_token("refresh-1", config))
    sent = _FakeClient.captured
    assert "client_id" not in sent["data"]
    assert sent["data"] == {"refresh_token": "refresh-1", "grant_type": "refresh_token"}
    assert sent["headers"]["Authorization"].startswith("Basic ")


def test_public_exchange_sends_client_id_and_no_basic(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_client(monkeypatch)
    config = XOAuthConfig(
        client_id="public-client",
        client_secret=None,
        redirect_uri="https://gaius.zndx.org/x-callback",
        scopes=["bookmark.read"],
    )
    asyncio.run(exchange_code_for_token("code-1", "verifier-1", config))
    sent = _FakeClient.captured
    assert sent["data"]["client_id"] == "public-client"
    assert "Authorization" not in sent["headers"]


def test_from_env_xapi_reads_xapi_client_id(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Cfg:
        _raw = {
            "gaius.x_bookmarks": {
                "oauth_app": "xapi",
                "client_id": "legacy-id",
                "client_secret": "legacy-secret",
                "xapi_client_id": "xapi-id",
                "xapi_client_secret": "xapi-secret",
                "callback_url": "https://gaius.zndx.org/x-callback",
            }
        }

    monkeypatch.setattr("gaius.core.config.get_config", lambda: _Cfg())
    config = XOAuthConfig.from_env()
    assert config.app == "xapi"
    assert config.client_id == "xapi-id"
    assert config.client_secret == "xapi-secret"


def test_from_env_defaults_to_legacy_when_xapi_id_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Cfg:
        _raw = {
            "gaius.x_bookmarks": {
                "oauth_app": "",
                "client_id": "legacy-id",
                "client_secret": "legacy-secret",
                "xapi_client_id": "",
                "xapi_client_secret": "",
                "callback_url": "https://gaius.zndx.org/x-callback",
            }
        }

    monkeypatch.setattr("gaius.core.config.get_config", lambda: _Cfg())
    config = XOAuthConfig.from_env()
    assert config.app == "legacy"
    assert config.client_id == "legacy-id"


def test_from_env_missing_xapi_client_id_raises_noclient(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Cfg:
        _raw = {
            "gaius.x_bookmarks": {
                "oauth_app": "xapi",
                "client_id": "legacy-id",
                "client_secret": "legacy-secret",
                "xapi_client_id": "",
                "xapi_client_secret": "",
            }
        }

    monkeypatch.setattr("gaius.core.config.get_config", lambda: _Cfg())
    with pytest.raises(XOAuthError, match="X_API_CLIENT_ID") as raised:
        XOAuthConfig.from_env()
    assert raised.value.guru_code == "#XB.00000003.NOCLIENT"
