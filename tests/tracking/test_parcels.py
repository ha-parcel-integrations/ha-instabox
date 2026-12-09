"""Tests for the tracking route's status maps, code input and normaliser."""

import logging
from zoneinfo import ZoneInfo

import pytest

from custom_components.instabox.const import ParcelStatus
from custom_components.instabox.tracking.parcels import (
    is_outgoing,
    map_parcel_status,
    normalize_parcel,
    normalize_tracking_code,
    order_type,
    raw_status,
    scrub,
    tracking_url,
    unmasked,
    valid_tracking_code,
)
from tests.payloads import (
    ACTIVE_CODE,
    MASK,
    box_sample,
    collected_sample,
    delivery_sample,
    outgoing_sample,
    waiting_sample,
)

CANONICAL_KEYS = [
    "carrier",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "status",
    "raw_status",
    "delivered",
    "delivered_at",
    "planned_from",
    "planned_to",
    "pickup",
    "pickup_point",
    "url",
    "weight",
    "dimensions",
    "history",
    "raw",
]


def test_normalize_publishes_exactly_the_canonical_keys():
    assert list(normalize_parcel(box_sample())) == CANONICAL_KEYS
    assert list(normalize_parcel(delivery_sample())) == CANONICAL_KEYS
    assert list(normalize_parcel({"token": ACTIVE_CODE})) == CANONICAL_KEYS


# --- the band-ordering traps --------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("NotStarted", ParcelStatus.REGISTERED),
        ("Pending", ParcelStatus.REGISTERED),
        ("Collected", ParcelStatus.IN_TRANSIT),
        ("CollectedShippingLabel", ParcelStatus.IN_TRANSIT),
        # The sender's hand-over into a locker, not the parcel waiting for you.
        ("DroppedOff", ParcelStatus.IN_TRANSIT),
        # In the box, waiting: never "delivered" on a locker order.
        ("Delivered", ParcelStatus.AT_PICKUP_POINT),
        ("PickedUp", ParcelStatus.DELIVERED),
        ("Undelivered", ParcelStatus.PROBLEM),
        # Arrival at a terminal, not a return to the sender.
        ("ReturnedToTerminal", ParcelStatus.IN_TRANSIT),
        ("ReturnedToMerchant", ParcelStatus.RETURNING),
    ],
)
def test_locker_map(code, expected):
    assert map_parcel_status(code, "BOX") is expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("NotStarted", ParcelStatus.REGISTERED),
        ("OnRouteCollection", ParcelStatus.IN_TRANSIT),
        ("Collected", ParcelStatus.IN_TRANSIT),
        ("CrossDocked", ParcelStatus.IN_TRANSIT),
        ("OnRouteDelivery", ParcelStatus.OUT_FOR_DELIVERY),
        ("Delivered", ParcelStatus.DELIVERED),
        ("Miss", ParcelStatus.PROBLEM),
        ("Backordered", ParcelStatus.PROBLEM),
        ("CollectedShippingLabel", ParcelStatus.IN_TRANSIT),
        ("ReturnedToTerminal", ParcelStatus.IN_TRANSIT),
        ("ReturnedToMerchant", ParcelStatus.RETURNING),
    ],
)
def test_door_map(code, expected):
    assert map_parcel_status(code, "DELIVERY") is expected


def test_delivered_on_a_locker_order_is_not_a_delivery():
    parcel = normalize_parcel(waiting_sample())
    assert parcel["status"] is ParcelStatus.AT_PICKUP_POINT
    assert parcel["delivered"] is False
    assert parcel["delivered_at"] is None
    assert parcel["pickup_point"] == "Instabox Example Store"


def test_route_type_wins_over_consignment_type():
    sample = waiting_sample()
    # consignment.type reads DELIVERY on a locker order too.
    assert sample["consignment"]["type"] == "DELIVERY"
    assert order_type(sample) == "BOX"


def test_unmapped_status_is_unknown_and_warns_once(caplog):
    with caplog.at_level(logging.WARNING):
        assert map_parcel_status("Teleported", "BOX") is ParcelStatus.UNKNOWN
        assert map_parcel_status("Teleported", "BOX") is ParcelStatus.UNKNOWN
    assert caplog.text.count("status=Teleported") == 1
    assert "issues/new?template=unrecognised_status.yml" in caplog.text


def test_missing_status_is_unknown_silently(caplog):
    with caplog.at_level(logging.WARNING):
        assert map_parcel_status(None) is ParcelStatus.UNKNOWN
    assert caplog.text == ""


