"""Client for the Instabox account: code login, token refresh, inbox and order router.

Login is three calls behind two config-flow steps: ``init`` sends a one-time
code by e-mail or SMS, ``confirm`` checks it, ``login`` turns it into an access
and refresh token. The refresh token rotates on every refresh, so the new pair
is handed to ``token_callback`` at once; losing it would sign the entry out.

Error envelope on every route: ``{status, correlationId, error: {code, message}}``.
Warnings carry only the status and ``error.code``; the free-text message can
echo personal data, so it is logged at debug level only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import logging
import re
from typing import Any
import uuid

import aiohttp

from ..const import (
    ACCOUNT_META_URL,
    AUTH_CONFIRM_URL,
    AUTH_INIT_URL,
    AUTH_LOGIN_URL,
    AUTH_REFRESH_URL,
    CARDS_ACTIVE_URL,
    CARDS_INACTIVE_URL,
    COUNTRY_LOCALES,
    DEFAULT_COUNTRY,
    IBEE_API_VERSION,
    IBEE_BRAND,
    IBEE_CLIENT_PLATFORM,
    PUBLIC_LOGIN_URL,
    START_PAGE_PATHS,
    START_PAGE_URL,
    TOKEN_REFRESH_MARGIN_SECONDS,
)
from ..report import warn_once

_LOGGER = logging.getLogger(__name__)

# One session id per Home Assistant start, as the app keeps one per app session.
SESSION_ID = str(uuid.uuid4())

# Epoch values above this are milliseconds, not seconds.
_EPOCH_MS_THRESHOLD = 100_000_000_000

TokenCallback = Callable[[str, Any, str], None]


class InstaboxAccountError(Exception):
    """Raised when an account call returns an unexpected response."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        message: str | None = None,
    ) -> None:
        """Store the HTTP status, the envelope's ``error.code`` and its message."""
        super().__init__(f"Instabox account request failed: {detail}")
        self.detail = detail
        self.status_code = status_code
        self.error_code = error_code
        self.message = message


class InstaboxAuthError(InstaboxAccountError):
    """The stored sign-in was rejected; the user has to log in again."""


class InstaboxInvalidInput(InstaboxAccountError):
    """The e-mail address or phone number was refused."""


class InstaboxInvalidCode(InstaboxAccountError):
    """The one-time code was refused."""


class InstaboxPhoneWithoutAccount(InstaboxAccountError):
    """A phone number has no Instabox account, and one needs an e-mail address."""


def ibee_headers() -> dict[str, str]:
    """Return the headers every account call carries."""
    return {
        "ibee-brand": IBEE_BRAND,
        "ibee-tenant": IBEE_BRAND,
        "ibee-client-platform": IBEE_CLIENT_PLATFORM,
        "ibee-api-version": IBEE_API_VERSION,
        "ibee-session-id": SESSION_ID,
        "Accept": "application/json",
    }


