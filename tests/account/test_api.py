"""Tests for the account client: login, token lifecycle, inbox and order router."""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from unittest.mock import MagicMock

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.instabox.account.api import (
    SESSION_ID,
    InstaboxAccountClient,
    InstaboxAccountError,
    InstaboxAuthError,
    InstaboxInvalidCode,
    InstaboxInvalidInput,
    parse_expiry,
)
from custom_components.instabox.const import (
    ACCOUNT_META_URL,
    AUTH_CONFIRM_URL,
    AUTH_INIT_URL,
    AUTH_LOGIN_URL,
    AUTH_REFRESH_URL,
    CARDS_ACTIVE_URL,
    CARDS_INACTIVE_URL,
    PUBLIC_LOGIN_URL,
    START_PAGE_URL,
)
from tests.payloads import (
    ACCESS_TOKEN,
    ACTIVE_CODE,
    CONFIRMED_ID,
    DEVICE_ID,
    EMAIL,
    FAR_EXPIRY,
    NEW_ACCESS_TOKEN,
    NEW_REFRESH_TOKEN,
    REFRESH_TOKEN,
    USER_ID,
    VERIFICATION_ID,
    account_meta_url,
    cards,
    error_body,
    login_response,
    refresh_response,
)

EXPECTED_HEADERS = {
    "ibee-brand": "instabox",
    "ibee-tenant": "instabox",
    "ibee-client-platform": "android",
    "ibee-api-version": "20261021",
    "ibee-session-id": SESSION_ID,
}


@pytest.fixture
async def session(hass, aioclient_mock):
    return async_get_clientsession(hass)


def _client(session, *, expires_at=FAR_EXPIRY, callback=None) -> InstaboxAccountClient:
    return InstaboxAccountClient(
        session,
        access_token=ACCESS_TOKEN,
        expires_at=expires_at,
        refresh_token=REFRESH_TOKEN,
        token_callback=callback,
    )


def _assert_ibee_headers(aioclient_mock) -> None:
    assert aioclient_mock.mock_calls
    for _method, _url, _data, headers in aioclient_mock.mock_calls:
        assert EXPECTED_HEADERS.items() <= headers.items()


# --- login ---------------------------------------------------------------------


async def test_login_sequence(session, aioclient_mock):
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    aioclient_mock.post(AUTH_LOGIN_URL, json=login_response())
    aioclient_mock.get(PUBLIC_LOGIN_URL, json={})
    client = InstaboxAccountClient(session)

    assert await client.async_init(EMAIL, "email") == VERIFICATION_ID
    assert await client.async_confirm(VERIFICATION_ID, "123456") == CONFIRMED_ID
    await client.async_login(CONFIRMED_ID, country="DK", device_id=DEVICE_ID)
    await client.async_public_login()

    assert client.user_id == USER_ID
    assert client.access_token == ACCESS_TOKEN
    assert client.refresh_token == REFRESH_TOKEN
    assert client.expires_at == FAR_EXPIRY
    calls = aioclient_mock.mock_calls
    assert calls[0][2] == {"input": EMAIL, "channel": "email"}
    assert calls[1][2] == {"verificationId": VERIFICATION_ID, "otp": "123456"}
    # Login takes the id that confirm returned.
    assert calls[2][2] == {
        "verificationId": CONFIRMED_ID,
        "brand": "instabox",
        "locale": "da-DK",
        "countryCode": "DK",
        "deviceId": DEVICE_ID,
    }
    assert calls[3][3]["Authorization"] == f"Bearer {ACCESS_TOKEN}"
    _assert_ibee_headers(aioclient_mock)


async def test_init_400_is_invalid_input(session, aioclient_mock, caplog):
    aioclient_mock.post(AUTH_INIT_URL, status=400, json=error_body())
    with caplog.at_level(logging.WARNING), pytest.raises(InstaboxInvalidInput):
        await InstaboxAccountClient(session).async_init("x", "sms")
    # A typo is the user's to fix, not something to report.
    assert caplog.text == ""


async def test_init_500_is_a_plain_error(session, aioclient_mock, caplog):
    aioclient_mock.post(AUTH_INIT_URL, status=500, text="oops")
    with caplog.at_level(logging.WARNING), pytest.raises(InstaboxAccountError) as err:
        await InstaboxAccountClient(session).async_init(EMAIL, "email")
    assert not isinstance(err.value, InstaboxInvalidInput)
    assert "status=500 error.code=None" in caplog.text
    assert "input: str(" in caplog.text
    assert EMAIL not in caplog.text


