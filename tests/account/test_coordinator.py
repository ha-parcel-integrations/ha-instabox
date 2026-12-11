"""Tests for the account coordinator: the inbox split and the status bridge."""

import logging
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.account.api import (
    InstaboxAccountError,
    InstaboxAuthError,
)
from custom_components.instabox.account.coordinator import (
    InstaboxAccountCoordinator,
    describe_start_page,
)
from custom_components.instabox.const import (
    CONF_DELIVERED_FILTER_TYPE,
    CONF_SOURCE,
    DOMAIN,
    INACTIVE_UNREAD_POLLS,
    MID_INTERVAL_MINUTES,
    SOURCE_ACCOUNT,
    ParcelStatus,
)
from custom_components.instabox.tracking.api import InstaboxTrackingError
from tests.payloads import (
    ACTIVE_CODE,
    DELIVERED_CODE,
    ORDER_TOKEN,
    box_sample,
    card,
    cards,
    collected_sample,
)

SENT_CODE = "IBXTEST0005"


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="user-0001",
        data={CONF_SOURCE: SOURCE_ACCOUNT},
        options={CONF_DELIVERED_FILTER_TYPE: "parcels"},
    )
    entry.add_to_hass(hass)
    return entry


def _account(active: dict, inactive: dict | None = None, meta: dict | None = None):
    client = MagicMock()

    async def _cards(*, active: bool):
        return replies["active"] if active else replies["inactive"]

    replies = {"active": active, "inactive": inactive or cards()}
    client.async_get_cards = AsyncMock(side_effect=_cards)
    client.async_get_order_meta = AsyncMock(return_value=meta)
    client.replies = replies
    return client


def _tracking(orders: dict):
    client = MagicMock()

    async def _get(code):
        reply = orders.get(code)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    client.async_get_parcel = AsyncMock(side_effect=_get)
    client.orders = orders
    return client


async def test_receiving_and_sending_split(hass, entry):
    sent = box_sample(SENT_CODE, status="Collected")
    account = _account(
        cards(receiving=[card()], sending=[card(token=SENT_CODE, card_id="card-2")])
    )
    tracking = _tracking({ACTIVE_CODE: box_sample(), SENT_CODE: sent})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()

    assert [p["barcode"] for p in coordinator.data] == [ACTIVE_CODE]
    assert [p["barcode"] for p in coordinator.outgoing] == [SENT_CODE]
    parcel = coordinator.data[0]
    assert parcel["status"] is ParcelStatus.REGISTERED
    assert parcel["raw"]["account_card"]["meta"]["id"] == "card-0001"
    assert parcel["raw"]["token"] == ACTIVE_CODE
    # An account never stops polling: a poll is how new parcels show up.
    assert coordinator.current_tier_minutes == MID_INTERVAL_MINUTES


async def test_bridge_one_uses_the_card_token_and_caches_it(hass, entry, caplog):
    account = _account(cards(receiving=[card()]))
    tracking = _tracking({ACTIVE_CODE: box_sample()})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()
        await coordinator.async_refresh()

    account.async_get_order_meta.assert_not_called()
    # The card's own token is the confirmed route, so it no longer asks for a report.
    assert "through the card's own token" not in caplog.text


async def test_bridge_two_uses_the_order_routers_token(hass, entry, caplog):
    account = _account(cards(receiving=[card()]), meta={"orderToken": ORDER_TOKEN})
    tracking = _tracking({ORDER_TOKEN: box_sample(ORDER_TOKEN)})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()

    assert coordinator.data[0]["barcode"] == ORDER_TOKEN
    assert "through the order router's orderToken" in caplog.text

    # The winning token is used straight away next time.
    account.async_get_order_meta.reset_mock()
    tracking.async_get_parcel.reset_mock()
    await coordinator.async_refresh()
    account.async_get_order_meta.assert_not_called()
    assert [c.args[0] for c in tracking.async_get_parcel.call_args_list] == [
        ORDER_TOKEN
    ]


async def test_a_lost_winning_token_bridges_again(hass, entry):
    account = _account(cards(receiving=[card()]))
    tracking = _tracking({ACTIVE_CODE: box_sample()})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()

    coordinator._winning["card-0001"] = "GONE"
    await coordinator.async_refresh()
    assert coordinator.data[0]["barcode"] == ACTIVE_CODE


@pytest.mark.parametrize(
    "meta",
    [None, {"type": "locker"}, {"orderToken": ACTIVE_CODE}, {"orderToken": "NOPE"}],
)
async def test_fallback_is_unknown_with_the_badge_type(hass, entry, caplog, meta):
    account = _account(cards(receiving=[card(badge="READY")]), meta=meta)
    tracking = _tracking({})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()

    parcel = coordinator.data[0]
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] == "READY"
    assert parcel["raw"] == card(badge="READY")
    assert "could not read the status" in caplog.text
    if meta == {"type": "locker"}:
        assert "answered without an orderToken" in caplog.text


