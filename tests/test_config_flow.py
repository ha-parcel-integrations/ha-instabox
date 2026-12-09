"""Tests for the config flow and the options flow."""

import logging
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.instabox.const import (
    AUTH_CONFIRM_URL,
    AUTH_INIT_URL,
    AUTH_LOGIN_URL,
    CONF_PARCELS,
    DOMAIN,
    PUBLIC_LOGIN_URL,
)

from .payloads import (
    ACCESS_TOKEN,
    CONFIRMED_ID,
    EMAIL,
    REFRESH_TOKEN,
    USER_ID,
    VERIFICATION_ID,
    account_entry,
    error_body,
    login_response,
    mock_login,
    tracking_entry,
)

SETUP = "custom_components.instabox.async_setup_entry"


@pytest.fixture(autouse=True)
def no_setup():
    with patch(SETUP, return_value=True):
        yield


async def _start(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _account_step(hass, value=EMAIL, country="se"):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )
    assert result["step_id"] == "account"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"input": value, "country": country}
    )


async def test_menu_offers_both_sources(hass):
    result = await _start(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["account", "tracking"]


async def test_tracking_hub_is_a_singleton(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "tracking"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Instabox (tracking codes)"
    assert result["data"] == {"source": "tracking"}
    assert result["options"][CONF_PARCELS] == []

    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "tracking"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_email_login_creates_the_entry(hass, aioclient_mock):
    mock_login(aioclient_mock)
    result = await _account_step(hass, f" {EMAIL} ")
    assert result["step_id"] == "code"
    assert result["description_placeholders"] == {"input": "t…@example.com"}
    assert aioclient_mock.mock_calls[0][2] == {"input": EMAIL, "channel": "email"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": " 123456 "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Instabox (t…@example.com)"
    assert result["result"].unique_id == USER_ID
    data = result["data"]
    assert data["source"] == "account"
    assert data["input"] == EMAIL
    assert data["channel"] == "email"
    assert data["country"] == "SE"
    assert data["accessToken"] == ACCESS_TOKEN
    assert data["refreshToken"] == REFRESH_TOKEN
    assert data["deviceId"]
    calls = [(m, str(u), d) for m, u, d, _ in aioclient_mock.mock_calls]
    assert calls[1] == (
        "POST",
        AUTH_CONFIRM_URL,
        {"verificationId": VERIFICATION_ID, "otp": "123456"},
    )
    assert calls[2][2]["verificationId"] == CONFIRMED_ID
    assert calls[2][2]["locale"] == "sv-SE"
    assert calls[3][1] == f"{PUBLIC_LOGIN_URL}?locale=sv-SE&brand=instabox"


async def test_phone_number_uses_the_sms_channel(hass, aioclient_mock):
    mock_login(aioclient_mock)
    result = await _account_step(hass, "20 30 40 50", country="dk")
    assert result["step_id"] == "code"
    assert result["description_placeholders"] == {"input": "…4050"}
    assert aioclient_mock.mock_calls[0][2] == {"input": "+4520304050", "channel": "sms"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )
    assert result["title"] == "Instabox (…4050)"
    assert aioclient_mock.mock_calls[2][2]["locale"] == "da-DK"


async def test_unusable_input_never_reaches_instabox(hass, aioclient_mock):
    result = await _account_step(hass, "not a number")
    assert result["errors"] == {"input": "invalid_input"}
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ({"status": 400, "json": error_body()}, "invalid_input"),
        ({"status": 500, "json": error_body("boom")}, "cannot_connect"),
    ],
)
async def test_init_errors(hass, aioclient_mock, reply, error):
    aioclient_mock.post(AUTH_INIT_URL, **reply)
    result = await _account_step(hass)
    assert result["step_id"] == "account"
    assert result["errors"] == {"base": error}


async def test_wrong_code_stays_on_the_code_step(hass, aioclient_mock):
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, status=400, json=error_body("invalid_otp"))
    result = await _account_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "000000"}
    )
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": "invalid_code"}

    aioclient_mock.clear_requests()
    mock_login(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_login_failure_is_cannot_connect(hass, aioclient_mock):
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    aioclient_mock.post(AUTH_LOGIN_URL, status=500, json=error_body("boom"))
    result = await _account_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_login_without_user_id_creates_no_entry(hass, aioclient_mock):
    mock_login(aioclient_mock, user_id=None)
    result = await _account_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert not hass.config_entries.async_entries("instabox")


async def test_the_same_account_twice_aborts(hass, aioclient_mock):
    account_entry(hass)
    mock_login(aioclient_mock)
    result = await _account_step(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_updates_the_entry(hass, aioclient_mock):
    entry = account_entry(hass, refreshToken="old")
    mock_login(aioclient_mock)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["input"] == "t…@example.com"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "code"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["refreshToken"] == REFRESH_TOKEN
    # The stored device id is kept.
    assert aioclient_mock.mock_calls[2][2]["deviceId"] == entry.data["deviceId"]


async def test_reauth_with_another_account_is_refused(hass, aioclient_mock):
    entry = account_entry(hass, refreshToken="old")
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    aioclient_mock.post(AUTH_LOGIN_URL, json=login_response(user_id="someone-else"))
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["refreshToken"] == "old"


async def test_reauth_send_failure_shows_an_error(hass, aioclient_mock):
    entry = account_entry(hass)
    aioclient_mock.post(AUTH_INIT_URL, status=503, text="")
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


# --- options -----------------------------------------------------------------------


async def test_tracking_options_menu_and_parcels(hass):
    entry = tracking_entry(hass, "OLD")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["parcels", "settings"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "parcels"}
    )
    assert result["step_id"] == "parcels"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "tracking_codes": [
                "https://track.instabox.com/sv/abc123xyz",
                " abc123xyz ",
                "def456",
                "",
            ]
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PARCELS] == [
        {"tracking_code": "ABC123XYZ"},
        {"tracking_code": "DEF456"},
    ]