async def test_a_login_error_message_stays_out_of_the_warning(
    session, aioclient_mock, caplog
):
    body = error_body()
    body["error"]["message"] = f"no user for {EMAIL.upper()} or +46701234567"
    aioclient_mock.post(AUTH_INIT_URL, status=500, json=body)
    with caplog.at_level(logging.WARNING), pytest.raises(InstaboxAccountError):
        await InstaboxAccountClient(session).async_init(EMAIL, "email")
    assert "no user for" not in caplog.text
    assert "+46701234567" not in caplog.text


async def test_the_debug_message_masks_sent_values_in_any_case(
    session, aioclient_mock, caplog
):
    body = error_body()
    body["error"]["message"] = f"USER_NOT_FOUND for {EMAIL.upper()}"
    aioclient_mock.post(AUTH_INIT_URL, status=500, json=body)
    with caplog.at_level(logging.DEBUG), pytest.raises(InstaboxAccountError):
        await InstaboxAccountClient(session).async_init(EMAIL, "email")
    assert "error.message=USER_NOT_FOUND for …" in caplog.text
    assert EMAIL.upper() not in caplog.text


async def test_init_without_verification_id(session, aioclient_mock, caplog):
    aioclient_mock.post(AUTH_INIT_URL, json={"other": 1})
    with caplog.at_level(logging.WARNING), pytest.raises(InstaboxAccountError):
        await InstaboxAccountClient(session).async_init(EMAIL, "email")
    assert "without 'verificationId'" in caplog.text


async def test_confirm_failure_is_invalid_code(session, aioclient_mock):
    aioclient_mock.post(AUTH_CONFIRM_URL, status=401, json=error_body("invalid_otp"))
    with pytest.raises(InstaboxInvalidCode) as err:
        await InstaboxAccountClient(session).async_confirm(VERIFICATION_ID, "1")
    assert err.value.error_code == "invalid_otp"


async def test_confirm_without_an_id_keeps_the_init_id(session, aioclient_mock):
    aioclient_mock.post(AUTH_CONFIRM_URL, json=[])
    client = InstaboxAccountClient(session)
    assert await client.async_confirm(VERIFICATION_ID, "1") == VERIFICATION_ID


async def test_login_without_tokens_fails(session, aioclient_mock):
    aioclient_mock.post(AUTH_LOGIN_URL, json={"userId": USER_ID})
    with pytest.raises(InstaboxAccountError):
        await InstaboxAccountClient(session).async_login(
            CONFIRMED_ID, country="SE", device_id=DEVICE_ID
        )


async def test_login_without_user_id(session, aioclient_mock):
    aioclient_mock.post(AUTH_LOGIN_URL, json=login_response(user_id=None))
    client = InstaboxAccountClient(session)
    await client.async_login(CONFIRMED_ID, country="SE", device_id=DEVICE_ID)
    assert client.user_id is None


@pytest.mark.parametrize(
    "reply",
    [{"status": 500, "json": error_body("boom")}, {"exc": aiohttp.ClientError("x")}],
)
async def test_public_login_failure_only_warns(session, aioclient_mock, caplog, reply):
    aioclient_mock.get(PUBLIC_LOGIN_URL, **reply)
    with caplog.at_level(logging.WARNING):
        await _client(session).async_public_login()
    assert "post-login call failed" in caplog.text


# --- expiry ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-05-01T10:00:00Z", datetime(2026, 5, 1, 10, tzinfo=UTC)),
        ("2026-05-01T10:00:00", datetime(2026, 5, 1, 10, tzinfo=UTC)),
        (1777629600, datetime(2026, 5, 1, 10, tzinfo=UTC)),
        (1777629600000, datetime(2026, 5, 1, 10, tzinfo=UTC)),
        ("1777629600", datetime(2026, 5, 1, 10, tzinfo=UTC)),
        ("next week", None),
        (None, None),
        (True, None),
        (10**20, None),
        ({"at": 1}, None),
    ],
)
def test_parse_expiry(value, expected):
    assert parse_expiry(value) == expected


# --- token lifecycle -----------------------------------------------------------


