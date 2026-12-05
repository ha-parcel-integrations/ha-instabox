"""Tests for Instabox setup and unload."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.const import (
    AUTH_REFRESH_URL,
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DOMAIN,
)
from custom_components.instabox.tracking.api import InstaboxTrackingError

from .payloads import (
    ACTIVE_CODE,
    NEW_ACCESS_TOKEN,
    NEW_REFRESH_TOKEN,
    account_entry,
    box_sample as _sample,
    card,
    cards,
    mock_box,
    mock_inbox,
    refresh_response,
)

OTHER_CODE = "EXAMPLE222222"


async def test_setup_and_unload(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_sample()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # The active parcel produced a per-parcel sensor and the summary sensor.
    incoming = hass.states.get("sensor.instabox_tracking_codes_incoming_parcels")
    assert incoming is not None
    assert incoming.state == "1"

    # Services registered on setup...
    assert hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED

    # ...and removed on unload (single-instance integration).
    assert not hass.services.has_service(DOMAIN, "track_parcel")


async def test_setup_retries_when_first_refresh_fails(hass):
    """When the first data fetch fails, setup retries from the entry itself.

    The first refresh runs in __init__.py before platforms are forwarded, so a
    failure raises ConfigEntryNotReady from the entry setup (SETUP_RETRY) rather
    than — too late — from a forwarded platform.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(side_effect=InstaboxTrackingError("Instabox unreachable")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_per_parcel_sensor_spawn_and_remove(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    mock = AsyncMock(return_value=_sample())
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        registry = er.async_get(hass)
        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{ACTIVE_CODE}"
        )

        # The next poll returns a different tracking code: the summary sensor
        # spawns a new per-parcel sensor and removes the stale one.
        mock.return_value = _sample(OTHER_CODE)
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()

        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{OTHER_CODE}"
        )
        assert (
            registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_{ACTIVE_CODE}"
            )
            is None
        )


async def test_options_update_applies_live_without_reload(hass):
    """Adding a parcel via options refreshes the coordinator immediately."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    mock = AsyncMock(return_value=_sample())
    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        mock.side_effect = lambda code: _sample(code)
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_PARCELS: [
                    {CONF_TRACKING_CODE: ACTIVE_CODE},
                    {CONF_TRACKING_CODE: OTHER_CODE},
                ],
            },
        )
        await hass.async_block_till_done()

    incoming = hass.states.get("sensor.instabox_tracking_codes_incoming_parcels")
    assert incoming.state == "2"


async def test_entry_write_without_an_options_change_does_not_refresh(hass):
    """A write that changed no option must not poll.

    Home Assistant notifies the update listener on every
    ``async_update_entry``, and ``async_request_refresh`` ignores the "Enable
    polling for updates" system option — so a coordinator that persists a
    token or a learned identifier onto the entry must not turn that write into
    a poll.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.instabox.tracking.api.InstaboxTrackingClient.async_get_parcel",
        new=AsyncMock(return_value=_sample()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        refresh = AsyncMock()
        with patch.object(
            entry.runtime_data.coordinator, "async_request_refresh", new=refresh
        ):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, "persisted_by_the_coordinator": "value"}
            )
            await hass.async_block_till_done()
            assert refresh.call_count == 0

            hass.config_entries.async_update_entry(
                entry,
                options={
                    **entry.options,
                    CONF_PARCELS: [
                        {CONF_TRACKING_CODE: ACTIVE_CODE},
                        {CONF_TRACKING_CODE: OTHER_CODE},
                    ],
                },
            )
            await hass.async_block_till_done()
            assert refresh.call_count == 1


async def test_account_setup_persists_a_rotated_token_without_polling(
    hass, aioclient_mock
):
    soon = (datetime.now(UTC) + timedelta(seconds=10)).isoformat()
    aioclient_mock.post(AUTH_REFRESH_URL, json=refresh_response())
    mock_inbox(aioclient_mock, active=cards(receiving=[card()]))
    mock_box(aioclient_mock, _sample())
    entry = account_entry(hass, expiry=soon)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["accessToken"] == NEW_ACCESS_TOKEN
    assert entry.data["refreshToken"] == NEW_REFRESH_TOKEN
    # The token write is not an options edit, so it triggers no extra poll.
    inbox_calls = [c for c in aioclient_mock.mock_calls if "cards/active" in str(c[1])]
    assert len(inbox_calls) == 1
    assert (
        hass.states.get("sensor.instabox_t_example_com_incoming_parcels").state == "1"
    )


async def test_account_without_a_refresh_token_asks_to_sign_in(hass):
    entry = account_entry(hass, refreshToken=None)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(
        flow["context"]["source"] == "reauth"
        for flow in hass.config_entries.flow.async_progress()
    )
