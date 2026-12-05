"""Config flow for the Instabox parcel tracker integration.

Two sources, picked from a menu:

* **Account**: an e-mail address or phone number and a country
  (``async_step_account``), then the one-time code Instabox sends
  (``async_step_code``). One entry per account, keyed on the account's user id.
  Reauth sends a new code to the stored address and reuses the code step.
* **Tracking codes**: the keyless hub (``async_step_tracking``). One per
  installation, keyed on a fixed unique id; codes are added in its options.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
import uuid

import aiohttp
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .account.api import (
    InstaboxAccountClient,
    InstaboxAccountError,
    InstaboxInvalidCode,
    InstaboxInvalidInput,
    InstaboxPhoneWithoutAccount,
)
from .account.parcels import mask_input, normalize_input
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_CHANNEL,
    CONF_COUNTRY,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_DEVICE_ID,
    CONF_INPUT,
    CONF_PARCELS,
    CONF_REFRESH_TOKEN,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    COUNTRY_LOCALES,
    DEFAULT_COUNTRY,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    DOMAIN,
    SOURCE_ACCOUNT,
    SOURCE_TRACKING,
)
from .tracking.parcels import is_parcel_id, normalize_tracking_code, valid_tracking_code

CONF_CODE = "code"
TRACKING_TITLE = "Instabox (tracking codes)"


def _current_parcels(entry: ConfigEntry) -> list[dict[str, str]]:
    """Return a mutable copy of the tracked parcels list."""
    return [dict(item) for item in entry.options.get(CONF_PARCELS, [])]


def _clean_tracking_codes(values: list[str] | None) -> list[str]:
    """Normalise, drop blanks, and de-duplicate tracking codes."""
    codes: list[str] = []
    for value in values or []:
        code = normalize_tracking_code(value)
        if code and code not in codes:
            codes.append(code)
    return codes


def _account_schema(country: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_INPUT): selector.TextSelector(
                selector.TextSelectorConfig(
                    type=selector.TextSelectorType.TEXT, autocomplete="username"
                )
            ),
            # Translation keys must be lower case; the API takes upper case.
            vol.Required(
                CONF_COUNTRY, default=country.lower()
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[code.lower() for code in COUNTRY_LOCALES],
                    translation_key=CONF_COUNTRY,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    sort=True,
                )
            ),
        }
    )


_CODE_SCHEMA = vol.Schema({vol.Required(CONF_CODE): str})


def _delivered_options(current: Mapping[str, Any]) -> dict[Any, Any]:
    return {
        vol.Required(
            CONF_DELIVERED_FILTER_TYPE,
            default=current.get(
                CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE
            ),
        ): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=["days", "parcels"],
                translation_key=CONF_DELIVERED_FILTER_TYPE,
                mode=selector.SelectSelectorMode.LIST,
            )
        ),
        vol.Required(
            CONF_DELIVERED_FILTER_AMOUNT,
            default=current.get(
                CONF_DELIVERED_FILTER_AMOUNT, DEFAULT_DELIVERED_FILTER_AMOUNT
            ),
        ): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1, max=365, step=1, mode=selector.NumberSelectorMode.BOX
            )
        ),
    }


class InstaboxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the menu-driven configuration flow for Instabox."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise transient flow state."""
        self._input = ""
        self._channel = ""
        self._country = DEFAULT_COUNTRY
        self._device_id = ""
        self._verification_id = ""
        # An error to show when the flow is sent back to the first step.
        self._account_error: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> InstaboxOptionsFlowHandler:
        """Return the options flow handler."""
        return InstaboxOptionsFlowHandler()

    def _client(self) -> InstaboxAccountClient:
        return InstaboxAccountClient(
            async_get_clientsession(self.hass), country=self._country
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the two sources."""
        return self.async_show_menu(
            step_id="user", menu_options=[SOURCE_ACCOUNT, SOURCE_TRACKING]
        )

    async def async_step_tracking(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the tracking-code hub; codes are added in its options."""
        await self.async_set_unique_id(f"{DOMAIN}_{SOURCE_TRACKING}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=TRACKING_TITLE,
            data={CONF_SOURCE: SOURCE_TRACKING},
            options={
                CONF_PARCELS: [],
                CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
            },
        )

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the e-mail address or phone number and send a code to it."""
        errors: dict[str, str] = {}
        if self._account_error is not None:
            errors["base"], self._account_error = self._account_error, None
        # Only the first display: after an error the user's own pick stays.
        if user_input is None and self.source != "reauth" and not errors:
            # Start on Home Assistant's own country when Instabox serves it.
            if (home := (self.hass.config.country or "").upper()) in COUNTRY_LOCALES:
                self._country = home
        if user_input is not None:
            self._country = str(user_input[CONF_COUNTRY]).upper()
            normalized = normalize_input(user_input[CONF_INPUT], self._country)
            if normalized is None:
                errors[CONF_INPUT] = "invalid_input"
            else:
                self._input, self._channel = normalized
                self._device_id = str(uuid.uuid4())
                if (error := await self._async_send_code()) is None:
                    return await self.async_step_code()
                errors["base"] = error

        return self.async_show_form(
            step_id=SOURCE_ACCOUNT,
            data_schema=self.add_suggested_values_to_schema(
                _account_schema(self._country), user_input or {}
            ),
            errors=errors,
        )

    async def _async_send_code(self) -> str | None:
        """Ask Instabox to send a code; return an error key on failure."""
        try:
            self._verification_id = await self._client().async_init(
                self._input, self._channel
            )
        except InstaboxInvalidInput:
            return "invalid_input"
        except (InstaboxAccountError, aiohttp.ClientError):
            return "cannot_connect"
        return None

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the code, log in and create (or update) the entry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = self._client()
            try:
                verification_id = await client.async_confirm(
                    self._verification_id, user_input[CONF_CODE].strip()
                )
                await client.async_login(
                    verification_id, country=self._country, device_id=self._device_id
                )
            except InstaboxInvalidCode:
                errors["base"] = "invalid_code"
            except InstaboxPhoneWithoutAccount:
                self._account_error = "phone_without_account"
                return await self.async_step_account()
            except (InstaboxAccountError, aiohttp.ClientError):
                errors["base"] = "cannot_connect"
            else:
                # Without Instabox's own account id there is nothing stable to
                # key the entry on; the input would break a later reauth.
                if client.user_id is None:
                    errors["base"] = "cannot_connect"
                else:
                    return await self._async_finish(client)

        return self.async_show_form(
            step_id="code",
            data_schema=_CODE_SCHEMA,
            errors=errors,
            description_placeholders={"input": mask_input(self._input, self._channel)},
        )

    async def _async_finish(self, client: InstaboxAccountClient) -> ConfigFlowResult:
        await self.async_set_unique_id(client.user_id)
        data = {
            CONF_SOURCE: SOURCE_ACCOUNT,
            CONF_INPUT: self._input,
            CONF_CHANNEL: self._channel,
            CONF_COUNTRY: self._country,
            CONF_DEVICE_ID: self._device_id,
            CONF_ACCESS_TOKEN: client.access_token,
            CONF_ACCESS_TOKEN_EXPIRES_AT: client.expires_at,
            CONF_REFRESH_TOKEN: client.refresh_token,
        }
        if self.source == "reauth":
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            await client.async_public_login()
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data=data
            )
        self._abort_if_unique_id_configured()
        await client.async_public_login()
        return self.async_create_entry(
            title=f"Instabox ({mask_input(self._input, self._channel)})",
            data=data,
            options={
                CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauth: the stored sign-in no longer works."""
        self._input = entry_data.get(CONF_INPUT, "")
        self._channel = entry_data.get(CONF_CHANNEL, "")
        self._country = entry_data.get(CONF_COUNTRY, DEFAULT_COUNTRY)
        # The same device id as before, so the account sees the same device.
        self._device_id = entry_data.get(CONF_DEVICE_ID) or str(uuid.uuid4())
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Send a new code to the stored e-mail address or phone number."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (error := await self._async_send_code()) is None:
                return await self.async_step_code()
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            errors=errors,
            description_placeholders={"input": mask_input(self._input, self._channel)},
        )


