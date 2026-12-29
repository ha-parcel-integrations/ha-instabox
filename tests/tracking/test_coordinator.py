"""Tests for the tracking hub's coordinator."""

import logging
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.const import (
    CONF_DELIVERED_FILTER_TYPE,
    CONF_PARCELS,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_TRACKING,
    ParcelStatus,
)
from custom_components.instabox.tracking.api import InstaboxTrackingError
from custom_components.instabox.tracking.coordinator import InstaboxTrackingCoordinator
from tests.payloads import (
    ACTIVE_CODE,
    DELIVERED_CODE,
    box_sample,
    collected_sample,
    outgoing_sample,
)

OTHER_CODE = "IBXTEST0009"


def _entry(hass: HomeAssistant, *codes: str) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={
            CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
        },
    )
    entry.add_to_hass(hass)
    return entry


def _client(replies: dict) -> MagicMock:
    client = MagicMock()

    async def _get(code):
        reply = replies[code]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    client.async_get_parcel = AsyncMock(side_effect=_get)
    return client


async def test_tracked_codes_are_published(hass):
    entry = _entry(hass, ACTIVE_CODE, DELIVERED_CODE, OTHER_CODE)
    client = _client(
        {
            ACTIVE_CODE: box_sample(),
            DELIVERED_CODE: collected_sample(),
            OTHER_CODE: outgoing_sample(OTHER_CODE),
        }
    )
    coordinator = InstaboxTrackingCoordinator(hass, client, entry)
    await coordinator.async_refresh()

    assert [p["barcode"] for p in coordinator.data] == [ACTIVE_CODE]
    assert [p["barcode"] for p in coordinator.delivered] == [DELIVERED_CODE]
    assert [p["barcode"] for p in coordinator.outgoing] == [OTHER_CODE]
    assert coordinator.delivered_codes == {DELIVERED_CODE}

    # A delivered code is not fetched again, but stays published.
    client.async_get_parcel.reset_mock()
    await coordinator.async_refresh()
    fetched = [call.args[0] for call in client.async_get_parcel.call_args_list]
    assert DELIVERED_CODE not in fetched
    assert [p["barcode"] for p in coordinator.delivered] == [DELIVERED_CODE]


async def test_unknown_code_is_a_pending_placeholder(hass):
    entry = _entry(hass, ACTIVE_CODE)
    coordinator = InstaboxTrackingCoordinator(hass, _client({ACTIVE_CODE: None}), entry)
    await coordinator.async_refresh()
    parcel = coordinator.data[0]
    assert parcel["barcode"] == ACTIVE_CODE
    assert parcel["status"] is ParcelStatus.UNKNOWN


async def test_a_failure_keeps_the_last_payload_and_logs_once(hass, caplog):
    entry = _entry(hass, ACTIVE_CODE, OTHER_CODE)
    replies = {ACTIVE_CODE: box_sample(), OTHER_CODE: box_sample(OTHER_CODE)}
    coordinator = InstaboxTrackingCoordinator(hass, _client(replies), entry)
    await coordinator.async_refresh()

    replies[ACTIVE_CODE] = InstaboxTrackingError("HTTP 500", status_code=500)
    with caplog.at_level(logging.DEBUG):
        await coordinator.async_refresh()
        await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert {p["barcode"] for p in coordinator.data} == {ACTIVE_CODE, OTHER_CODE}
    assert caplog.text.count("Instabox fetch failed") == 1
    assert "still failing" in caplog.text

    replies[ACTIVE_CODE] = box_sample()
    with caplog.at_level(logging.INFO):
        await coordinator.async_refresh()
    assert "recovered" in caplog.text


async def test_the_full_code_is_never_logged(hass, caplog):
    """The code alone opens the order, and logs get pasted into public issues."""
    entry = _entry(hass, ACTIVE_CODE, OTHER_CODE)
    replies = {
        ACTIVE_CODE: aiohttp.ClientError(f"url='https://example.test/{ACTIVE_CODE}'"),
        OTHER_CODE: box_sample(OTHER_CODE),
    }
    coordinator = InstaboxTrackingCoordinator(hass, _client(replies), entry)
    with caplog.at_level(logging.DEBUG, logger="custom_components.instabox"):
        await coordinator.async_refresh()
        await coordinator.async_refresh()
        replies[ACTIVE_CODE] = box_sample()
        await coordinator.async_refresh()

    messages = [
        r.getMessage()
        for r in caplog.records
        if r.name.startswith("custom_components.instabox")
        and "Instabox fetch" in r.getMessage()
    ]
    assert len(messages) == 3
    assert all(ACTIVE_CODE[-4:] in message for message in messages)
    assert not any(ACTIVE_CODE in message for message in messages)


