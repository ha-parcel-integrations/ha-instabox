"""Tests for diagnostics: everything personal or secret is redacted."""

import json

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.const import (
    CONF_DELIVERED_FILTER_TYPE,
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DOMAIN,
)
from custom_components.instabox.diagnostics import async_get_config_entry_diagnostics

from .payloads import (
    ACCESS_TOKEN,
    ACTIVE_CODE,
    DEVICE_ID,
    EMAIL,
    REFRESH_TOKEN,
    USER_ID,
    account_entry,
    box_sample,
    card,
    cards,
    delivery_sample,
    envelope,
    meta_url,
    mock_box,
    mock_inbox,
    order_url,
    start_page_url,
)


async def test_tracking_hub_diagnostics(hass, aioclient_mock):
    sample = delivery_sample(ACTIVE_CODE)
    aioclient_mock.get(meta_url(ACTIVE_CODE), json=envelope(sample["meta"]))
    aioclient_mock.get(order_url(ACTIVE_CODE), json=envelope({"conspectus": sample}))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={
            CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result, default=str)

    assert result["source"] == "tracking"
    assert result["counts"]["incoming_active"] == 1
    assert result["polling"]["suspended"] is False
    assert ACTIVE_CODE not in text
    assert "Example Shop" not in text
    for secret in ("9876", "5555", "4321"):
        assert secret not in text
    assert result["incoming"][0]["status"] == "out_for_delivery"


async def test_account_diagnostics(hass, aioclient_mock):
    mock_inbox(aioclient_mock, active=cards(receiving=[card()]))
    mock_box(aioclient_mock, box_sample())
    aioclient_mock.get(
        start_page_url("locker", ACTIVE_CODE),
        json={"sections": [{"type": "titleCard", "content": {"text": "Ready"}}]},
    )
    entry = account_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result, default=str)

    for secret in (ACCESS_TOKEN, REFRESH_TOKEN, DEVICE_ID, USER_ID, EMAIL, ACTIVE_CODE):
        assert secret not in text
    assert "card-0001" not in text
    assert "Instabox Example Store" not in text
    assert result["entry_data"]["channel"] == "email"
    assert result["incoming"][0]["raw"]["account_card"]["meta"]["type"] == "locker"
    assert result["counts"]["skipped_from_fetch"] == 0
    [report] = result["cards"]
    assert report["bucket"] == "active"
    assert report["read_through"] == "the card's own token"
    assert report["start_page"]["sections"] == [
        {"type": "titleCard", "content_keys": ["text"]}
    ]
    assert "Ready" not in text


async def test_tracking_hub_diagnostics_have_no_card_report(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        data={"source": "tracking"},
        options={CONF_PARCELS: []},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["cards"] is None
