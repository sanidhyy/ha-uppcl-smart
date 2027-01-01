"""Unit tests for the UPPCL SMART API client."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import aiohttp
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from custom_components.uppcl_smart import auth
from custom_components.uppcl_smart.api import (
    UppclApiClient,
    UppclApiKeyError,
    UppclAuthError,
    UppclConnectionError,
    extract_cookie_session_expiry,
    extract_jwt_user_id,
    format_cookie_header,
    parse_cookie_header,
)


class _FakeHeaders:
    def __init__(self, set_cookies: list[str] | None = None) -> None:
        self._set_cookies = set_cookies or []

    def getall(
        self, name: str, default: tuple[str, ...] = ()
    ) -> list[str] | tuple[str, ...]:
        if name.lower() == "set-cookie":
            return self._set_cookies
        return default


class _FakeResponse:
    def __init__(
        self,
        status: int,
        payload: Any = None,
        set_cookies: list[str] | None = None,
    ) -> None:
        self.status = status
        self._payload = payload
        self.headers = _FakeHeaders(set_cookies)

    async def json(self, content_type: Any = None) -> Any:
        return self._payload

    async def text(self) -> str:
        if self._payload is None:
            return ""
        if isinstance(self._payload, str):
            return self._payload
        return json.dumps(self._payload)

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def _pop(self, method: str, url: str, kwargs: dict[str, Any]) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self._responses.pop(0)

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        return self._pop("POST", url, kwargs)

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        return self._pop(method, url, kwargs)


_CHALLENGE = {
    "algorithm": "SHA-256",
    "challenge": hashlib.sha256(b"test-salt7").hexdigest(),
    "salt": "test-salt",
    "signature": "test-signature",
    "maxnumber": 7,
}


def _client_with_api_key(
    session: _FakeSession, cookies: str = "", **kwargs: Any
) -> UppclApiClient:
    client = UppclApiClient(session, cookies, **kwargs)  # type: ignore[arg-type]
    client._api_key = "already-issued-key"
    client._api_key_renew_at = float("inf")
    return client


def test_parse_and_format_cookie_header() -> None:
    """Cookie attributes are ignored while auth cookies are preserved."""
    parsed = parse_cookie_header(
        "access=abc123; Path=/; HttpOnly; refresh=xyz=789; SameSite=Lax"
    )
    assert parsed == {"access": "abc123", "refresh": "xyz=789"}
    assert format_cookie_header(parsed) == "access=abc123; refresh=xyz=789"


def test_extract_jwt_user_id() -> None:
    """Extract userId from an unsigned test JWT payload."""
    raw = json.dumps({"userId": "user-1"}).encode()
    payload = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    token = f"hdr.{payload}.sig"
    assert extract_jwt_user_id(token) == "user-1"
    assert extract_jwt_user_id("not-a-jwt") is None


async def test_sign_in_sends_a_solved_challenge_and_sealed_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reuse the challenge on a key registration retry and retain both cookies."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setattr(
        auth, "UPPCL_SEAL_PUBLIC_KEY", base64.b64encode(public_key).decode()
    )

    session = _FakeSession(
        [
            _FakeResponse(200, _CHALLENGE),
            _FakeResponse(
                200, {"data": {"apiKey": "issued-key", "expiresInSeconds": 60}}
            ),
            _FakeResponse(200, _CHALLENGE),
            _FakeResponse(200),
            _FakeResponse(409, {"code": "ENC_KEY_UNKNOWN"}),
            _FakeResponse(200),
            _FakeResponse(
                200,
                {"data": {"expires": 2_000_000_000_000}},
                set_cookies=[
                    "jps_at_test=access; Path=/; Secure; HttpOnly",
                    "jps_rt_test=refresh; Path=/accounts/api/auth/refresh; Secure",
                ],
            ),
            _FakeResponse(200, {"data": [{"connectionId": "test-meter"}]}),
            _FakeResponse(200, {"data": {"expires": 2_000_000_001_000}}),
        ]
    )
    client = UppclApiClient(session, "")  # type: ignore[arg-type]

    await client.async_login("test-user", "test-password")
    bootstrap_challenge, bootstrap, login_challenge = session.calls[:3]
    assert bootstrap["url"].endswith("/bootstrap/api/auth-session/init")
    assert "apikey" not in bootstrap_challenge["headers"]
    assert "apikey" not in bootstrap["headers"]
    assert login_challenge["headers"]["apikey"] == "issued-key"
    first_registration, first_login, registration, login = session.calls[3:7]
    assert registration["json"]["kid"] != first_registration["json"]["kid"]
    assert login["headers"]["x-enc-kid"] == registration["json"]["kid"]
    assert registration["headers"]["apikey"] == "issued-key"
    assert login["headers"]["apikey"] == "issued-key"
    token = login["headers"]["captchatoken"]
    assert token == first_login["headers"]["captchatoken"]
    proof = json.loads(base64.b64decode(token))
    assert proof["number"] == 7
    assert proof["signature"] == _CHALLENGE["signature"]

    key = private_key.decrypt(
        base64.b64decode(registration["json"]["wrappedKey"]),
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()),
            algorithm=hashes.SHA256(),
            label=None,
        ),
    )
    plaintext = AESGCM(key).decrypt(
        base64.urlsafe_b64decode(login["json"]["iv"] + "=="),
        base64.urlsafe_b64decode(login["json"]["payload"] + "=="),
        None,
    )
    assert json.loads(plaintext) == {
        "username": "test-user",
        "password": "test-password",
        "roleType": "user",
    }
    assert client.session_expires_at == 2_000_000_000
    assert await client.async_get_sites() == [{"connectionId": "test-meter"}]
    assert session.calls[-1]["headers"]["Cookie"] == "jps_at_test=access"
    assert await client.async_refresh_session()
    assert "jps_rt_test=refresh" in session.calls[-1]["headers"]["Cookie"]
    assert session.calls[-1]["headers"]["apikey"] == "issued-key"
    assert all(call["allow_redirects"] is False for call in session.calls)


async def test_api_key_renews_for_existing_login_session() -> None:
    """Acquire fresh API credentials independently of the user session."""
    session = _FakeSession(
        [
            _FakeResponse(200, _CHALLENGE),
            _FakeResponse(
                200,
                {"data": {"apiKey": "new-key", "expiresInSeconds": 60}},
                set_cookies=["api-session=test; Secure; HttpOnly"],
            ),
            _FakeResponse(200, {"data": [{"connectionId": "CONN1"}]}),
        ]
    )
    client = _client_with_api_key(session, "access=existing")
    client._api_key_renew_at = 0

    assert await client.async_get_sites() == [{"connectionId": "CONN1"}]
    challenge, bootstrap, request = session.calls
    assert bootstrap["url"].endswith("/bootstrap/api/auth-session/init")
    assert all("apikey" not in call["headers"] for call in (challenge, bootstrap))
    assert request["headers"]["apikey"] == "new-key"
    assert parse_cookie_header(request["headers"]["Cookie"]) == {
        "api-session": "test",
        "access": "existing",
    }
    assert client.cookie_header == "access=existing"


async def test_refresh_on_401_and_persist_cookies() -> None:
    """Client retries once after refreshing expired cookies and persists updates."""
    saved: list[tuple[str, float | None]] = []

    async def on_update(cookie: str, expires: float | None) -> None:
        saved.append((cookie, expires))

    session = _FakeSession(
        [
            _FakeResponse(401, {"message": "expired"}),
            _FakeResponse(
                200,
                {"data": {"expires": 1800000000000}},
                set_cookies=["access=new_tok; Path=/; HttpOnly"],
            ),
            _FakeResponse(200, {"code": 200, "data": [{"connectionId": "CONN1"}]}),
        ]
    )
    client = _client_with_api_key(
        session,
        "access=old_tok; refresh=ref_tok",
        on_session_update=on_update,
    )
    sites = await client.async_get_sites("user-1")
    assert sites == [{"connectionId": "CONN1"}]
    assert "access=new_tok" in client.cookie_header
    assert "refresh=ref_tok" in client.cookie_header
    assert saved
    assert saved[-1][1] == pytest.approx(1800000000.0)
    # Redirects must remain disabled on cookie-bearing calls.
    assert all(call["allow_redirects"] is False for call in session.calls)


async def test_401_after_failed_refresh_raises_auth_error() -> None:
    """Raise UppclAuthError when refresh cannot recover the session."""
    session = _FakeSession(
        [
            _FakeResponse(401, {"message": "expired"}),
            _FakeResponse(401, {"message": "refresh expired"}),
        ]
    )
    client = _client_with_api_key(session, "access=old; refresh=dead")
    with pytest.raises(UppclAuthError):
        await client.async_get_sites("user-1")


async def test_redirect_is_rejected() -> None:
    """Never follow redirects carrying session cookies."""
    session = _FakeSession([_FakeResponse(302)])
    client = _client_with_api_key(session, "access=tok")
    with pytest.raises(UppclConnectionError):
        await client.async_get_sites("user-1")


async def test_invalid_api_key_is_reported_as_a_connection_error() -> None:
    """Surface key rejection from both site lookup and endpoint probes."""
    error = {"code": 400, "message": "Invalid API Key."}
    session = _FakeSession(
        [_FakeResponse(400, error), _FakeResponse(400, error), _FakeResponse(400)]
    )
    client = _client_with_api_key(session)

    with pytest.raises(UppclApiKeyError, match="integration API key"):
        await client.async_get_sites()
    assert client._api_key_renew_at == 0
    client._api_key_renew_at = float("inf")
    with pytest.raises(UppclApiKeyError, match="integration API key"):
        await client.async_probe("POST", "eventsummary/search")
    client._api_key_renew_at = float("inf")
    _, probe = await client.async_probe("POST", "eventsummary/search")
    assert not probe.ok
    assert probe.status == 400


async def test_login_distinguishes_api_key_rejection_from_bad_credentials() -> None:
    """Treat the login endpoint's API key error as an integration failure."""
    session = _FakeSession(
        [
            _FakeResponse(200),
            _FakeResponse(400, {"code": 400, "message": "Invalid API Key."}),
            _FakeResponse(200),
            _FakeResponse(401, {"message": "Invalid credentials"}),
        ]
    )
    client = UppclApiClient(session, "")  # type: ignore[arg-type]
    credentials = {"username": "test-user", "password": "test-password"}

    with pytest.raises(UppclApiKeyError, match="integration API key"):
        await client._async_submit_login({}, credentials)
    with pytest.raises(UppclAuthError, match="rejected the sign-in"):
        await client._async_submit_login({}, credentials)


