"""X OAuth uses the current api.x.com and x.com hosts."""

from gaius.auth.x_oauth import AUTHORIZE_URL, TOKEN_URL, USERS_ME_URL, XOAuthConfig, get_authorization_url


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
    assert verifier


def test_token_and_user_hosts() -> None:
    assert TOKEN_URL == "https://api.x.com/2/oauth2/token"
    assert USERS_ME_URL == "https://api.x.com/2/users/me"
    assert AUTHORIZE_URL.startswith("https://x.com/")