async def test_a_failed_first_fetch_keeps_the_parcel_and_the_polling(hass):
    """A delivered parcel next to it must not let polling stop."""
    entry = _entry(hass, DELIVERED_CODE, ACTIVE_CODE)
    replies = {
        DELIVERED_CODE: collected_sample(),
        ACTIVE_CODE: InstaboxTrackingError("HTTP 500", status_code=500),
    }
    coordinator = InstaboxTrackingCoordinator(hass, _client(replies), entry)

    # The second poll skips the delivered parcel, so every fetch in it fails.
    for _ in range(2):
        data = await coordinator._async_update_data()

        assert [parcel["barcode"] for parcel in data] == [ACTIVE_CODE]
        assert data[0]["status"] == ParcelStatus.UNKNOWN
        assert coordinator.update_interval is not None


async def test_a_failed_first_fetch_does_not_fake_a_delivery(hass):
    """After a restart, a parcel delivered long ago may fail its first fetch."""
    entry = _entry(hass, ACTIVE_CODE, DELIVERED_CODE)
    replies = {
        ACTIVE_CODE: box_sample(),
        DELIVERED_CODE: InstaboxTrackingError("HTTP 500", status_code=500),
    }
    coordinator = InstaboxTrackingCoordinator(hass, _client(replies), entry)

    fired = []
    for suffix in ("parcel_registered", "parcel_status_changed", "parcel_delivered"):
        hass.bus.async_listen(f"{DOMAIN}_{suffix}", lambda e: fired.append(e))

    await coordinator._async_update_data()
    await coordinator._async_update_data()
    replies[DELIVERED_CODE] = collected_sample()
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(coordinator.delivered) == 1
    assert fired == []


async def test_a_failed_fetch_does_not_forget_an_unknown_parcel(hass):
    """Its delivery must still fire when a request failed in between."""
    entry = _entry(hass, ACTIVE_CODE, DELIVERED_CODE)
    replies = {
        ACTIVE_CODE: box_sample(),
        DELIVERED_CODE: None,
    }
    coordinator = InstaboxTrackingCoordinator(hass, _client(replies), entry)

    fired = []
    for suffix in ("parcel_registered", "parcel_status_changed", "parcel_delivered"):
        hass.bus.async_listen(f"{DOMAIN}_{suffix}", lambda e: fired.append(e))

    await coordinator._async_update_data()
    replies[DELIVERED_CODE] = InstaboxTrackingError("HTTP 500", status_code=500)
    await coordinator._async_update_data()
    replies[DELIVERED_CODE] = collected_sample()
    await coordinator._async_update_data()
    await hass.async_block_till_done()

    assert len(coordinator.delivered) == 1
    assert [event.event_type for event in fired] == [f"{DOMAIN}_parcel_delivered"]


async def test_everything_failing_fails_the_poll(hass):
    entry = _entry(hass, ACTIVE_CODE)
    client = _client({ACTIVE_CODE: aiohttp.ClientError("down")})
    coordinator = InstaboxTrackingCoordinator(hass, client, entry)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success


async def test_unexpected_exception_propagates(hass):
    entry = _entry(hass, ACTIVE_CODE)
    client = _client({ACTIVE_CODE: RuntimeError("bug")})
    coordinator = InstaboxTrackingCoordinator(hass, client, entry)
    with pytest.raises(RuntimeError):
        await coordinator._async_update_data()


@pytest.mark.parametrize(("retry_after", "expected"), [(30.0, 30.0), (None, 120)])
async def test_429_backs_off(hass, retry_after, expected):
    entry = _entry(hass, ACTIVE_CODE)
    client = _client(
        {
            ACTIVE_CODE: InstaboxTrackingError(
                "HTTP 429", status_code=429, retry_after=retry_after
            )
        }
    )
    coordinator = InstaboxTrackingCoordinator(hass, client, entry)
    with pytest.raises(Exception) as err:
        await coordinator._async_update_data()
    assert err.value.retry_after == expected


async def test_nothing_tracked_stops_polling(hass):
    entry = _entry(hass)
    coordinator = InstaboxTrackingCoordinator(hass, _client({}), entry)
    await coordinator.async_refresh()
    assert coordinator.update_interval is None
    assert coordinator.last_success_time is not None


async def test_untracked_codes_are_forgotten(hass):
    entry = _entry(hass, ACTIVE_CODE)
    client = _client({ACTIVE_CODE: box_sample()})
    coordinator = InstaboxTrackingCoordinator(hass, client, entry)
    await coordinator.async_refresh()

    hass.config_entries.async_update_entry(entry, options={CONF_PARCELS: []})
    await coordinator.async_refresh()
    client.forget.assert_called_once_with(ACTIVE_CODE)
    assert coordinator.data == []