async def test_probe_handles_204_and_404_gracefully() -> None:
    """Optional endpoints report redacted probe metadata without crashing."""
    session = _FakeSession(
        [
            _FakeResponse(204),
            _FakeResponse(404, {"message": "Not Found"}),
            _FakeResponse(200, {"data": [{"energyExportKWH": {"value": 8.57}}]}),
        ]
    )
    client = _client_with_api_key(session, "access=tok")

    data_204, probe_204 = await client.async_probe("POST", "site/solarTrend")
    assert data_204 is None
    assert probe_204.ok is True
    assert probe_204.status == 204

    data_404, probe_404 = await client.async_probe("POST", "device/search")
    assert data_404 is None
    assert probe_404.ok is False
    assert probe_404.error == "HTTP 404"

    data_ok, probe_ok = await client.async_probe("POST", "eventsummary/search")
    assert data_ok == [{"energyExportKWH": {"value": 8.57}}]
    assert probe_ok.ok is True
    assert probe_ok.item_count == 1
    assert probe_ok.keys == ["energyExportKWH"]
    assert "8.57" not in repr(probe_ok)
    assert isinstance(aiohttp.ClientTimeout(total=1), aiohttp.ClientTimeout)


def test_extract_cookie_session_expiry() -> None:
    """Extract ms/s session expiry from jps_session_* cookies."""
    assert extract_cookie_session_expiry(
        {"jps_session_jiourja": "1798369468170"}
    ) == pytest.approx(1798369468.17)
    assert extract_cookie_session_expiry(
        {"jps_session_user": "1798369468"}
    ) == pytest.approx(1798369468.0)
    assert extract_cookie_session_expiry({"other": "123"}) is None