async def test_fresh_token_is_not_refreshed(session, aioclient_mock):
    aioclient_mock.get(CARDS_ACTIVE_URL, json=cards())
    await _client(session).async_get_cards(active=True)
    assert [str(c[1]) for c in aioclient_mock.mock_calls] == [
        f"{CARDS_ACTIVE_URL}?locale=sv-SE&brand=instabox"
    ]


@pytest.mark.parametrize("as_epoch", [False, True])
async def test_refresh_within_the_margin_persists_the_rotated_pair(
    session, aioclient_mock, as_epoch
):
    soon = datetime.now(UTC) + timedelta(seconds=30)
    expiry = soon.timestamp() if as_epoch else soon.isoformat()
    aioclient_mock.post(AUTH_REFRESH_URL, json=refresh_response())
    aioclient_mock.get(CARDS_INACTIVE_URL, json=cards())
    callback = MagicMock()
    client = _client(session, expires_at=expiry, callback=callback)

    await client.async_get_cards(active=False)

    callback.assert_called_once_with(NEW_ACCESS_TOKEN, FAR_EXPIRY, NEW_REFRESH_TOKEN)
    refresh, inbox = aioclient_mock.mock_calls
    assert refresh[2] == {"refreshToken": REFRESH_TOKEN}
    assert inbox[3]["Authorization"] == f"Bearer {NEW_ACCESS_TOKEN}"
    _assert_ibee_headers(aioclient_mock)


async def test_unknown_expiry_refreshes_every_time_and_warns_once(
    session, aioclient_mock, caplog
):
    aioclient_mock.post(AUTH_REFRESH_URL, json=refresh_response(expiry="later"))
    aioclient_mock.get(CARDS_ACTIVE_URL, json=cards())
    client = _client(session, expires_at="later")
    with caplog.at_level(logging.WARNING):
        await client.async_get_cards(active=True)
        await client.async_get_cards(active=True)
    refreshes = [c for c in aioclient_mock.mock_calls if str(c[1]) == AUTH_REFRESH_URL]
    assert len(refreshes) == 2
    assert caplog.text.count("format we do not know") == 1


async def test_refresh_401_is_an_auth_failure(session, aioclient_mock):
    aioclient_mock.post(AUTH_REFRESH_URL, status=401, json=error_body("unauthorized"))
    with pytest.raises(InstaboxAuthError):
        await _client(session, expires_at=None).async_get_cards(active=True)


async def test_refresh_other_error_is_not_an_auth_failure(
    session, aioclient_mock, caplog
):
    aioclient_mock.post(AUTH_REFRESH_URL, status=503, text="")
    with caplog.at_level(logging.WARNING), pytest.raises(InstaboxAccountError) as err:
        await _client(session, expires_at=None).async_refresh()
    assert not isinstance(err.value, InstaboxAuthError)
    assert "status=503" in caplog.text


async def test_refresh_without_access_token_fails(session, aioclient_mock):
    aioclient_mock.post(AUTH_REFRESH_URL, json={"refreshToken": NEW_REFRESH_TOKEN})
    with pytest.raises(InstaboxAccountError):
        await _client(session).async_refresh()


async def test_refresh_without_a_new_refresh_token_keeps_the_old(
    session, aioclient_mock
):
    aioclient_mock.post(AUTH_REFRESH_URL, json={"accessToken": NEW_ACCESS_TOKEN})
    client = _client(session)
    await client.async_refresh()
    assert client.refresh_token == REFRESH_TOKEN
    assert client.access_token == NEW_ACCESS_TOKEN


async def test_no_refresh_token_is_an_auth_failure(session):
    client = InstaboxAccountClient(session)
    with pytest.raises(InstaboxAuthError):
        await client.async_refresh()


async def test_a_concurrent_refresh_runs_once(session, aioclient_mock):
    async def _slow(method, url, data):
        # The second caller arrives while this one holds the lock.
        return AiohttpClientMockResponse(method, url, json=refresh_response())

    aioclient_mock.post(AUTH_REFRESH_URL, side_effect=_slow)
    client = _client(session)
    await client._refresh_lock.acquire()
    first = asyncio.ensure_future(client.async_refresh())
    second = asyncio.ensure_future(client.async_refresh())
    await asyncio.sleep(0)
    client._refresh_lock.release()
    await asyncio.gather(first, second)
    assert len(aioclient_mock.mock_calls) == 1