async def test_order_router_refusal_falls_back(hass, entry):
    account = _account(cards(receiving=[card()]))
    account.async_get_order_meta = AsyncMock(
        side_effect=InstaboxAccountError("HTTP 403", status_code=403)
    )
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    await coordinator.async_refresh()
    assert coordinator.data[0]["status"] is ParcelStatus.UNKNOWN


async def test_card_without_a_token_falls_back(hass, entry):
    account = _account(cards(receiving=[card(token=None)]))
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    await coordinator.async_refresh()
    assert coordinator.data[0]["barcode"] == "card-0001"


async def test_keyless_card_is_skipped(hass, entry, caplog):
    blank = card(token=None, card_id=None)
    account = _account(cards(receiving=[blank]), cards(receiving=[blank]))
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()
    assert coordinator.data == []
    assert caplog.text.count("neither an id nor a token") == 1


async def test_inactive_card_is_resolved_once(hass, entry):
    account = _account(
        cards(),
        cards(receiving=[card(token=DELIVERED_CODE, card_id="card-9")]),
    )
    tracking = _tracking({DELIVERED_CODE: collected_sample()})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()
    await coordinator.async_refresh()

    assert [p["barcode"] for p in coordinator.delivered] == [DELIVERED_CODE]
    assert tracking.async_get_parcel.call_count == 1


async def test_inactive_card_that_is_not_delivered_is_left_out(hass, entry):
    returned = box_sample(DELIVERED_CODE, status="ReturnedToMerchant")
    account = _account(cards(), cards(receiving=[card(token=DELIVERED_CODE)]))
    coordinator = InstaboxAccountCoordinator(
        hass, account, _tracking({DELIVERED_CODE: returned}), entry
    )
    await coordinator.async_refresh()
    assert coordinator.data == []
    assert coordinator.delivered == []


