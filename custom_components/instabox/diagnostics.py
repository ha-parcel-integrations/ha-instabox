"""Diagnostics support for the Instabox parcel tracker integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import InstaboxConfigEntry
from .account.coordinator import InstaboxAccountCoordinator
from .const import CONF_SOURCE
from .tracking.coordinator import InstaboxTrackingCoordinator

# Diagnostics are pasted into public issues. ``async_redact_data`` matches key
# names at any depth, so a nested block is covered by naming the block.
TO_REDACT = {
    # the account's sign-in, spelled as stored in the entry
    "accessToken",
    "accessTokenExpiresAt",
    "refreshToken",
    "deviceId",
    "userId",
    "input",
    "verificationId",
    # every order identity: a token reads the order without a password
    "token",
    "orderToken",
    "authToken",
    "id",
    "trackingId",
    "authCode",
    "canonicalUrl",
    "lockerIdentifier",
    "identifier",
    # canonical fields we publish ourselves
    "tracking_code",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "url",
    "pickup_point",
    # inbox card display copy, which can name a shop, a place or a person
    "title",
    "description",
    "destination",
    "logoUrl",
    # physical access codes (also kept out of raw)
    "identification",
    "identificationAtLocker",
    "deliveryPinCode",
    "entryAccessCode",
    "doorCode",
    # the recipient, and every block that spells out where they live
    "consumer",
    "consumerAddress",
    "address",
    "lockerAddress",
    "coordinate",
    "street",
    "street2",
    "postalCode",
    "city",
    "directions",
    "email",
    "phoneNumber",
    "name",
    # the driver, and the merchant's support contacts
    "driver",
    "supportEmail",
    "supportPhone",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: InstaboxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for an Instabox config entry."""
    coordinator = entry.runtime_data.coordinator
    skipped = (
        len(coordinator.delivered_codes)
        if isinstance(coordinator, InstaboxTrackingCoordinator)
        else 0
    )
    cards = (
        await coordinator.async_card_report()
        if isinstance(coordinator, InstaboxAccountCoordinator)
        else None
    )
    return {
        "source": entry.data.get(CONF_SOURCE),
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "entry_options": async_redact_data(dict(entry.options), TO_REDACT),
        "polling": {
            "tier_minutes": coordinator.current_tier_minutes,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            "suspended": coordinator.update_interval is None,
        },
        "counts": {
            "incoming_active": len(coordinator.data or []),
            "delivered": len(coordinator.delivered),
            "outgoing_active": len(coordinator.outgoing),
            "outgoing_delivered": len(coordinator.delivered_outgoing),
            "skipped_from_fetch": skipped,
        },
        "incoming": async_redact_data(coordinator.data or [], TO_REDACT),
        "delivered": async_redact_data(coordinator.delivered, TO_REDACT),
        "outgoing": async_redact_data(coordinator.outgoing, TO_REDACT),
        "outgoing_delivered": async_redact_data(
            coordinator.delivered_outgoing, TO_REDACT
        ),
        # Per inbox card: which list it came from, what each read step
        # answered and the shape of the app's own detail page. No values.
        "cards": cards,
    }
