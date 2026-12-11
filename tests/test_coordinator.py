"""Tests for the shared coordinator: polling tiers, lists, contents and events."""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_SOURCE,
    DOMAIN,
    HOT_INTERVAL_MINUTES,
    MID_INTERVAL_MINUTES,
    SOURCE_TRACKING,
    STAGGER_MINUTES,
    ParcelStatus,
)
from custom_components.instabox.coordinator import (
    _ANCHOR_SLACK,
    Entry,
    InstaboxCoordinator,
    _hottest_tier_minutes,
    _in_quiet_window,
    _next_anchor,
    _next_update_interval,
    _stagger_minutes,
)

TZ = ZoneInfo("Europe/Stockholm")


def _parcel(barcode: str, status: ParcelStatus, **extra) -> dict:
    return {
        "barcode": barcode,
        "status": status,
        "delivered": status is ParcelStatus.DELIVERED,
        "delivered_at": extra.pop("delivered_at", None),
        "planned_from": extra.pop("planned_from", None),
        "planned_to": extra.pop("planned_to", None),
        "contents": None,
        **extra,
    }


class _Fixed(InstaboxCoordinator):
    """A coordinator that publishes whatever the test hands it."""

    entries: list[Entry]

    async def _async_poll(self) -> list[dict]:
        return self._publish(self.entries, fetched=True)


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SOURCE: SOURCE_TRACKING},
        options={
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 5,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def coordinator(hass: HomeAssistant, entry) -> _Fixed:
    coordinator = _Fixed(hass, entry)
    coordinator.entries = []
    return coordinator


def _events(hass: HomeAssistant, name: str) -> list:
    captured: list = []
    hass.bus.async_listen(f"{DOMAIN}_{name}", captured.append)
    return captured


# --- polling helpers ------------------------------------------------------------


def test_stagger_is_stable_and_bounded():
    assert _stagger_minutes("abc") == _stagger_minutes("abc")
    assert 0 <= _stagger_minutes("abc") < STAGGER_MINUTES


def test_quiet_window_and_anchors():
    assert _in_quiet_window(datetime(2026, 4, 29, 3, tzinfo=TZ))
    assert not _in_quiet_window(datetime(2026, 4, 29, 6, tzinfo=TZ))
    assert _next_anchor(datetime(2026, 4, 29, 3, tzinfo=TZ)).hour == 6
    nxt = _next_anchor(datetime(2026, 4, 29, 20, tzinfo=TZ))
    assert (nxt.day, nxt.hour) == (30, 0)


def test_tiers():
    now = datetime(2026, 4, 29, 12, tzinfo=TZ)
    assert _hottest_tier_minutes([], now, stop_when_idle=True) is None
    assert _hottest_tier_minutes([], now, stop_when_idle=False) == MID_INTERVAL_MINUTES
    in_transit = _parcel("A", ParcelStatus.IN_TRANSIT)
    assert (
        _hottest_tier_minutes([in_transit], now, stop_when_idle=True)
        == MID_INTERVAL_MINUTES
    )
    ofd = _parcel("B", ParcelStatus.OUT_FOR_DELIVERY)
    assert (
        _hottest_tier_minutes([ofd], now, stop_when_idle=True) == HOT_INTERVAL_MINUTES
    )
    later = _parcel(
        "C", ParcelStatus.OUT_FOR_DELIVERY, planned_from="2026-04-29T18:00:00+02:00"
    )
    assert (
        _hottest_tier_minutes([later], now, stop_when_idle=True) == MID_INTERVAL_MINUTES
    )
    soon = _parcel(
        "D", ParcelStatus.OUT_FOR_DELIVERY, planned_from="2026-04-29T12:30:00+02:00"
    )
    assert (
        _hottest_tier_minutes([soon], now, stop_when_idle=True) == HOT_INTERVAL_MINUTES
    )


def test_next_interval():
    noon = datetime(2026, 4, 29, 12, tzinfo=TZ)
    assert _next_update_interval(noon, None, "x") is None
    interval = _next_update_interval(noon, MID_INTERVAL_MINUTES, "x")
    assert timedelta(minutes=45) <= interval < timedelta(minutes=45 + STAGGER_MINUTES)
    night = datetime(2026, 4, 29, 2, tzinfo=TZ)
    assert _next_update_interval(night, 15, "x") == timedelta(hours=4) + _ANCHOR_SLACK
    late = datetime(2026, 4, 29, 23, 50, tzinfo=TZ)
    assert _next_update_interval(late, 45, "x") == timedelta(minutes=10) + _ANCHOR_SLACK


# --- publishing -------------------------------------------------------------------


async def test_publish_splits_by_direction_and_delivery(hass, coordinator, caplog):
    coordinator.entries = [
        Entry("A", _parcel("A", ParcelStatus.IN_TRANSIT)),
        Entry(
            "B",
            _parcel("B", ParcelStatus.DELIVERED, delivered_at="2026-04-29T10:00:00Z"),
        ),
        Entry("C", _parcel("C", ParcelStatus.IN_TRANSIT), outgoing=True),
        Entry(
            "D",
            _parcel("D", ParcelStatus.DELIVERED, delivered_at="2026-04-29T10:00:00Z"),
            outgoing=True,
        ),
    ]
    await coordinator.async_refresh()

    assert [p["barcode"] for p in coordinator.data] == ["A"]
    assert [p["barcode"] for p in coordinator.delivered] == ["B"]
    assert [p["barcode"] for p in coordinator.outgoing] == ["C"]
    assert [p["barcode"] for p in coordinator.delivered_outgoing] == ["D"]
    assert coordinator.known_codes == {"A", "B", "C", "D"}
    assert coordinator.last_success_time is not None
    assert "parcel you are sending for the first time" in caplog.text


async def test_events_are_silent_on_the_first_refresh_then_fire(hass, coordinator):
    registered = _events(hass, "parcel_registered")
    changed = _events(hass, "parcel_status_changed")
    delivered = _events(hass, "parcel_delivered")
    moved = _events(hass, "parcel_delivery_time_changed")
    out_changed = _events(hass, "outgoing_parcel_status_changed")
    out_delivered = _events(hass, "outgoing_parcel_delivered")

    coordinator.entries = [
        Entry("A", _parcel("A", ParcelStatus.REGISTERED)),
        Entry("O", _parcel("O", ParcelStatus.REGISTERED), outgoing=True),
        Entry("P", _parcel("P", ParcelStatus.IN_TRANSIT), outgoing=True),
    ]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert not (registered or changed or delivered or out_changed)

    coordinator.entries = [
        Entry(
            "A",
            _parcel("A", ParcelStatus.IN_TRANSIT, planned_from="2026-04-29T10:00:00Z"),
        ),
        Entry("N", _parcel("N", ParcelStatus.REGISTERED)),
        Entry("X", _parcel("X", ParcelStatus.DELIVERED)),
        Entry("O", _parcel("O", ParcelStatus.IN_TRANSIT), outgoing=True),
        Entry("P", _parcel("P", ParcelStatus.DELIVERED), outgoing=True),
        Entry("Q", _parcel("Q", ParcelStatus.IN_TRANSIT), outgoing=True),
        Entry("", _parcel("", ParcelStatus.IN_TRANSIT)),
    ]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [e.data["barcode"] for e in registered] == ["N"]
    assert changed[0].data["old_status"] == ParcelStatus.REGISTERED
    assert moved[0].data["new_planned_from"] == "2026-04-29T10:00:00Z"
    assert [e.data["barcode"] for e in out_changed] == ["O"]
    assert [e.data["barcode"] for e in out_delivered] == ["P"]

    coordinator.entries = [Entry("A", _parcel("A", ParcelStatus.DELIVERED))]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert [e.data["barcode"] for e in delivered] == ["A"]
    # The hop to delivered fires only the delivered event.
    assert len(changed) == 1


async def test_contents_overlay_and_reapply(hass, coordinator):
    await coordinator.contents_store.async_load()
    coordinator.contents_store.async_set("A", "Shoes")
    coordinator.entries = [Entry("A", _parcel("A", ParcelStatus.IN_TRANSIT))]
    await coordinator.async_refresh()
    assert coordinator.data[0]["contents"] == "Shoes"

    coordinator.contents_store.async_set("A", None)
    coordinator.async_reapply_contents()
    assert coordinator.data[0]["contents"] is None


async def test_device_id_is_cached(hass, coordinator, entry):
    assert coordinator._device_id() is None
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, entry.entry_id)}
    )
    assert coordinator._device_id() == device.id
    assert coordinator._device_id() == device.id


async def test_failed_poll_reschedules_at_daytime_cadence(hass, coordinator):
    async def _boom() -> list[dict]:
        raise UpdateFailed("down")

    coordinator._async_poll = _boom
    noon = datetime(2026, 4, 29, 12, tzinfo=TZ)
    with patch("custom_components.instabox.coordinator.dt_util.now", return_value=noon):
        await coordinator.async_refresh()
    assert coordinator.update_interval >= timedelta(minutes=MID_INTERVAL_MINUTES)


async def test_base_poll_is_abstract(hass, entry):
    with pytest.raises(NotImplementedError):
        await InstaboxCoordinator(hass, entry)._async_poll()


def test_a_poll_just_before_an_anchor_does_not_loop():
    # Home Assistant can fire the anchor poll up to a second early; its
    # follow-up must still land past the anchor, not a moment later.
    for anchor in (
        datetime(2026, 1, 2, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 2, 6, 0, tzinfo=UTC),
    ):
        early = anchor - timedelta(milliseconds=500)
        interval = _next_update_interval(early, HOT_INTERVAL_MINUTES, "entry-1")
        assert interval is not None
        assert early + interval - timedelta(seconds=1) > anchor
