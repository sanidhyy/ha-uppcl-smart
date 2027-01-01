"""Async API client for the UPPCL SMART portal (uppcl.sem.jio.com)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import aiohttp

from .auth import new_seal_key, seal_body, solve_altcha
from .const import (
    ACCOUNTS_API_URL,
    BOOTSTRAP_API_URL,
    DEFAULT_TENANT_CODE,
    REQUEST_TIMEOUT_SECONDS,
    SESSION_DEFAULT_TTL_SECONDS,
    SESSION_REFRESH_MARGIN_SECONDS,
    USER_AGENT,
)

COOKIE_ATTRIBUTES = frozenset(
    {
        "path",
        "domain",
        "expires",
        "max-age",
        "secure",
        "httponly",
        "samesite",
        "priority",
        "partitioned",
    }
)

SessionCallback = Callable[[str, float | None], Awaitable[None]]


class UppclError(Exception):
    """Base error for UPPCL SMART API failures."""


class UppclAuthError(UppclError):
    """Raised when the UPPCL session is expired or rejected."""


class UppclConnectionError(UppclError):
    """Raised when UPPCL cannot be reached or returns a server error."""


class UppclApiKeyError(UppclConnectionError):
    """Raised when UPPCL rejects the integration's API key."""


def _raise_if_api_key_rejected(payload: Any) -> None:
    """Recognize UPPCL's explicit API key rejection."""
    message = payload.get("message") if isinstance(payload, dict) else None
    if isinstance(message, str) and message.strip().rstrip(".").casefold() == (
        "invalid api key"
    ):
        raise UppclApiKeyError("UPPCL rejected the integration API key")


@dataclass(slots=True)
class EndpointProbe:
    """Redacted metadata describing one API call result."""

    endpoint: str
    status: int | None
    ok: bool
    item_count: int | None = None
    keys: list[str] = field(default_factory=list)
    error: str | None = None


def parse_cookie_header(raw: str) -> dict[str, str]:
    """Parse a Cookie header string into a name/value mapping."""
    cookies: dict[str, str] = {}
    for chunk in raw.replace("\n", ";").split(";"):
        part = chunk.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or name.lower() in COOKIE_ATTRIBUTES:
            continue
        cookies[name] = value
    return cookies


def format_cookie_header(cookies: dict[str, str]) -> str:
    """Serialize a cookie mapping back into a Cookie header string."""
    return "; ".join(f"{name}={value}" for name, value in cookies.items())


def extract_cookie_session_expiry(cookies: dict[str, str]) -> float | None:
    """Extract session expiry (epoch seconds) from ``jps_session_*`` cookies."""
    for name, raw in cookies.items():
        if not name.startswith("jps_session_"):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if value <= 0:
            continue
        return value / 1000.0 if value > 1e12 else value
    return None


