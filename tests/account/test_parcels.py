"""Tests for the account source's pure helpers."""

import logging

import pytest

from custom_components.instabox.account.parcels import (
    attach_card,
    card_key,
    card_token,
    channel_for,
    iter_cards,
    mask_input,
    normalize_card,
    normalize_input,
    normalize_phone,
    note_cards,
)
from custom_components.instabox.const import ParcelStatus
from tests.payloads import ACTIVE_CODE, card, cards


def test_channel_follows_the_at_sign():
    assert channel_for("a@b.se") == "email"
    assert channel_for("0701234567") == "sms"


@pytest.mark.parametrize(
    ("value", "country", "expected"),
    [
        ("070-123 45 67", "SE", "+46701234567"),
        ("+46 70 123 45 67", "SE", "+46701234567"),
        ("0046701234567", "SE", "+46701234567"),
        ("46701234567", "SE", "+46701234567"),
        ("12345678", "DK", "+4512345678"),
        ("(45) 12 34 56 78", "DK", "+4512345678"),
        ("12", "SE", None),
        ("phone", "SE", None),
    ],
)
def test_normalize_phone(value, country, expected):
    assert normalize_phone(value, country) == expected


def test_normalize_input():
    assert normalize_input(" a@b.se ", "SE") == ("a@b.se", "email")
    assert normalize_input("@b.se", "SE") is None
    assert normalize_input("a@b", "SE") is None
    assert normalize_input("0701234567", "SE") == ("+46701234567", "sms")
    assert normalize_input("abc", "SE") is None


def test_mask_input():
    assert mask_input("tester@example.com", "email") == "t…@example.com"
    assert mask_input("+46701234567", "sms") == "…4567"


def test_card_identity():
    assert card_token(card()) == ACTIVE_CODE
    assert card_key(card()) == "card-0001"
    assert card_key(card(card_id=None)) == ACTIVE_CODE
    assert card_key(card(token=None, card_id=None)) is None
    assert card_token({"meta": "odd"}) is None
    assert card_key("odd") is None


def test_iter_cards_splits_on_the_bucket():
    response = cards(receiving=[card(), "junk"], sending=[card(card_id="2")])
    response["receiving"].append(None)
    assert [(c["meta"]["id"], out) for c, out in iter_cards(response)] == [
        ("card-0001", False),
        ("2", True),
    ]
    assert iter_cards({"receiving": None}) == []


def test_fallback_parcel_takes_no_status_from_display_copy():
    parcel = normalize_card(card(badge="READY_FOR_PICKUP"))
    assert parcel["status"] is ParcelStatus.UNKNOWN
    assert parcel["raw_status"] == "READY_FOR_PICKUP"
    assert parcel["barcode"] == ACTIVE_CODE
    assert parcel["url"] == f"https://track.instabox.com/{ACTIVE_CODE}"
    assert parcel["raw"] == card(badge="READY_FOR_PICKUP")
    assert parcel["delivered"] is False

    bare = normalize_card(card(token=None, badge=None))
    assert bare["barcode"] == "card-0001"
    assert bare["raw_status"] is None
    assert bare["url"] is None


def test_attach_card():
    parcel = attach_card({"raw": {"token": "A"}}, card())
    assert parcel["raw"]["token"] == "A"
    assert parcel["raw"]["account_card"] == card()


def test_first_sightings_warn_once_each(caplog):
    response = cards(
        receiving=[card(), card(card_id="2", card_type="home")],
        sending=[card(card_id="3")],
    )
    response["surprise"] = []
    with caplog.at_level(logging.WARNING):
        note_cards(response)
        note_cards(response)
    text = caplog.text
    assert text.count("First Instabox account parcel read") == 1
    assert "meta.token: str" in text
    assert ACTIVE_CODE not in text
    assert text.count("meta.type=locker") == 1
    assert text.count("meta.type=home") == 1
    assert text.count("lists a parcel you are sending") == 1
    assert "fields=['surprise']" in text


def test_an_empty_inbox_warns_nothing(caplog):
    with caplog.at_level(logging.WARNING):
        note_cards(cards())
    assert caplog.text == ""