# --- normalisation ------------------------------------------------------------


def test_locker_order_in_transit():
    parcel = normalize_parcel(box_sample(status="ReturnedToTerminal"))
    assert parcel["carrier"] == "Instabox"
    assert parcel["barcode"] == ACTIVE_CODE
    assert parcel["sender"] == "Example Shop"
    assert parcel["receiver"] is None
    assert parcel["contents"] is None
    assert parcel["status"] is ParcelStatus.IN_TRANSIT
    assert parcel["raw_status"] == "ReturnedToTerminal"
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] == "Instabox Example Store"
    assert parcel["url"] == f"https://track.instabox.com/{ACTIVE_CODE}"
    assert parcel["weight"] is None
    assert parcel["dimensions"] is None
    assert parcel["history"] is None


def test_collected_locker_order():
    parcel = normalize_parcel(collected_sample())
    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-04-29T13:12:42Z"
    assert parcel["pickup"] is True
    assert parcel["planned_from"] is None


def test_locker_eta_is_planned_from_until_the_end_of_that_day(caplog):
    sample = box_sample(status="ReturnedToTerminal")
    sample["eta"] = "2026-04-29T10:00:00Z"
    with caplog.at_level(logging.WARNING):
        parcel = normalize_parcel(
            sample, zones={"Europe/Stockholm": ZoneInfo("Europe/Stockholm")}
        )
    assert parcel["planned_from"] == "2026-04-29T10:00:00Z"
    assert parcel["planned_to"] == "2026-04-29T23:59:59+02:00"
    assert "carries an ETA" in caplog.text


def test_locker_eta_falls_back_to_eta_information():
    sample = box_sample(status="Collected")
    sample["etaInformation"] = {"eta": "2026-04-29T10:00:00Z"}
    assert normalize_parcel(sample)["planned_from"] == "2026-04-29T10:00:00Z"


def test_window_is_emptied_in_the_locker():
    sample = waiting_sample()
    sample["eta"] = "2026-04-29T10:00:00Z"
    parcel = normalize_parcel(sample)
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None


def test_latest_pickup_date_is_never_a_window():
    parcel = normalize_parcel(waiting_sample())
    assert parcel["planned_to"] is None
    assert parcel["raw"]["latestPickupDate"] == "2026-05-02T13:12:42Z"


def test_door_delivery(caplog):
    with caplog.at_level(logging.WARNING):
        parcel = normalize_parcel(delivery_sample())
    assert parcel["status"] is ParcelStatus.OUT_FOR_DELIVERY
    assert parcel["planned_from"] == "2026-04-29T13:00:00Z"
    assert parcel["planned_to"] == "2026-04-29T15:00:00Z"
    assert parcel["pickup"] is False
    assert parcel["pickup_point"] is None
    # The full structure is reported, types only.
    assert "status.state: str" in caplog.text
    assert "Example Shop" not in caplog.text


def test_delivered_door_delivery_uses_the_status_date():
    parcel = normalize_parcel(delivery_sample(state="Delivered"))
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-04-29T13:12:42Z"


def test_door_delivery_with_odd_blocks():
    sample = delivery_sample()
    sample["consignment"] = None
    sample["meta"] = None
    parcel = normalize_parcel(sample)
    assert parcel["planned_from"] is None
    assert parcel["status"] is ParcelStatus.OUT_FOR_DELIVERY


def test_placeholder_is_unknown_without_warnings(caplog):
    with caplog.at_level(logging.WARNING):
        parcel = normalize_parcel({"token": ACTIVE_CODE})
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["barcode"] == ACTIVE_CODE
    assert caplog.text == ""


def test_access_codes_never_reach_raw_but_addresses_stay():
    raw = normalize_parcel(box_sample())["raw"]
    assert "identificationAtLocker" not in raw
    assert "entryAccessCode" not in raw["lockerAttributes"]
    assert "coordinate" in raw["consumerAddress"]
    assert raw["lockerAddress"]["coordinate"] == {"latitude": 59.0, "longitude": 18.0}

    door = normalize_parcel(delivery_sample())["raw"]
    assert "identification" not in door
    assert "deliveryPinCode" not in door
    assert "doorCode" not in door["address"]["settings"]
    assert "coordinate" in door["address"]


def test_scrub_walks_lists():
    assert scrub({"items": [{"doorCode": "1", "keep": 2}]}) == {"items": [{"keep": 2}]}