async def test_get_sites_skips_user_search_and_keeps_default_tenant() -> None:
    """site/search is called directly without user/search."""
    session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "code": 200,
                    "data": [
                        {
                            "connectionId": "CONN1",
                            "tenantCode": "different-uuid",
                        }
                    ],
                },
            )
        ]
    )
    client = _client_with_api_key(
        session,
        "jps_at_jiourja=tok; jps_session_jiourja=1800000000000",
    )
    sites = await client.async_get_sites()
    assert len(sites) == 1
    assert len(session.calls) == 1
    assert session.calls[0]["url"].endswith("/site/search")
    tenant_hdr = session.calls[0]["headers"]["tenantid"]
    assert "b3ba0ab0-05bc-11f0-bf77-932b3a8bb3cd" in tenant_hdr
    assert client.session_expires_at == pytest.approx(1800000000.0)


async def test_optional_probe_401_does_not_raise_and_error_names_path() -> None:
    """Optional probe records HTTP 401 without raising; core probe names path."""
    session = _FakeSession(
        [
            _FakeResponse(401, {"message": "Invalid token"}),
            _FakeResponse(401, {"message": "refresh failed"}),
            _FakeResponse(401, {"message": "Invalid token"}),
            _FakeResponse(401, {"message": "refresh failed"}),
        ]
    )
    client = _client_with_api_key(session, "jps_at_jiourja=tok")
    data, probe = await client.async_probe("POST", "site/solarTrend")
    assert data is None
    assert probe.status == 401
    assert probe.ok is False

    with pytest.raises(UppclAuthError, match="eventsummary/aggregate"):
        await client.async_probe("POST", "eventsummary/aggregate", fail_on_auth=True)


async def test_landing_announcements_omits_types() -> None:
    """announcements/landing/search omits invalid types list."""
    session = _FakeSession([_FakeResponse(200, {"data": []})])
    client = _client_with_api_key(session, "jps_at_jiourja=tok")
    rows, probe = await client.async_get_landing_announcements("mvvnltwo")
    assert rows == []
    assert probe.ok is True
    assert "types" not in session.calls[0]["json"]
