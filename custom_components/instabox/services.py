"""Services for the Instabox parcel tracker integration.

``instabox.track_parcel`` / ``instabox.untrack_parcel`` add or remove a code on
the tracking hub, so a dashboard button can start tracking a parcel. An
account finds its parcels itself, so these act on the tracking hub only.
``instabox.update_contents`` sets or clears the text describing what is in a
parcel, on whichever entry lists the code.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
import voluptuous as vol

from .const import (
    CONF_CONFIG_ENTRY_ID,
    CONF_CONTENTS,
    CONF_PARCELS,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_TRACKING,
)
from .contents import ContentsStore, normalize_code
from .tracking.parcels import is_parcel_id, normalize_tracking_code

SERVICE_TRACK_PARCEL = "track_parcel"
SERVICE_UNTRACK_PARCEL = "untrack_parcel"
SERVICE_UPDATE_CONTENTS = "update_contents"

_TRACK_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRACKING_CODE): cv.string,
        vol.Optional(CONF_CONTENTS): cv.string,
    }
)
_UNTRACK_SCHEMA = vol.Schema({vol.Required(CONF_TRACKING_CODE): cv.string})
_UPDATE_CONTENTS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TRACKING_CODE): cv.string,
        vol.Optional(CONF_CONTENTS): cv.string,
        vol.Optional(CONF_CONFIG_ENTRY_ID): cv.string,
    }
)


def _error(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _tracking_hub(hass: HomeAssistant) -> ConfigEntry:
    """Return the tracking hub, or raise when there is none."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(CONF_SOURCE) == SOURCE_TRACKING:
            return entry
    raise _error("no_tracking_hub")


def _tracking_code(call: ServiceCall) -> str:
    code = normalize_tracking_code(call.data[CONF_TRACKING_CODE])
    if not code:
        raise _error("tracking_code_required")
    if is_parcel_id(code):
        raise _error("parcel_id_not_tracking_code")
    return code


def _loaded_coordinator(entry: ConfigEntry):
    if entry.state is not ConfigEntryState.LOADED:
        raise _error("not_loaded")
    return entry.runtime_data.coordinator


def async_setup_services(hass: HomeAssistant) -> None:
    """Register the Instabox services (idempotent)."""
    if hass.services.has_service(DOMAIN, SERVICE_UPDATE_CONTENTS):
        return

    async def _track(call: ServiceCall) -> None:
        code = _tracking_code(call)
        entry = _tracking_hub(hass)
        has_contents = CONF_CONTENTS in call.data
        coordinator = _loaded_coordinator(entry) if has_contents else None

        parcels = [dict(p) for p in entry.options.get(CONF_PARCELS, [])]
        if any(p.get(CONF_TRACKING_CODE) == code for p in parcels):
            # Already tracked: only a changed contents value does anything.
            if coordinator is not None and coordinator.contents_store.async_set(
                code, call.data[CONF_CONTENTS]
            ):
                coordinator.async_reapply_contents()
            return
        if coordinator is not None:
            # Stored before the options write, whose listener refreshes.
            coordinator.contents_store.async_set(code, call.data[CONF_CONTENTS])
        parcels.append({CONF_TRACKING_CODE: code})
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_PARCELS: parcels}
        )

    async def _untrack(call: ServiceCall) -> None:
        code = normalize_tracking_code(call.data[CONF_TRACKING_CODE])
        entry = _tracking_hub(hass)
        if entry.state is ConfigEntryState.LOADED:
            store = entry.runtime_data.coordinator.contents_store
        else:
            # The text is still on disk and would return when the code is re-tracked.
            store = ContentsStore(hass, entry.entry_id)
            await store.async_load()
        store.async_set(code, None)
        current = entry.options.get(CONF_PARCELS, [])
        kept = [p for p in current if p.get(CONF_TRACKING_CODE) != code]
        if len(kept) != len(current):
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_PARCELS: kept}
            )

    async def _update_contents(call: ServiceCall) -> None:
        code = normalize_code(normalize_tracking_code(call.data[CONF_TRACKING_CODE]))
        if not code:
            raise _error("tracking_code_required")
        loaded = [
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]
        if not loaded:
            raise _error("not_loaded")
        if entry_id := call.data.get(CONF_CONFIG_ENTRY_ID):
            targets = [entry for entry in loaded if entry.entry_id == entry_id]
            if not targets:
                raise _error("unknown_entry", entry_id=entry_id)
        elif len(loaded) == 1:
            targets = loaded
        else:
            # A code can sit in two entries, so every entry that lists it gets
            # the value; guessing one would write to the wrong account.
            targets = [
                entry
                for entry in loaded
                if code in entry.runtime_data.coordinator.known_codes
            ]
            if not targets:
                raise _error("update_contents_entry_required")
        for entry in targets:
            coordinator = entry.runtime_data.coordinator
            if coordinator.contents_store.async_set(code, call.data.get(CONF_CONTENTS)):
                coordinator.async_reapply_contents()

    hass.services.async_register(
        DOMAIN, SERVICE_TRACK_PARCEL, _track, schema=_TRACK_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_UNTRACK_PARCEL, _untrack, schema=_UNTRACK_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_CONTENTS,
        _update_contents,
        schema=_UPDATE_CONTENTS_SCHEMA,
    )


def async_unload_services(hass: HomeAssistant) -> None:
    """Remove the Instabox services once the last entry is unloaded."""
    for service in (
        SERVICE_TRACK_PARCEL,
        SERVICE_UNTRACK_PARCEL,
        SERVICE_UPDATE_CONTENTS,
    ):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
