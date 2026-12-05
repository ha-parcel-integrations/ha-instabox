"""Instabox parcel tracker custom component for Home Assistant."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .account.api import InstaboxAccountClient
from .account.coordinator import InstaboxAccountCoordinator
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_COUNTRY,
    CONF_REFRESH_TOKEN,
    CONF_SOURCE,
    DEFAULT_COUNTRY,
    DOMAIN,
    PLATFORMS,
    SOURCE_ACCOUNT,
)
from .contents import ContentsStore
from .coordinator import InstaboxCoordinator
from .services import async_setup_services, async_unload_services
from .tracking.api import InstaboxTrackingClient
from .tracking.coordinator import InstaboxTrackingCoordinator


@dataclass
class InstaboxData:
    """Runtime data attached to an Instabox config entry."""

    coordinator: InstaboxCoordinator
    # The options as last applied, so an entry write that changed no option
    # (a rotated token) is not mistaken for an options edit.
    options: Mapping[str, object] = field(default_factory=dict)


type InstaboxConfigEntry = ConfigEntry[InstaboxData]


async def async_setup_entry(hass: HomeAssistant, entry: InstaboxConfigEntry) -> bool:
    """Set up an Instabox account or the tracking hub from a config entry."""
    session = async_get_clientsession(hass)
    tracking = InstaboxTrackingClient(session)
    coordinator: InstaboxCoordinator

    if entry.data.get(CONF_SOURCE) == SOURCE_ACCOUNT:
        if not entry.data.get(CONF_REFRESH_TOKEN):
            raise ConfigEntryAuthFailed("No Instabox sign-in stored")

        @callback
        def _persist_tokens(
            access_token: str, expires_at: Any, refresh_token: str
        ) -> None:
            # The refresh token rotates: a restart with the old one would be
            # signed out, so the new pair is saved the moment it arrives.
            hass.config_entries.async_update_entry(
                entry,
                data={
                    **entry.data,
                    CONF_ACCESS_TOKEN: access_token,
                    CONF_ACCESS_TOKEN_EXPIRES_AT: expires_at,
                    CONF_REFRESH_TOKEN: refresh_token,
                },
            )

        client = InstaboxAccountClient(
            session,
            access_token=entry.data.get(CONF_ACCESS_TOKEN),
            expires_at=entry.data.get(CONF_ACCESS_TOKEN_EXPIRES_AT),
            refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
            token_callback=_persist_tokens,
            country=entry.data.get(CONF_COUNTRY, DEFAULT_COUNTRY),
        )
        coordinator = InstaboxAccountCoordinator(hass, client, tracking, entry)
    else:
        coordinator = InstaboxTrackingCoordinator(hass, tracking, entry)

    await coordinator.contents_store.async_load()

    # Before forwarding: a failure here fails the whole entry cleanly, so Home
    # Assistant retries it (or starts reauth) instead of half-setting it up.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = InstaboxData(
        coordinator=coordinator, options=dict(entry.options)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Options apply live through a refresh, never a reload, so added or removed
    # parcels show at once; on the tracking hub this also resumes a suspended
    # poll.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    async_setup_services(hass)
    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: InstaboxConfigEntry
) -> None:
    """Refresh after an options edit, and only then.

    Home Assistant calls an update listener on every entry write, including
    the token rotation an account persists, so the options are compared first.
    """
    data = entry.runtime_data
    if entry.options == data.options:
        return
    data.options = dict(entry.options)
    await data.coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: InstaboxConfigEntry) -> bool:
    """Unload an Instabox config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    # The services stay while any other entry is still loaded.
    if not any(
        other.entry_id != entry.entry_id and other.state is ConfigEntryState.LOADED
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        async_unload_services(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: InstaboxConfigEntry) -> None:
    """Delete the contents the user set for the removed entry."""
    await ContentsStore(hass, entry.entry_id).async_remove()