def test_masked_locker_name_is_none():
    sample = waiting_sample()
    sample["lockerAddress"]["name"] = MASK
    sample["lockerAttributes"]["address"]["name"] = MASK
    assert normalize_parcel(sample)["pickup_point"] is None


def test_locker_name_falls_back_to_the_attributes():
    sample = waiting_sample()
    sample["lockerAddress"] = None
    assert normalize_parcel(sample)["pickup_point"] == "Instabox Example Store"


def test_zone_fallbacks():
    sample = box_sample(status="Collected")
    sample["eta"] = "2026-04-29T10:00:00"
    sample["timeZone"] = "Not/AZone"
    assert normalize_parcel(sample)["planned_from"] is not None
    sample["timeZone"] = "Europe/Stockholm"
    assert normalize_parcel(sample, zones={})["planned_from"] is not None
    assert normalize_parcel(sample)["planned_from"] == "2026-04-29T10:00:00+02:00"


# --- warnings -----------------------------------------------------------------


def test_first_locker_order_reports_its_shape_once(caplog):
    with caplog.at_level(logging.WARNING):
        normalize_parcel(box_sample())
        normalize_parcel(box_sample())
    assert caplog.text.count("Instabox order read on the tracking route") == 1
    assert "lockerAddress.name: str" in caplog.text
    assert "Instabox Example Store" not in caplog.text


def test_unknown_field_warns(caplog):
    sample = box_sample()
    sample["surprise"] = 1
    with caplog.at_level(logging.WARNING):
        normalize_parcel(sample)
    assert "field=surprise" in caplog.text


def test_other_brand_warns_without_naming_it(caplog):
    sample = box_sample()
    sample["meta"]["brand"] = "OTHERBRAND"
    with caplog.at_level(logging.WARNING):
        normalize_parcel(sample)
    assert "another consumer brand" in caplog.text
    assert "OTHERBRAND" not in caplog.text


def test_missing_meta_guesses_from_the_shape(caplog):
    sample = box_sample()
    del sample["meta"]
    with caplog.at_level(logging.WARNING):
        assert normalize_parcel(sample)["status"] is ParcelStatus.REGISTERED
    # A locker order without the router is normal for Instabox: no warning.
    assert "guessed_type" not in caplog.text
    delivery = delivery_sample() | {"meta": None}
    assert order_type(delivery) == "DELIVERY"
    with caplog.at_level(logging.WARNING):
        normalize_parcel(delivery)
    assert "guessed_type=DELIVERY" in caplog.text


# --- helpers ------------------------------------------------------------------


def test_outgoing_signals():
    assert is_outgoing(outgoing_sample()) is True
    assert is_outgoing(box_sample(status="CollectedShippingLabel")) is True
    assert is_outgoing(box_sample()) is False
    assert is_outgoing({"consignment": None}) is False


def test_raw_status_from_either_shape():
    assert raw_status(box_sample()) == "NotStarted"
    assert raw_status(delivery_sample()) == "OnRouteDelivery"
    assert raw_status({"status": {}}) is None
    assert raw_status({}) is None


def test_unmasked():
    assert unmasked(" Shop ") == "Shop"
    assert unmasked(MASK) is None
    assert unmasked("") is None
    assert unmasked(3) is None


def test_tracking_url():
    assert tracking_url(None) is None
    assert tracking_url("ABC") == "https://track.instabox.com/ABC"


# --- tracking-code input --------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("  abc123xyz ", "ABC123XYZ"),
        ("https://track.instabox.com/sv/abc123xyz", "ABC123XYZ"),
        ("https://track.instabox.com/da/ABC123XYZ/details?x=1", "ABC123XYZ"),
        ("https://track.instabox.com/sv-se/ABC123XYZ", "ABC123XYZ"),
        ("track.instabox.com/sv/ABC123XYZ", "ABC123XYZ"),
        ("https://track.instabox.com/ABC123XYZ", "ABC123XYZ"),
        ("https://track.instabox.com/", ""),
        ("https://example.com/sv/ABC", "HTTPS://EXAMPLE.COM/SV/ABC"),
        ("", ""),
    ],
)
def test_normalize_tracking_code(value, expected):
    assert normalize_tracking_code(value) == expected


def test_every_non_empty_code_is_valid():
    assert valid_tracking_code("HS123456789012") is True
    assert valid_tracking_code("ABC123XYZ") is True
    assert valid_tracking_code("") is False