def extract_jwt_user_id(jwt_token: str | None) -> str | None:
    """Extract a user identifier from a JWT payload without verifying signatures."""
    if not jwt_token or jwt_token.count(".") < 2:
        return None
    payload_b64 = jwt_token.split(".", 2)[1]
    padding = "=" * (-len(payload_b64) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload_b64 + padding)
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("userId", "_id", "id", "sub"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _summarize_payload(data: Any) -> tuple[int | None, list[str]]:
    """Summarize payload shape (counts and keys only, never values)."""
    if isinstance(data, list):
        keys: list[str] = []
        for item in data:
            if isinstance(item, dict):
                keys = sorted(str(k) for k in item)
                break
        return len(data), keys
    if isinstance(data, dict):
        return 1, sorted(str(k) for k in data)
    if data is None:
        return 0, []
    return 1, []


class UppclApiClient:
    """HTTP client for UPPCL SMART sign-in and read-only telemetry."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookie_header: str,
        *,
        jwt: str | None = None,
        tenant_code: str = DEFAULT_TENANT_CODE,
        session_expires_at: float | None = None,
        on_session_update: SessionCallback | None = None,
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._cookies = parse_cookie_header(cookie_header)
        self._api_cookies: dict[str, str] = {}
        self._api_key: str | None = None
        self._api_key_renew_at = 0.0
        self._api_key_lock = asyncio.Lock()
        self._jwt = (jwt or "").strip() or None
        self._tenant_code = (tenant_code or DEFAULT_TENANT_CODE).strip()
        self._session_expires_at = (
            session_expires_at
            if session_expires_at is not None
            else extract_cookie_session_expiry(self._cookies)
        )
        self._on_session_update = on_session_update
        self._timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)

    @property
    def cookie_header(self) -> str:
        """Return the current serialized cookie header."""
        return format_cookie_header(self._cookies)

    @property
    def jwt(self) -> str | None:
        """Return the legacy JWT if the server issued one."""
        return self._jwt

    @property
    def session_expires_at(self) -> float | None:
        """Return the estimated session expiry epoch timestamp in seconds."""
        return self._session_expires_at

    @property
    def tenant_code(self) -> str:
        """Return the active tenant UUID used in request headers."""
        return self._tenant_code

    def set_tenant_code(self, tenant_code: str) -> None:
        """Update the tenant UUID used in request headers."""
        if tenant_code.strip():
            self._tenant_code = tenant_code.strip()

    def set_session_update_callback(self, callback: SessionCallback) -> None:
        """Register callback invoked whenever cookies or expiry update."""
        self._on_session_update = callback

    def _build_headers(
        self,
        *,
        tenant_code: str | None = None,
        sub_tenant_code: str | None = None,
        include_auth: bool = True,
        include_refresh_cookie: bool = False,
        include_api_key: bool = True,
    ) -> dict[str, str]:
        code = tenant_code or self._tenant_code or DEFAULT_TENANT_CODE
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": "https://uppcl.sem.jio.com",
            "Referer": "https://uppcl.sem.jio.com/uppclsmart/",
            "User-Agent": USER_AGENT,
            "tenantid": json.dumps({"isMultiLevel": True, "code": code}),
        }
        if include_api_key and self._api_key:
            headers["apikey"] = self._api_key
        if sub_tenant_code:
            headers["subTenantCode"] = sub_tenant_code
        cookies = dict(self._api_cookies)
        if include_auth:
            cookies.update(
                (name, value)
                for name, value in self._cookies.items()
                if include_refresh_cookie or not name.startswith("jps_rt_")
            )
            if self._jwt:
                headers["token"] = self._jwt
                headers["authorization"] = f"Bearer {self._jwt}"
        if cookies:
            headers["Cookie"] = format_cookie_header(cookies)
        return headers

    def _merge_set_cookies(
        self,
        response: aiohttp.ClientResponse,
        cookies: dict[str, str] | None = None,
    ) -> bool:
        """Merge Set-Cookie headers from a response into the in-memory jar."""
        if cookies is None:
            cookies = self._cookies
        changed = False
        for header_val in response.headers.getall("Set-Cookie", ()):
            first_pair = header_val.split(";", 1)[0].strip()
            if "=" not in first_pair:
                continue
            name, value = first_pair.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name or name.lower() in COOKIE_ATTRIBUTES:
                continue
            if value == "":
                continue
            if cookies.get(name) != value:
                cookies[name] = value
                changed = True
        return changed

    async def _persist_session(self) -> None:
        if self._on_session_update is not None:
            await self._on_session_update(self.cookie_header, self._session_expires_at)

    async def _async_challenge_proof(self, headers: dict[str, str]) -> str:
        """Complete a fresh UPPCL challenge using the existing sign-in client."""
        async with self._session.request(
            "GET",
            f"{ACCOUNTS_API_URL}/altcha/createAltCaptcha",
            headers=headers,
            timeout=self._timeout,
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise UppclConnectionError(
                    f"UPPCL challenge request failed (HTTP {response.status})"
                )
            challenge = await response.json(content_type=None)
        if not isinstance(challenge, dict):
            raise UppclConnectionError("UPPCL returned an invalid login challenge")
        return await asyncio.to_thread(solve_altcha, challenge)

    async def _async_ensure_api_key(self) -> None:
        """Get a short-lived API key from UPPCL before sending protected requests."""
        async with self._api_key_lock:
            if self._api_key and time.monotonic() < self._api_key_renew_at:
                return
            headers = self._build_headers(include_auth=False, include_api_key=False)
            headers["Cache-Control"] = "no-store"
            try:
                proof = await self._async_challenge_proof(headers)
                async with self._session.post(
                    f"{BOOTSTRAP_API_URL}/auth-session/init",
                    headers={**headers, "captchatoken": proof},
                    json={},
                    timeout=self._timeout,
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        raise UppclApiKeyError(
                            f"UPPCL API session initialization failed "
                            f"(HTTP {response.status})"
                        )
                    payload = await response.json(content_type=None)
                    data = payload.get("data") if isinstance(payload, dict) else None
                    if not isinstance(data, dict):
                        raise UppclApiKeyError("UPPCL did not issue an API session")
                    key = data.get("apiKey")
                    ttl = data.get("expiresInSeconds")
                    if (
                        not isinstance(key, str)
                        or not key.strip()
                        or not isinstance(ttl, int | float)
                        or not 0 < ttl < float("inf")
                    ):
                        raise UppclApiKeyError(
                            "UPPCL returned invalid API session data"
                        )
                    self._merge_set_cookies(response, self._api_cookies)
            except (aiohttp.ClientError, KeyError, TimeoutError, ValueError) as err:
                raise UppclApiKeyError(
                    "UPPCL API session initialization failed"
                ) from err
            self._api_key = key
            self._api_key_renew_at = time.monotonic() + ttl * 0.8

    async def async_login(self, username: str, password: str) -> None:
        """Sign in once with a fresh challenge and sealed credentials."""
        await self._async_ensure_api_key()
        headers = self._build_headers(include_auth=False)
        headers["Cache-Control"] = "no-store"
        try:
            proof = await self._async_challenge_proof(headers)
            await self._async_submit_login(
                {**headers, "captchatoken": proof},
                {"username": username, "password": password, "roleType": "user"},
            )
        except (aiohttp.ClientError, KeyError, TimeoutError, ValueError) as err:
            raise UppclConnectionError("UPPCL sign-in could not complete") from err

    async def _async_submit_login(
        self, headers: dict[str, str], credentials: dict[str, str]
    ) -> None:
        timeout = aiohttp.ClientTimeout(total=60)
        for attempt in range(2):
            kid, key, wrapped_key = await asyncio.to_thread(new_seal_key)
            async with self._session.post(
                f"{ACCOUNTS_API_URL}/crypto/session-key",
                headers=self._build_headers(include_auth=False),
                json={"kid": kid, "wrappedKey": wrapped_key},
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                if not 200 <= response.status < 300:
                    raise UppclConnectionError("UPPCL could not register the login key")

            async with self._session.post(
                f"{ACCOUNTS_API_URL}/auth/v2/login",
                headers={**headers, "x-enc-kid": kid},
                json=seal_body(key, credentials),
                timeout=timeout,
                allow_redirects=False,
            ) as response:
                if response.status == 409 and (
                    "ENC_KEY_UNKNOWN" in await response.text()
                ):
                    if attempt == 0:
                        continue
                    raise UppclConnectionError("UPPCL did not retain the login key")
                if response.status == 400:
                    try:
                        error = await response.json(content_type=None)
                    except ValueError:
                        error = None
                    _raise_if_api_key_rejected(error)
                if response.status in {400, 401, 403, 409, 422}:
                    raise UppclAuthError("UPPCL rejected the sign-in")
                if response.status != 200:
                    raise UppclConnectionError("UPPCL could not sign in")

                result = await response.json(content_type=None)
                data = result.get("data") if isinstance(result, dict) else None
                data = data if isinstance(data, dict) else {}
                token = data.get("token")
                self._jwt = token if isinstance(token, str) and token else None
                self._cookies.clear()
                self._merge_set_cookies(response)
                if not self._cookies and not self._jwt:
                    raise UppclAuthError("UPPCL did not issue a sign-in session")

                expires = data.get("expires")
                if isinstance(expires, int | float) and expires > 0:
                    self._session_expires_at = (
                        expires / 1000 if expires > 1e12 else float(expires)
                    )
                else:
                    self._session_expires_at = (
                        extract_cookie_session_expiry(self._cookies)
                        or time.time() + SESSION_DEFAULT_TTL_SECONDS
                    )
                return

    async def async_refresh_session(self, *, tenant_code: str | None = None) -> bool:
        """Renew the 24-hour session cookie via ``POST auth/refresh``."""
        if not self._cookies and not self._jwt:
            return False
        await self._async_ensure_api_key()
        url = f"{ACCOUNTS_API_URL}/auth/refresh"
        headers = self._build_headers(
            tenant_code=tenant_code, include_refresh_cookie=True
        )
        try:
            async with self._session.post(
                url,
                headers=headers,
                json={},
                timeout=self._timeout,
                allow_redirects=False,
            ) as resp:
                cookies_changed = self._merge_set_cookies(resp)
                if resp.status != 200:
                    return False
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return False

        now = time.time()
        expires_at = now + SESSION_DEFAULT_TTL_SECONDS
        if isinstance(body, dict):
            data = body.get("data")
            if isinstance(data, dict) and isinstance(data.get("expires"), int | float):
                raw_exp = float(data["expires"])
                # UPPCL returns milliseconds; convert safely to seconds.
                expires_at = raw_exp / 1000.0 if raw_exp > 1e12 else raw_exp
        self._session_expires_at = expires_at
        if cookies_changed or self._session_expires_at is not None:
            await self._persist_session()
        return True

    async def async_ensure_fresh_session(self) -> None:
        """Proactively refresh the session when close to expiry."""
        if self._session_expires_at is None:
            return
        if self._session_expires_at - time.time() <= SESSION_REFRESH_MARGIN_SECONDS:
            await self.async_refresh_session()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        base: str = "accounts",
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        tenant_code: str | None = None,
        sub_tenant_code: str | None = None,
        allow_refresh: bool = True,
    ) -> tuple[int, Any]:
        """Perform an API call with a single cookie-refresh retry on 401."""
        await self._async_ensure_api_key()
        base_url = ACCOUNTS_API_URL if base == "accounts" else BOOTSTRAP_API_URL
        url = f"{base_url}/{path.lstrip('/')}"
        headers = self._build_headers(
            tenant_code=tenant_code,
            sub_tenant_code=sub_tenant_code,
        )

        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                json=json_body if method.upper() != "GET" else None,
                params=params,
                timeout=self._timeout,
                allow_redirects=False,
            ) as resp:
                cookies_changed = self._merge_set_cookies(resp)
                if cookies_changed:
                    await self._persist_session()

                if resp.status == 401:
                    if allow_refresh and await self.async_refresh_session(
                        tenant_code=tenant_code
                    ):
                        return await self._request(
                            method,
                            path,
                            base=base,
                            json_body=json_body,
                            params=params,
                            tenant_code=tenant_code,
                            sub_tenant_code=sub_tenant_code,
                            allow_refresh=False,
                        )
                    raise UppclAuthError(
                        f"UPPCL session expired or rejected (HTTP 401) on {path}"
                    )

                if resp.status == 403:
                    raise UppclAuthError(
                        f"UPPCL access denied (HTTP 403) on {path}"
                    )

                if 300 <= resp.status < 400:
                    raise UppclConnectionError(
                        f"Unexpected redirect (HTTP {resp.status}) from {path}"
                    )

                if resp.status == 204:
                    return 204, None

                if resp.status >= 500:
                    raise UppclConnectionError(
                        f"UPPCL server error (HTTP {resp.status}) on {path}"
                    )

                text = await resp.text()
                if not text.strip():
                    return resp.status, None
                try:
                    payload = json.loads(text)
                except ValueError:
                    return resp.status, None
                if resp.status == 400:
                    _raise_if_api_key_rejected(payload)
                return resp.status, payload
        except UppclApiKeyError:
            if self._api_key == headers.get("apikey"):
                self._api_key_renew_at = 0.0
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UppclConnectionError(f"Network error calling {path}: {err}") from err

    async def async_probe(
        self,
        method: str,
        path: str,
        *,
        base: str = "accounts",
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        tenant_code: str | None = None,
        sub_tenant_code: str | None = None,
        fail_on_auth: bool = False,
    ) -> tuple[Any, EndpointProbe]:
        """Call a read endpoint and return redacted probe metadata."""
        try:
            status, payload = await self._request(
                method,
                path,
                base=base,
                json_body=json_body,
                params=params,
                tenant_code=tenant_code,
                sub_tenant_code=sub_tenant_code,
            )
        except UppclAuthError:
            if fail_on_auth:
                raise
            return None, EndpointProbe(
                endpoint=path, status=401, ok=False, error="HTTP 401"
            )
        except UppclApiKeyError:
            raise
        except UppclError as err:
            return None, EndpointProbe(
                endpoint=path, status=None, ok=False, error=type(err).__name__
            )

        data = payload.get("data") if isinstance(payload, dict) else payload
        item_count, keys = _summarize_payload(data)
        ok = status in (200, 204)
        error = None
        if not ok:
            error = f"HTTP {status}"
        return data, EndpointProbe(
            endpoint=path,
            status=status,
            ok=ok,
            item_count=item_count,
            keys=keys,
            error=error,
        )

    async def async_get_user_id(self) -> str | None:
        """Discover the authenticated user ID via ``user/search``."""
        from_jwt = extract_jwt_user_id(self._jwt)
        if from_jwt:
            return from_jwt
        data, _ = await self.async_probe(
            "POST",
            "user/search",
            json_body={"skip": 0, "limit": 1},
            tenant_code=DEFAULT_TENANT_CODE,
        )
        if isinstance(data, list) and data and isinstance(data[0], dict):
            raw_id = data[0].get("_id") or data[0].get("userId")
            if isinstance(raw_id, str) and raw_id.strip():
                return raw_id.strip()
        if isinstance(data, dict):
            raw_id = data.get("_id") or data.get("userId")
            if isinstance(raw_id, str) and raw_id.strip():
                return raw_id.strip()
        return None

    async def async_get_sites(self, user_id: str | None = None) -> list[dict[str, Any]]:
        """Fetch linked smart meter sites for the authenticated user.

        Calls ``site/search`` directly because ``user/search`` now requires an
        encrypted payload on UPPCL's portal; ``site/search`` returns ``userId``
        inside each site record.
        """
        resolved_user_id = user_id or extract_jwt_user_id(self._jwt)
        body: dict[str, Any] = {
            "isActive": True,
            "expire": True,
            "flags": {"isIgnoreTenantId": True},
        }
        if resolved_user_id:
            body["userId"] = resolved_user_id

        status, payload = await self._request(
            "POST",
            "site/search",
            json_body=body,
            tenant_code=DEFAULT_TENANT_CODE,
        )
        if status != 200 or not isinstance(payload, dict):
            if status in (401, 403):
                raise UppclAuthError(f"UPPCL rejected site/search (HTTP {status})")
            raise UppclConnectionError(f"site/search failed (HTTP {status})")

        data = payload.get("data")
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    async def async_get_eventsummary_month(
        self, device_id: str, year: int, month: int
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch daily rows for one month."""
        data, probe = await self.async_probe(
            "POST",
            "eventsummary/search",
            params={"skip": 0, "limit": 1000},
            json_body={
                "deviceId": device_id,
                "groupBy": "month",
                "month": f"{month:02d}",
                "year": str(year),
                "uom": "KWH",
            },
            fail_on_auth=True,
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_eventsummary_year(
        self, device_id: str, year: int
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch monthly rollup rows for one year."""
        data, probe = await self.async_probe(
            "POST",
            "eventsummary/search",
            params={"skip": 0, "limit": 1000},
            json_body={
                "deviceId": device_id,
                "groupBy": "year",
                "year": str(year),
                "uom": "KWH",
            },
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_eventsummary_aggregate(
        self, device_id: str, start: datetime, end: datetime
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch daily aggregate rows (capped by UPPCL to ~150 days)."""
        data, probe = await self.async_probe(
            "POST",
            "eventsummary/aggregate",
            json_body={
                "deviceId": device_id,
                "from": start.strftime("%Y-%m-%dT00:00:00+05:30"),
                "to": end.strftime("%Y-%m-%dT23:59:59+05:30"),
                "uom": "KWH",
            },
            fail_on_auth=True,
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_consumption_aggregation(
        self, device_id: str, year: int, month: int
    ) -> tuple[dict[str, Any] | None, EndpointProbe]:
        """Fetch monthly avg/max consumption and max power summary."""
        data, probe = await self.async_probe(
            "POST",
            "eventsummary/consumptionAggregation",
            json_body={
                "deviceId": device_id,
                "groupBy": "month",
                "uom": "KWH",
                "month": f"{month:02d}",
                "year": str(year),
            },
        )
        return (data if isinstance(data, dict) else None), probe

    async def async_get_solar_trend(
        self, vendor: str, device_id: str
    ) -> tuple[Any, EndpointProbe]:
        """Fetch solar export trend rows."""
        return await self.async_probe(
            "POST",
            "site/solarTrend",
            json_body={"vendor": vendor, "deviceId": device_id},
        )

    async def async_get_prepaid_balance(
        self, connection_id: str
    ) -> tuple[Any, EndpointProbe]:
        """Fetch prepaid meter balance."""
        return await self.async_probe(
            "POST",
            "site/prepaidBalance",
            json_body={"connectionId": connection_id},
        )

    async def async_get_outstanding_balance(
        self, connection_id: str, tenant_id: str
    ) -> tuple[Any, EndpointProbe]:
        """Fetch postpaid outstanding arrears."""
        return await self.async_probe(
            "POST",
            "site/outstandingBalance",
            json_body={"connectionId": connection_id, "tenantId": tenant_id},
        )

    async def async_get_bill_history(
        self, consumer_id: str, tenant_id: str, start: datetime, end: datetime
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch monthly postpaid invoice history."""
        months = (
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        )
        from_str = f"{start.day:02d} {months[start.month - 1]} {start.year}"
        to_str = f"{end.day:02d} {months[end.month - 1]} {end.year}"
        data, probe = await self.async_probe(
            "POST",
            "bill/billHistory",
            json_body={
                "type": "monthlyBill",
                "from": from_str,
                "to": to_str,
                "tenantId": tenant_id,
                "consumerId": consumer_id,
            },
        )
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict)], probe
        if isinstance(data, dict):
            return [data], probe
        return [], probe

    async def async_get_daily_bills(
        self, connection_id: str, tenant_id: str, start: datetime, end: datetime
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch daily prepaid bill rows."""
        data, probe = await self.async_probe(
            "POST",
            "bill/search",
            json_body={
                "connectionId": connection_id,
                "type": "dailyBill",
                "from": start.strftime("%Y-%m-%dT00:00:00+05:30"),
                "to": end.strftime("%Y-%m-%dT23:59:59+05:30"),
                "groupBy": "month",
                "tenantId": tenant_id,
            },
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_payments(
        self, consumer_id: str, tenant_id: str
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch payment history."""
        data, probe = await self.async_probe(
            "POST",
            "payment/v2/search",
            json_body={"consumer_id": consumer_id, "tenantId": tenant_id},
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_alarms(
        self, connection_id: str, tenant_id: str, start: datetime, end: datetime
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch meter alarms."""
        data, probe = await self.async_probe(
            "POST",
            "alarms/search",
            json_body={
                "connectionId": connection_id,
                "startDate": start.strftime("%Y-%m-%dT00:00:00+05:30"),
                "endDate": end.strftime("%Y-%m-%dT23:59:59+05:30"),
                "tenantId": tenant_id,
            },
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_alerts(
        self, user_id: str, start: datetime, end: datetime
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch app alerts."""
        data, probe = await self.async_probe(
            "POST",
            "alert/search",
            json_body={
                "userId": user_id,
                "startDate": start.strftime("%Y-%m-%dT00:00:00+05:30"),
                "endDate": end.strftime("%Y-%m-%dT23:59:59+05:30"),
            },
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_tickets(
        self, user_id: str
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch open UPPCL helpdesk tickets."""
        data, probe = await self.async_probe(
            "POST",
            "ticket/search",
            json_body={"status": "open", "userId": user_id},
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe

    async def async_get_budget(
        self, connection_id: str, tenant_id: str
    ) -> tuple[Any, EndpointProbe]:
        """Fetch configured usage budget."""
        return await self.async_probe(
            "POST",
            "connectionbudget/search",
            json_body={"connectionId": connection_id, "tenantId": tenant_id},
        )

    async def async_get_appliances(
        self, device_id: str, tenant_id: str, start: datetime, end: datetime
    ) -> tuple[Any, EndpointProbe]:
        """Fetch DaData appliance disaggregation summary."""
        return await self.async_probe(
            "POST",
            "dadata/v2/search",
            json_body={
                "deviceId": device_id,
                "compare": "week",
                "fromDate": start.strftime("%Y-%m-%d"),
                "toDate": end.strftime("%Y-%m-%d"),
                "tenantId": tenant_id,
            },
        )

    async def async_get_downtime_announcement(self) -> tuple[Any, EndpointProbe]:
        """Fetch active maintenance/downtime announcement."""
        return await self.async_probe(
            "GET", "announcements/activeDowntimeAnnouncement"
        )

    async def async_get_landing_announcements(
        self, tenant_id: str
    ) -> tuple[list[dict[str, Any]], EndpointProbe]:
        """Fetch landing announcements for the user's DISCOM."""
        data, probe = await self.async_probe(
            "POST",
            "announcements/landing/search",
            json_body={
                "status": "active",
                "tenants": ["uppcl", tenant_id],
            },
        )
        rows = [
            r for r in data if isinstance(r, dict)
        ] if isinstance(data, list) else []
        return rows, probe