async def test_inactive_transient_failure_is_retried(hass, entry):
    account = _account(cards(), cards(receiving=[card(token=DELIVERED_CODE)]))
    tracking = _tracking({DELIVERED_CODE: aiohttp.ClientError("down")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()
    assert coordinator.delivered == []

    tracking.orders[DELIVERED_CODE] = collected_sample()
    await coordinator.async_refresh()
    assert [p["barcode"] for p in coordinator.delivered] == [DELIVERED_CODE]


async def test_inactive_card_the_bridge_cannot_read_is_tried_again(hass, entry):
    account = _account(cards(), cards(receiving=[card(token=DELIVERED_CODE)]))
    tracking = _tracking({})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()
    assert coordinator.delivered == []

    tracking.orders[DELIVERED_CODE] = collected_sample()
    await coordinator.async_refresh()
    assert [p["barcode"] for p in coordinator.delivered] == [DELIVERED_CODE]


async def test_an_unreadable_inactive_card_is_never_published(hass, entry):
    account = _account(cards(), cards(receiving=[card(token=DELIVERED_CODE)]))
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    await coordinator.async_refresh()
    assert coordinator.data == []
    assert coordinator.delivered == []


async def test_the_card_report_traces_every_step(hass, entry):
    account = _account(cards(), cards(receiving=[card(token=DELIVERED_CODE)]))
    account.async_get_order_meta = AsyncMock(
        side_effect=InstaboxAccountError("x", status_code=403, error_code="forbidden")
    )
    account.async_get_start_page = AsyncMock(
        return_value={
            "meta": {"token": DELIVERED_CODE},
            "sections": [
                {"type": "titleCard", "content": {"text": "Picked up", "eta": None}},
                {
                    "type": "parcelJourney",
                    "content": {
                        "title": "Journey",
                        "checkpoints": [
                            {
                                "timestamp": "2026-11-28T07:24:20Z",
                                "description": "Picked up at Example Street",
                                "city": "Copenhagen",
                                "icon": "CHECKMARK",
                            }
                        ],
                    },
                },
            ],
        }
    )
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    await coordinator.async_refresh()

    [report] = await coordinator.async_card_report()
    assert report["bucket"] == "inactive"
    assert report["card_token"] == "not found"
    assert report["order_router"] == "refused: HTTP 403 forbidden"
    assert report["read_through"] is None
    page = report["start_page"]
    assert [s["type"] for s in page["sections"]] == ["titleCard", "parcelJourney"]
    assert page["journey"] == {
        "checkpoints": 1,
        "checkpoint_keys": ["city", "description", "icon", "timestamp"],
        "icons": ["CHECKMARK"],
        "all_timestamped": True,
    }
    text = str(report)
    for value in (DELIVERED_CODE, "Picked up", "Example Street", "Copenhagen"):
        assert value not in text
    account.async_get_start_page.assert_awaited_once_with("locker", DELIVERED_CODE)


async def test_the_card_report_notes_a_refused_detail_page(hass, entry):
    account = _account(cards(receiving=[card()]))
    account.async_get_start_page = AsyncMock(
        side_effect=InstaboxAccountError("x", status_code=401, error_code=None)
    )
    tracking = _tracking({ACTIVE_CODE: box_sample(status="Collected")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()

    [report] = await coordinator.async_card_report()
    assert report["bucket"] == "active"
    assert report["card_token"] == "found"
    assert report["read_through"] == "the card's own token"
    assert report["start_page"] == "refused: HTTP 401 None"


def test_describe_start_page_without_sections():
    assert describe_start_page({"meta": {}}) == {
        "keys": ["meta"],
        "sections": [],
        "journey": None,
    }


async def test_an_unreadable_inactive_card_is_given_up_after_a_few_polls(hass, entry):
    account = _account(cards(), cards(receiving=[card(token=DELIVERED_CODE)]))
    tracking = _tracking({})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    for _ in range(INACTIVE_UNREAD_POLLS):
        await coordinator.async_refresh()
    calls = tracking.async_get_parcel.call_count

    await coordinator.async_refresh()
    assert tracking.async_get_parcel.call_count == calls
    assert coordinator.delivered == []


async def test_active_transient_failure_keeps_the_last_result(hass, entry):
    account = _account(cards(receiving=[card()]))
    tracking = _tracking({ACTIVE_CODE: box_sample(status="Collected")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()

    tracking.orders[ACTIVE_CODE] = InstaboxTrackingError("HTTP 500")
    await coordinator.async_refresh()
    assert coordinator.data[0]["status"] is ParcelStatus.IN_TRANSIT


async def test_first_transient_failure_shows_the_card(hass, entry):
    account = _account(cards(receiving=[card()]))
    tracking = _tracking({ACTIVE_CODE: aiohttp.ClientError("down")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()
    assert coordinator.data[0]["status"] is ParcelStatus.UNKNOWN


async def test_a_card_that_left_the_inbox_is_forgotten(hass, entry):
    account = _account(cards(receiving=[card()]))
    tracking = _tracking({ACTIVE_CODE: box_sample()})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()

    account.replies["active"] = cards()
    await coordinator.async_refresh()
    assert coordinator.data == []
    assert coordinator._winning == {}


async def test_a_card_moving_to_inactive_fires_delivered(hass, entry):
    delivered: list = []
    hass.bus.async_listen(f"{DOMAIN}_parcel_delivered", delivered.append)
    account = _account(cards(receiving=[card(token=DELIVERED_CODE)]))
    tracking = _tracking({DELIVERED_CODE: box_sample(DELIVERED_CODE, "Delivered")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()
    assert coordinator.data[0]["status"] is ParcelStatus.AT_PICKUP_POINT

    account.replies["active"] = cards()
    account.replies["inactive"] = cards(receiving=[card(token=DELIVERED_CODE)])
    tracking.orders[DELIVERED_CODE] = collected_sample()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [e.data["barcode"] for e in delivered] == [DELIVERED_CODE]


async def test_inbox_auth_failure_starts_reauth(hass, entry):
    account = _account(cards())
    account.async_get_cards = AsyncMock(side_effect=InstaboxAuthError("expired"))
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_order_router_auth_failure_starts_reauth(hass, entry):
    account = _account(cards(receiving=[card()]))
    account.async_get_order_meta = AsyncMock(side_effect=InstaboxAuthError("expired"))
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_inbox_error_fails_the_poll(hass, entry):
    account = _account(cards())
    account.async_get_cards = AsyncMock(side_effect=InstaboxAccountError("HTTP 500"))
    coordinator = InstaboxAccountCoordinator(hass, account, _tracking({}), entry)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success


async def test_an_unreadable_card_warns_once_then_logs_its_recovery(
    hass, entry, caplog
):
    account = _account(cards(receiving=[card()]))
    tracking = _tracking({ACTIVE_CODE: InstaboxTrackingError("HTTP 500")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    caplog.set_level(logging.DEBUG, logger="custom_components.instabox")

    await coordinator.async_refresh()
    await coordinator.async_refresh()
    tracking.orders[ACTIVE_CODE] = box_sample(status="Collected")
    await coordinator.async_refresh()

    levels = [
        r.levelno
        for r in caplog.records
        if "inbox parcel" in r.message and "status" not in r.message
    ]
    assert levels == [logging.WARNING, logging.DEBUG, logging.INFO]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (InstaboxAuthError("expired"), "sign-in rejected"),
        (aiohttp.ClientError("down"), "error: ClientError"),
        (None, "not found, or a type without a detail page"),
    ],
)
async def test_the_card_report_names_what_the_detail_page_did(
    hass, entry, reply, expected
):
    account = _account(cards(receiving=[card()]))
    account.async_get_start_page = AsyncMock(
        side_effect=reply if isinstance(reply, BaseException) else None,
        return_value=reply,
    )
    tracking = _tracking({ACTIVE_CODE: box_sample(status="Collected")})
    coordinator = InstaboxAccountCoordinator(hass, account, tracking, entry)
    await coordinator.async_refresh()

    [report] = await coordinator.async_card_report()
    assert report["start_page"] == expected