def parse_expiry(value: Any) -> datetime | None:
    """Return the access token's expiry from an ISO string or an epoch, else ``None``."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        try:
            number: float | None = float(text)
        except ValueError:
            number = None
        if number is None:
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError:
                return None
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        value = number
    if isinstance(value, (int, float)):
        seconds = value / 1000 if value > _EPOCH_MS_THRESHOLD else value
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


# Request fields that hold no personal data, logged as sent when a login step
# fails; every other field is logged as its type and length only.
_LOGGABLE_FIELDS = frozenset({"brand", "locale", "countryCode", "channel"})


def _error_message(body: Any) -> str | None:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        message = body["error"].get("message")
        return str(message)[:300] if message is not None else None
    return None


def _describe_body(body: dict[str, Any]) -> str:
    return ", ".join(
        f"{key}={value!r}"
        if key in _LOGGABLE_FIELDS
        else f"{key}: {type(value).__name__}({len(str(value))})"
        for key, value in sorted(body.items())
    )


def _mask(message: str, body: dict[str, Any]) -> str:
    """Blank out every personal value the request sent, whatever its case."""
    for key, value in body.items():
        if key not in _LOGGABLE_FIELDS and isinstance(value, str) and value:
            message = re.sub(re.escape(value), "…", message, flags=re.IGNORECASE)
    return message


def _javalin_title(body: Any) -> str | None:
    if isinstance(body, dict) and isinstance(body.get("title"), str):
        return body["title"][:300]
    return None


def _error_code(body: Any) -> str | None:
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        code = body["error"].get("code")
        return str(code) if code is not None else None
    return None


class InstaboxAccountClient:
    """One Instabox account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        access_token: str | None = None,
        expires_at: Any = None,
        refresh_token: str | None = None,
        token_callback: TokenCallback | None = None,
        country: str = DEFAULT_COUNTRY,
    ) -> None:
        """Initialise the client with an aiohttp session and the stored tokens."""
        self._session = session
        self.country = country
        self.access_token = access_token
        self.expires_at = expires_at
        self.refresh_token = refresh_token
        self.user_id: str | None = None
        self._token_callback = token_callback
        self._refresh_lock = asyncio.Lock()

    # --- transport ---------------------------------------------------------

    async def _async_request(
        self,
        method: str,
        url: str,
        *,
        body: dict[str, Any] | None = None,
        bearer: bool = False,
    ) -> tuple[int, Any]:
        headers = ibee_headers()
        params: dict[str, str] | None = None
        if bearer:
            headers["Authorization"] = f"Bearer {self.access_token}"
            # The parcel host refuses a signed-in call without these two.
            params = {
                "locale": COUNTRY_LOCALES.get(
                    self.country, COUNTRY_LOCALES[DEFAULT_COUNTRY]
                ),
                "brand": IBEE_BRAND,
            }
        async with self._session.request(
            method, url, json=body, headers=headers, params=params
        ) as response:
            try:
                payload = await response.json(content_type=None)
            except ValueError:
                payload = None
            return response.status, payload

    async def _async_auth_post(self, route: str, url: str, body: dict[str, Any]) -> Any:
        """POST to an auth route; a non-2xx raises with its status and code."""
        status, payload = await self._async_request("POST", url, body=body)
        if 200 <= status < 300:
            return payload
        raise InstaboxAccountError(
            f"{route}: HTTP {status}",
            status_code=status,
            error_code=_error_code(payload),
            message=_error_message(payload),
        )

    @staticmethod
    def _warn_auth(route: str, err: InstaboxAccountError, body: dict[str, Any]) -> None:
        """Warn once about a login error none of the known cases explain."""
        warn_once(
            f"auth:{route}:{err.status_code}:{err.error_code}",
            "The Instabox login answered %s with an error we have not seen yet. "
            "If setting up the account fails, this line tells us why."
            "\n  status=%s error.code=%s\n  sent: %s",
            route,
            err.status_code,
            err.error_code,
            _describe_body(body),
        )
        if err.message:
            _LOGGER.debug(
                "Instabox login %s error.message=%s",
                route,
                _mask(err.message, body),
            )

    @staticmethod
    def _field(route: str, payload: Any, key: str) -> Any:
        """Return ``payload[key]``, warning once (keys only) when it is missing."""
        if isinstance(payload, dict) and payload.get(key):
            return payload[key]
        warn_once(
            f"auth-shape:{route}:{key}",
            "The Instabox login answered %s without '%s'.\n  keys=%s",
            route,
            key,
            sorted(payload) if isinstance(payload, dict) else type(payload).__name__,
        )
        return None

    # --- login (config flow) -----------------------------------------------

    async def async_init(self, value: str, channel: str) -> str:
        """Send a one-time code to ``value``; return the verification id."""
        body = {"input": value, "channel": channel}
        try:
            payload = await self._async_auth_post("init", AUTH_INIT_URL, body)
        except InstaboxAccountError as err:
            if err.status_code == 400:
                raise InstaboxInvalidInput(
                    err.detail, status_code=400, error_code=err.error_code
                ) from err
            self._warn_auth("init", err, body)
            raise
        verification_id = self._field("init", payload, "verificationId")
        if verification_id is None:
            raise InstaboxAccountError("init: no verificationId")
        return str(verification_id)

    async def async_confirm(self, verification_id: str, otp: str) -> str:
        """Check the one-time code; return the verification id login takes."""
        body = {"verificationId": verification_id, "otp": otp}
        try:
            payload = await self._async_auth_post("confirm", AUTH_CONFIRM_URL, body)
        except InstaboxAccountError as err:
            # A 4xx here is a mistyped or expired code, not something to report.
            if err.status_code is None or not 400 <= err.status_code < 500:
                self._warn_auth("confirm", err, body)
            raise InstaboxInvalidCode(
                err.detail, status_code=err.status_code, error_code=err.error_code
            ) from err
        confirmed = self._field("confirm", payload, "verificationId")
        # Whether confirm hands back a new id is unseen; keep init's otherwise.
        return str(confirmed) if confirmed else verification_id

    async def async_login(
        self, verification_id: str, *, country: str, device_id: str
    ) -> None:
        """Exchange a confirmed verification for the account's tokens."""
        body = {
            "verificationId": verification_id,
            "brand": IBEE_BRAND,
            "locale": COUNTRY_LOCALES[country],
            "countryCode": country,
            "deviceId": device_id,
        }
        try:
            payload = await self._async_auth_post("login", AUTH_LOGIN_URL, body)
        except InstaboxAccountError as err:
            # A verified phone number with no account behind it: the login
            # would create one, and Instabox only does that from an e-mail
            # address. The error code is a generic bad_request, so the message
            # is the only thing that tells this case apart.
            if (
                err.status_code == 400
                and "email is required" in (err.message or "").lower()
            ):
                raise InstaboxPhoneWithoutAccount(
                    err.detail,
                    status_code=err.status_code,
                    error_code=err.error_code,
                    message=err.message,
                ) from err
            self._warn_auth("login", err, body)
            raise
        access_token = self._field("login", payload, "accessToken")
        refresh_token = self._field("login", payload, "refreshToken")
        if not access_token or not refresh_token:
            raise InstaboxAccountError("login: no token pair")
        user_id = self._field("login", payload, "userId")
        self.user_id = str(user_id) if user_id else None
        self.access_token = str(access_token)
        self.refresh_token = str(refresh_token)
        self.expires_at = payload.get("accessTokenExpiresAt")

    async def async_public_login(self) -> None:
        """Make the call the app makes once after login. Best effort, never raises."""
        try:
            status, payload = await self._async_request(
                "GET", PUBLIC_LOGIN_URL, bearer=True
            )
        except aiohttp.ClientError as err:
            status, payload = None, None
            _LOGGER.debug("Instabox post-login call failed: %s", err)
        if status is not None and 200 <= status < 300:
            return
        warn_once(
            "auth:public-login",
            "The Instabox post-login call failed. Setup continues; if the "
            "account then shows no parcels, this line is the likely reason."
            "\n  status=%s error.code=%s",
            status,
            _error_code(payload),
        )

    # --- session -----------------------------------------------------------

    def _token_is_fresh(self) -> bool:
        if not self.access_token:
            return False
        expiry = parse_expiry(self.expires_at)
        if expiry is None:
            warn_once(
                "shape:token-expiry",
                "Instabox reported the access token's lifetime in a format we "
                "do not know, so it is refreshed on every poll."
                "\n  type=%s",
                type(self.expires_at).__name__,
            )
            return False
        return datetime.now(UTC) < expiry - timedelta(
            seconds=TOKEN_REFRESH_MARGIN_SECONDS
        )

    async def async_ensure_token(self) -> bool:
        """Refresh the access token when it is about to run out; return whether it did."""
        if self._token_is_fresh():
            return False
        await self.async_refresh()
        return True

    async def async_refresh(self) -> None:
        """Rotate the token pair and hand it to ``token_callback``."""
        used = self.refresh_token
        async with self._refresh_lock:
            if self.refresh_token != used:
                # Another caller rotated it while this one waited.
                return
            if not used:
                raise InstaboxAuthError("no refresh token stored")
            status, payload = await self._async_request(
                "POST", AUTH_REFRESH_URL, body={"refreshToken": used}
            )
            if status == 401:
                raise InstaboxAuthError(
                    "refresh token rejected",
                    status_code=401,
                    error_code=_error_code(payload),
                )
            if not 200 <= status < 300:
                warn_once(
                    "auth:refresh",
                    "The Instabox token refresh failed with an error we have not "
                    "seen yet."
                    "\n  status=%s error.code=%s",
                    status,
                    _error_code(payload),
                )
                raise InstaboxAccountError(
                    f"refresh: HTTP {status}",
                    status_code=status,
                    error_code=_error_code(payload),
                )
            access_token = self._field("refresh", payload, "accessToken")
            refresh_token = self._field("refresh", payload, "refreshToken")
            if not access_token:
                raise InstaboxAccountError("refresh: no access token")
            self.access_token = str(access_token)
            # Keep the old refresh token only if none came back: it may still work.
            self.refresh_token = str(refresh_token) if refresh_token else used
            self.expires_at = payload.get("accessTokenExpiresAt")
            if self._token_callback is not None:
                self._token_callback(
                    self.access_token, self.expires_at, self.refresh_token
                )

    async def _async_authed_get(
        self, route: str, url: str, *, not_found_ok: bool = False
    ) -> Any:
        """GET with the access token; one 401 gets a refresh and a retry."""
        refreshed = await self.async_ensure_token()
        while True:
            status, payload = await self._async_request("GET", url, bearer=True)
            if status == 401:
                if refreshed:
                    raise InstaboxAuthError(
                        "access token rejected after a refresh", status_code=401
                    )
                await self.async_refresh()
                refreshed = True
                continue
            if status == 404 and not_found_ok:
                return None
            if not 200 <= status < 300:
                code = _error_code(payload)
                message = _error_message(payload) or _javalin_title(payload)
                warn_once(
                    f"authed:{route}:{status}:{code}",
                    "Instabox refused a signed-in request (%s) we have not seen "
                    "refused yet.\n  status=%s error.code=%s",
                    route,
                    status,
                    code,
                )
                _LOGGER.debug("Instabox %s error.message=%s", route, message)
                raise InstaboxAccountError(
                    f"HTTP {status}",
                    status_code=status,
                    error_code=code,
                    message=message,
                )
            return payload

    async def async_get_cards(self, *, active: bool) -> dict[str, Any]:
        """Return the active or the inactive inbox."""
        payload = await self._async_authed_get(
            "cards-active" if active else "cards-inactive",
            CARDS_ACTIVE_URL if active else CARDS_INACTIVE_URL,
        )
        if not isinstance(payload, dict):
            raise InstaboxAccountError("inbox: not a JSON object")
        return payload

    async def async_get_start_page(
        self, order_type: str, token: str
    ) -> dict[str, Any] | None:
        """Return the order detail page the app shows, or ``None`` if there is none."""
        path = START_PAGE_PATHS.get(order_type.upper())
        if path is None:
            return None
        payload = await self._async_authed_get(
            "start-page",
            START_PAGE_URL.format(path=path, token=token),
            not_found_ok=True,
        )
        return payload if isinstance(payload, dict) else None

    async def async_get_order_meta(self, token: str) -> dict[str, Any] | None:
        """Return the logged-in order router's answer for a card token, if any."""
        payload = await self._async_authed_get(
            "meta", ACCOUNT_META_URL.format(token=token), not_found_ok=True
        )
        return payload if isinstance(payload, dict) else None
