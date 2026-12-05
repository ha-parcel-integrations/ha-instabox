"""Pure helpers for the account source: login input, inbox cards and the fallback parcel.

An inbox card only *discovers* a parcel. Its status comes from the tracking
route; the card's own title, description and badges are localised display
copy, never parsed into a status.
"""

from __future__ import annotations

import re
from typing import Any

from ..const import (
    CARDS_RECEIVING,
    CARDS_SENDING,
    CHANNEL_EMAIL,
    CHANNEL_SMS,
    COUNTRY_DIALLING_CODES,
    ParcelStatus,
)
from ..report import describe_structure, warn_once
from ..tracking.parcels import CARRIER, tracking_url

_PHONE_SEPARATORS = re.compile(r"[\s\-().]")


def channel_for(value: str) -> str:
    """Return the login channel an input implies: e-mail if it has an ``@``."""
    return CHANNEL_EMAIL if "@" in value else CHANNEL_SMS


def normalize_phone(value: str, country: str) -> str | None:
    """Return a phone number in E.164, or ``None`` when it cannot be one.

    A local number (leading ``0``) gets the picked country's dialling code.
    """
    digits = _PHONE_SEPARATORS.sub("", value.strip())
    dialling = COUNTRY_DIALLING_CODES[country]
    if digits.startswith("+"):
        rest = digits[1:]
    elif digits.startswith("00"):
        rest = digits[2:]
    elif digits.startswith("0"):
        rest = dialling + digits[1:]
    elif digits.startswith(dialling) and len(digits) >= 10:
        rest = digits
    else:
        rest = dialling + digits
    if not rest.isdigit() or not 8 <= len(rest) <= 15:
        return None
    return f"+{rest}"


def normalize_input(value: str, country: str) -> tuple[str, str] | None:
    """Return ``(input, channel)`` for the login, or ``None`` when unusable."""
    text = value.strip()
    if channel_for(text) == CHANNEL_EMAIL:
        local, _, domain = text.partition("@")
        if not local or "." not in domain:
            return None
        return text, CHANNEL_EMAIL
    phone = normalize_phone(text, country)
    return (phone, CHANNEL_SMS) if phone else None


def mask_input(value: str, channel: str) -> str:
    """Return an entry-title form of the login: ``j…@example.com`` or ``…1234``."""
    if channel == CHANNEL_EMAIL:
        local, _, domain = value.partition("@")
        return f"{local[:1]}…@{domain}"
    return f"…{value[-4:]}"


def card_meta(card: Any) -> dict[str, Any]:
    """Return a card's ``meta`` block, or an empty dict."""
    meta = card.get("meta") if isinstance(card, dict) else None
    return meta if isinstance(meta, dict) else {}


def card_token(card: Any) -> str | None:
    """Return the card's order token, the value the tracking route takes."""
    token = card_meta(card).get("token")
    return str(token) if token else None


def card_key(card: Any) -> str | None:
    """Return the card's stable identity: ``meta.id``, else its token."""
    meta = card_meta(card)
    key = meta.get("id") or meta.get("token")
    return str(key) if key else None


def _first_badge_type(card: dict) -> str | None:
    badges = card.get("badges")
    if isinstance(badges, list) and badges and isinstance(badges[0], dict):
        badge_type = badges[0].get("type")
        return str(badge_type) if badge_type else None
    return None


def iter_cards(response: dict[str, Any]) -> list[tuple[dict, bool]]:
    """Return ``(card, outgoing)`` for every card: ``sending`` is outgoing."""
    cards: list[tuple[dict, bool]] = []
    for bucket, outgoing in ((CARDS_RECEIVING, False), (CARDS_SENDING, True)):
        items = response.get(bucket)
        if isinstance(items, list):
            cards.extend((card, outgoing) for card in items if isinstance(card, dict))
    return cards


def note_cards(response: dict[str, Any]) -> None:
    """Report, once each, what an inbox response shows that was never seen.

    Key sets and types only, never values.
    """
    unknown = sorted(set(response) - {CARDS_RECEIVING, CARDS_SENDING, "cachedAt"})
    if unknown:
        warn_once(
            "inbox:keys:" + ",".join(unknown),
            "The Instabox inbox sent fields we do not know.\n  fields=%s",
            unknown,
        )
    cards = iter_cards(response)
    if cards:
        warn_once(
            "inbox:first-card",
            "First Instabox account parcel read (field names and types only, no "
            "values — safe to paste). The inbox has never been seen by this "
            "integration, so please send us this listing:\n    %s",
            "\n    ".join(describe_structure(cards[0][0])),
        )
    for card, _ in cards:
        card_type = card_meta(card).get("type")
        warn_once(
            f"card-type:{card_type}",
            "The Instabox inbox sent a parcel type we have not seen yet."
            "\n  meta.type=%s",
            str(card_type),
        )
    if any(outgoing for _, outgoing in cards):
        warn_once(
            "inbox:sending",
            "The Instabox inbox lists a parcel you are sending. Sending has "
            "never been seen by this integration; it is shown under the outgoing "
            "sensors, and we would like to hear whether that is right.",
        )


def normalize_card(card: dict) -> dict:
    """Return the parcel for a card whose status could not be read.

    The status is ``unknown`` and ``raw_status`` the first badge's ``type``;
    ``raw`` is the card alone.
    """
    token = card_token(card)
    return {
        "carrier": CARRIER,
        "barcode": token or card_key(card),
        "sender": None,
        "receiver": None,
        "contents": None,
        "status": ParcelStatus.UNKNOWN,
        "raw_status": _first_badge_type(card),
        "delivered": False,
        "delivered_at": None,
        "planned_from": None,
        "planned_to": None,
        "pickup": False,
        "pickup_point": None,
        "url": tracking_url(token),
        "weight": None,
        "dimensions": None,
        "history": None,
        "raw": card,
    }


def attach_card(parcel: dict, card: dict) -> dict:
    """Add the inbox card to a tracking-route parcel's ``raw``."""
    parcel["raw"] = {**parcel["raw"], "account_card": card}
    return parcel