async def test_the_parcel_id_is_accepted(hass):
    entry = tracking_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "parcels"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tracking_codes": ["hs123456789012"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_PARCELS] == [{"tracking_code": "HS123456789012"}]


async def test_invalid_code_is_refused(hass):
    entry = tracking_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "parcels"}
    )
    with patch(
        "custom_components.instabox.config_flow.valid_tracking_code",
        return_value=False,
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"tracking_codes": ["ABC"]}
        )
    assert result["errors"] == {"base": "invalid_tracking_code"}


async def test_tracking_settings_keep_the_parcels(hass):
    entry = tracking_entry(hass, "ABC")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"delivered_filter_type": "days", "delivered_filter_amount": 3},
    )
    assert entry.options == {
        CONF_PARCELS: [{"tracking_code": "ABC"}],
        "delivered_filter_type": "days",
        "delivered_filter_amount": 3,
    }


async def test_account_options_are_settings_only(hass):
    entry = account_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "settings"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"delivered_filter_type": "parcels", "delivered_filter_amount": 2},
    )
    assert entry.options["delivered_filter_amount"] == 2
    assert CONF_PARCELS not in entry.options


async def test_a_login_error_logs_the_status_and_field_shapes(
    hass, aioclient_mock, caplog
):
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    body = error_body("bad_request")
    body["error"]["message"] = f"locale is invalid for {CONFIRMED_ID}"
    aioclient_mock.post(AUTH_LOGIN_URL, status=400, json=body)
    result = await _account_step(hass)
    await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "1"})

    warnings = "\n".join(
        r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING
    )
    assert "locale is invalid" not in warnings
    assert "locale='sv-SE'" in caplog.text
    assert "countryCode='SE'" in caplog.text
    assert "verificationId: str(" in caplog.text
    assert CONFIRMED_ID not in caplog.text


async def test_the_country_starts_on_home_assistants_own(hass):
    hass.config.country = "NL"
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "account"}
    )
    schema = result["data_schema"].schema
    country = next(key for key in schema if key == "country")
    assert country.default() == "nl"


async def test_a_phone_without_an_account_goes_back_to_the_first_step(
    hass, aioclient_mock
):
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    body = error_body("bad_request")
    body["error"]["message"] = "Email is required to create a user"
    aioclient_mock.post(AUTH_LOGIN_URL, status=400, json=body)
    result = await _account_step(hass, value="+46701234567")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "1"}
    )

    assert result["step_id"] == "account"
    assert result["errors"] == {"base": "phone_without_account"}
    assert not hass.config_entries.async_entries("instabox")


async def test_a_phone_without_an_account_keeps_the_chosen_country(
    hass, aioclient_mock, caplog
):
    hass.config.country = "SE"
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    body = error_body("bad_request")
    body["error"]["message"] = "Email is required to create a user"
    aioclient_mock.post(AUTH_LOGIN_URL, status=400, json=body)
    result = await _account_step(hass, value="+4520123456", country="dk")
    with caplog.at_level(logging.WARNING):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": "1"}
        )

    country = next(key for key in result["data_schema"].schema if key == "country")
    assert country.default() == "dk"
    # A known case, so no request to report it.
    assert "not seen yet" not in caplog.text
