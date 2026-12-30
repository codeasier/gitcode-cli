import json
from urllib.parse import parse_qs

import httpx
import pytest

from gitcode_cli import oauth_pkce as pkce
from gitcode_cli.errors import AuthError
from gitcode_cli.oauth_identity import OAuthIdentity


@pytest.mark.parametrize("case", ["success", "wrong-account", "wrong-scope", "redirect", "malformed"])
def test_token_form(monkeypatch, case, caplog):
    identity = OAuthIdentity("subject", "alice")
    form = {"grant_type": "authorization_code", "client_id": "test-app", "code": "test-code", "code_verifier": "v" * 43}
    requests = []

    def handle(request):
        requests.append(request)
        data = {
            "access_token": "synthetic-access",
            "refresh_token": "synthetic-refresh",
            "expires_in": 3600,
            "scope": "other" if case == "wrong-scope" else "profile",
        }
        raw = b"synthetic-error" if case == "malformed" else json.dumps(data).encode()
        return httpx.Response(302 if case == "redirect" else 200, stream=httpx.ByteStream(raw))

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(pkce, "verify_oauth_identity", lambda token: identity)
    expected = OAuthIdentity("other", "alice") if case == "wrong-account" else identity
    if case == "success":
        assert pkce.exchange(form, frozenset({"profile"}), expected).identity == identity
    else:
        with pytest.raises(AuthError) as exc:
            pkce.exchange(form, frozenset({"profile"}), expected)
        assert "synthetic" not in str(exc.value)
    (request,) = requests
    assert request.method == "POST" and str(request.url) == "https://gitcode.com/oauth/token"
    assert parse_qs(request.content.decode(), keep_blank_values=True) == {k: [v] for k, v in form.items()}
    assert "synthetic" not in caplog.text
