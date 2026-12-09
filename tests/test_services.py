"""Tests for the Instabox services (track_parcel / untrack_parcel)."""

from unittest.mock import AsyncMock, patch

from homeassistant.exceptions import ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.const import CONF_PARCELS, CONF_TRACKING_CODE, DOMAIN
from custom_components.instabox.services import async_setup_services

from .payloads import (
    ACTIVE_CODE,
    account_entry,
    box_sample,
    card,
    cards,
    mock_box,
    mock_inbox,
)

_SAMPLE = box_sample()


async def _setup(hass, parcels: list[dict] | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={CONF_PARCELS: parcels or []},
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_track_parcel_adds_to_options(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: "EXAMPLE999999"},
            blocking=True,
        )
        await hass.async_block_till_done()

    parcels = entry.options[CONF_PARCELS]
    assert parcels == [{CONF_TRACKING_CODE: "EXAMPLE999999"}]


async def test_track_parcel_normalizes_code(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: "  example999999 "},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "EXAMPLE999999"}]


async def test_track_parcel_accepts_any_non_empty_code(hass):
    """A short/odd-shaped code is accepted — formats vary too much to gate on."""
    entry = await _setup(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN, "track_parcel", {CONF_TRACKING_CODE: "abc"}, blocking=True
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "ABC"}]


async def test_track_parcel_rejects_empty_code(hass):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "track_parcel", {CONF_TRACKING_CODE: ""}, blocking=True
        )


async def test_track_parcel_duplicate_is_noop(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        for _ in range(2):
            await hass.services.async_call(
                DOMAIN,
                "track_parcel",
                {CONF_TRACKING_CODE: "EXAMPLE999999"},
                blocking=True,
            )
            await hass.async_block_till_done()

    assert len(entry.options[CONF_PARCELS]) == 1


async def test_untrack_parcel_removes_from_options(hass):
    entry = await _setup(hass, parcels=[{CONF_TRACKING_CODE: "EXAMPLE999999"}])
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: "EXAMPLE999999"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert entry.options[CONF_PARCELS] == []


async def test_untrack_unknown_code_is_noop(hass):
    entry = await _setup(hass, parcels=[{CONF_TRACKING_CODE: "EXAMPLE999999"}])
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "untrack_parcel",
            {CONF_TRACKING_CODE: "EXAMPLE000000"},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(entry.options[CONF_PARCELS]) == 1


async def test_track_parcel_takes_a_tracking_link(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: "https://track.instabox.com/da/abc123"},
            blocking=True,
        )
        await hass.async_block_till_done()
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "ABC123"}]


async def test_track_parcel_takes_the_parcel_id(hass):
    entry = await _setup(hass)
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_SAMPLE),
    ):
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: "hs123456789012"},
            blocking=True,
        )
        await hass.async_block_till_done()
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: "HS123456789012"}]


async def test_tracking_services_need_the_tracking_hub(hass, aioclient_mock):
    mock_inbox(aioclient_mock)
    entry = account_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for service in ("track_parcel", "untrack_parcel"):
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(
                DOMAIN, service, {CONF_TRACKING_CODE: "ABC"}, blocking=True
            )
        assert err.value.translation_key == "no_tracking_hub"


async def test_track_parcel_with_contents_needs_a_loaded_hub(hass):
    entry = await _setup(hass)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    async_setup_services(hass)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "track_parcel",
            {CONF_TRACKING_CODE: "ABC", "contents": "Shoes"},
            blocking=True,
        )
    assert err.value.translation_key == "not_loaded"


async def test_update_contents_picks_the_entry(hass, aioclient_mock):
    mock_inbox(aioclient_mock, active=cards(receiving=[card()]))
    mock_box(aioclient_mock, box_sample())
    account = account_entry(hass)
    assert await hass.config_entries.async_setup(account.entry_id)
    hub = await _setup(hass)
    await hass.async_block_till_done()

    # Two entries loaded: the one that lists the code gets the text.
    await hass.services.async_call(
        DOMAIN,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Shoes"},
        blocking=True,
    )
    assert account.runtime_data.coordinator.data[0]["contents"] == "Shoes"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {CONF_TRACKING_CODE: "NOWHERE", "contents": "x"},
            blocking=True,
        )
    assert err.value.translation_key == "update_contents_entry_required"

    await hass.services.async_call(
        DOMAIN,
        "update_contents",
        {
            CONF_TRACKING_CODE: "NOWHERE",
            "contents": "x",
            "config_entry_id": hub.entry_id,
        },
        blocking=True,
    )
    assert hub.runtime_data.coordinator.contents_store.get("NOWHERE") == "x"

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {CONF_TRACKING_CODE: "X", "config_entry_id": "nope"},
            blocking=True,
        )
    assert err.value.translation_key == "unknown_entry"

    # One entry going away leaves the services for the other.
    assert await hass.config_entries.async_unload(hub.entry_id)
    assert hass.services.has_service(DOMAIN, "update_contents")