async def test_inbox_401_refreshes_and_retries(session, aioclient_mock):
    replies = iter([401, 200])

    async def _inbox(method, url, data):
        status = next(replies)
        return AiohttpClientMockResponse(
            method, url, status=status, json=cards() if status == 200 else {}
        )

    aioclient_mock.post(AUTH_REFRESH_URL, json=refresh_response())
    aioclient_mock.get(CARDS_ACTIVE_URL, side_effect=_inbox)
    assert await _client(session).async_get_cards(active=True) == cards()


async def test_inbox_401_after_a_refresh_is_an_auth_failure(session, aioclient_mock):
    aioclient_mock.post(AUTH_REFRESH_URL, json=refresh_response())
    aioclient_mock.get(CARDS_ACTIVE_URL, status=401, json={})
    with pytest.raises(InstaboxAuthError):
        await _client(session).async_get_cards(active=True)


async def test_inbox_errors(session, aioclient_mock):
    aioclient_mock.get(CARDS_ACTIVE_URL, status=500, json=error_body("down"))
    with pytest.raises(InstaboxAccountError) as err:
        await _client(session).async_get_cards(active=True)
    assert err.value.status_code == 500

    aioclient_mock.clear_requests()
    aioclient_mock.get(CARDS_ACTIVE_URL, json=["not", "an", "object"])
    with pytest.raises(InstaboxAccountError):
        await _client(session).async_get_cards(active=True)


async def test_order_meta(session, aioclient_mock):
    aioclient_mock.get(account_meta_url(ACTIVE_CODE), json={"orderToken": "X"})
    assert await _client(session).async_get_order_meta(ACTIVE_CODE) == {
        "orderToken": "X"
    }

    aioclient_mock.clear_requests()
    aioclient_mock.get(account_meta_url(ACTIVE_CODE), status=404)
    assert await _client(session).async_get_order_meta(ACTIVE_CODE) is None

    aioclient_mock.clear_requests()
    aioclient_mock.get(account_meta_url(ACTIVE_CODE), json=["x"])
    assert await _client(session).async_get_order_meta(ACTIVE_CODE) is None


async def test_signed_in_calls_carry_the_accounts_locale_and_brand(
    session, aioclient_mock
):
    aioclient_mock.get(CARDS_ACTIVE_URL, json=cards())
    client = _client(session)
    client.country = "NL"
    await client.async_get_cards(active=True)
    assert str(aioclient_mock.mock_calls[0][1]).endswith("?locale=nl-NL&brand=instabox")


async def test_a_refused_signed_in_call_logs_its_reason(
    session, aioclient_mock, caplog
):
    aioclient_mock.get(
        CARDS_ACTIVE_URL,
        status=400,
        json={"title": "Missing query param", "status": 400},
    )
    client = _client(session)
    with caplog.at_level(logging.DEBUG), pytest.raises(InstaboxAccountError):
        await client.async_get_cards(active=True)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "(cards-active)" in warnings[0]
    assert "status=400" in warnings[0]
    assert "Missing query param" not in warnings[0]
    assert "error.message=Missing query param" in caplog.text


async def test_the_detail_page_uses_the_type_as_its_path(session, aioclient_mock):
    url = START_PAGE_URL.format(path="locker-to-locker-sender", token="tok-a")
    aioclient_mock.get(url, json={"sections": []})
    page = await _client(session).async_get_start_page(
        "LOCKER_TO_LOCKER_SENDER", "tok-a"
    )
    assert page == {"sections": []}
    assert str(aioclient_mock.mock_calls[0][1]).startswith(url)


async def test_a_type_without_a_detail_page_is_not_requested(session, aioclient_mock):
    assert await _client(session).async_get_start_page("UNKNOWN", "tok-a") is None
    assert aioclient_mock.call_count == 0


async def test_refused_order_router_calls_warn_once_per_route(
    session, aioclient_mock, caplog
):
    for token in ("tok-a", "tok-b"):
        aioclient_mock.get(ACCOUNT_META_URL.format(token=token), status=403)
    client = _client(session)
    with caplog.at_level(logging.WARNING):
        for token in ("tok-a", "tok-b"):
            with pytest.raises(InstaboxAccountError):
                await client.async_get_order_meta(token)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "tok-a" not in caplog.text