class InstaboxOptionsFlowHandler(OptionsFlow):
    """An account gets its settings; the tracking hub its parcels and settings.

    Both apply live through the entry's update listener, no reload.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Branch on the entry's source."""
        if self.config_entry.data.get(CONF_SOURCE) == SOURCE_TRACKING:
            return self.async_show_menu(
                step_id="init", menu_options=["parcels", "settings"]
            )
        return await self.async_step_settings()

    async def async_step_parcels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and handle the complete tracked-code list."""
        errors: dict[str, str] = {}
        if user_input is not None:
            codes = _clean_tracking_codes(user_input.get("tracking_codes"))
            if any(is_parcel_id(code) for code in codes):
                errors["base"] = "parcel_id_not_tracking_code"
            elif any(not valid_tracking_code(code) for code in codes):
                errors["base"] = "invalid_tracking_code"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
                    },
                )
        current_codes = [
            p[CONF_TRACKING_CODE] for p in _current_parcels(self.config_entry)
        ]
        schema = vol.Schema(
            {
                vol.Optional("tracking_codes"): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                )
            }
        )
        return self.async_show_form(
            step_id="parcels",
            data_schema=self.add_suggested_values_to_schema(
                schema, {"tracking_codes": current_codes}
            ),
            errors=errors,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and handle the delivered-parcels retention."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    **self.config_entry.options,
                    CONF_DELIVERED_FILTER_TYPE: user_input[CONF_DELIVERED_FILTER_TYPE],
                    CONF_DELIVERED_FILTER_AMOUNT: int(
                        user_input[CONF_DELIVERED_FILTER_AMOUNT]
                    ),
                },
            )
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(_delivered_options(self.config_entry.options)),
        )
