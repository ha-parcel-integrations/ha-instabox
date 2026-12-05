"""Status maps, the tracking-code input and ``normalize_parcel`` for the tracking route.

Pure functions, no I/O. The route serves locker orders and door deliveries from
different endpoints with different shapes, and ``Delivered`` means *handed to
you* on a door delivery but *sitting in a locker* on a locker order, so there
are **two** status maps. The order type comes from the keyless ``meta`` call the
client merges into every payload; when it is missing or new, the payload's own
shape decides.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import tzinfo
import re
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from homeassistant.util import dt as dt_util

from ..const import (
    ORDER_TYPE_BOX,
    ORDER_TYPE_DELIVERY,
    OUTGOING_CONSIGNMENT_TYPES,
    OWN_BRAND,
    STATUS_COLLECTED_SHIPPING_LABEL,
    TRACKING_LINK_HOST,
    TRACKING_URL,
    ParcelStatus,
)
from ..parcel_contract import (
    is_pickup,
    planned_for_status,
    planned_window,
    to_iso_timestamp,
)
from ..report import describe_structure, warn_once

CARRIER = "Instabox"

# Door deliveries, 11 values, a closed enum.
_STATUS_MAP_DELIVERY: dict[str, ParcelStatus] = {
    "NotStarted": ParcelStatus.REGISTERED,
    "OnRouteCollection": ParcelStatus.IN_TRANSIT,
    "Collected": ParcelStatus.IN_TRANSIT,
    "CrossDocked": ParcelStatus.IN_TRANSIT,
    "OnRouteDelivery": ParcelStatus.OUT_FOR_DELIVERY,
    "Delivered": ParcelStatus.DELIVERED,
    "Miss": ParcelStatus.PROBLEM,
    "Backordered": ParcelStatus.PROBLEM,
    STATUS_COLLECTED_SHIPPING_LABEL: ParcelStatus.IN_TRANSIT,
    # "Returned" names arrival at a terminal, not a reversal; only
    # ``ReturnedToMerchant`` is the parcel going back to the sender.
    "ReturnedToTerminal": ParcelStatus.IN_TRANSIT,
    "ReturnedToMerchant": ParcelStatus.RETURNING,
}

# Locker orders, 10 values. ``Delivered`` (and only ``Delivered``) means
# *waiting in the locker for you*; reading the door map here would announce a
# delivery while the parcel is still in a hatch. ``DroppedOff`` reads like the
# same event but is the sender's hand-over into a locker, hours before a
# terminal sees it. ``ReturnedToTerminal`` is the same trap as on the door map.
_STATUS_MAP_BOX: dict[str, ParcelStatus] = {
    "NotStarted": ParcelStatus.REGISTERED,
    "Pending": ParcelStatus.REGISTERED,
    "Collected": ParcelStatus.IN_TRANSIT,
    STATUS_COLLECTED_SHIPPING_LABEL: ParcelStatus.IN_TRANSIT,
    "DroppedOff": ParcelStatus.IN_TRANSIT,
    "Delivered": ParcelStatus.AT_PICKUP_POINT,
    "PickedUp": ParcelStatus.DELIVERED,
    "Undelivered": ParcelStatus.PROBLEM,
    "ReturnedToTerminal": ParcelStatus.IN_TRANSIT,
    "ReturnedToMerchant": ParcelStatus.RETURNING,
}

# Top-level keys each payload is known to carry. Anything else is news: no
# Instabox order has been read yet, so a field outside these is exactly what
# this integration is missing.
_KNOWN_BOX_KEYS = frozenset(
    {
        "authorized",
        "token",
        "createdAt",
        "timeZone",
        "status",
        "pickedUpFromMerchant",
        "deliveredAt",
        "latestPickupDate",
        "eta",
        "etaInformation",
        "orderLocation",
        "consignment",
        "recall",
        "returns",
        "merchant",
        "lockerIdentifier",
        "lockerAddress",
        "lockerAttributes",
        "lockerBrands",
        "openHours",
        "demand",
        "consumer",
        "consumerAddress",
        "identificationAtLocker",
        "rating",
        "campaign",
        "nudges",
        "canSwitchDeliveryType",
        "canSwitchLocker",
        "canExtendPickupTime",
        # merged in by the client, not part of the carrier's own body
        "meta",
    }
)
_KNOWN_DELIVERY_KEYS = frozenset(
    {
        "token",
        "createdAt",
        "timeZone",
        "status",
        "consignment",
        "routedEta",
        "eta",
        "merchant",
        "consumer",
        "address",
        "driver",
        "lockerAttributes",
        "orderLocation",
        "identification",
        "deliveryPinCode",
        "settings",
        "deliverySettings",
        "parcelDeliveryOverview",
        "returns",
        "recall",
        "nudges",
        "cancellation",
        "latestPickupDate",
        "deliveryOptions",
        "externalLinks",
        "allowedToBookDelivery",
        "canSwitchDeliveryType",
        "canSwitchLocker",
        "canExtendPickupTime",
        "meta",
    }
)

# Codes that open a door or a locker hatch. They never reach ``raw``, because
# ``raw`` rides along on every bus event and into the recorder.
_ACCESS_CODE_KEYS = frozenset(
    {
        "identification",
        "identificationAtLocker",
        "deliveryPinCode",
        "entryAccessCode",
        "doorCode",
    }
)

# The "Parcel ID" the app shows next to an order: a separate reference that the
# tracking route does not take, so accepting it would track a parcel that can
# never resolve.
_PARCEL_ID = re.compile(r"HS\d{11}")


# --- Tracking-code input -----------------------------------------------------


def normalize_tracking_code(value: str) -> str:
    """Return the tracking code from a tracking link or free text.

    A full ``https://track.instabox.com/<lang>/<TOKEN>[/…]`` link (or the
    ``/<TOKEN>`` link this integration publishes) gives its token; anything else
    is trimmed. Either way the result is upper-cased: the route does not find
    a code typed in lower case.
    """
    text = (value or "").strip()
    candidate = text if "://" in text else f"https://{text}"
    parts = urlsplit(candidate)
    if parts.hostname == TRACKING_LINK_HOST:
        segments = [segment for segment in parts.path.split("/") if segment]
        if len(segments) >= 2 and _is_language(segments[0]):
            return segments[1].upper()
        if segments:
            return segments[0].upper()
        return ""
    return text.upper()


def _is_language(segment: str) -> bool:
    """Whether a path segment is the tracking page's language prefix."""
    return bool(re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", segment, re.IGNORECASE))


def is_parcel_id(code: str) -> bool:
    """Whether ``code`` is the app's "Parcel ID" rather than a tracking code."""
    return bool(_PARCEL_ID.fullmatch(code))


def valid_tracking_code(code: str) -> bool:
    """Accept every non-empty code except the "Parcel ID".

    No format check beyond that: a wrong code simply shows as pending, which
    is cheaper than a too-strict pattern rejecting a real one.
    """
    return bool(code) and not is_parcel_id(code)


# --- One-shot reports --------------------------------------------------------


def _warn_unmapped_status(order: str, code: str) -> None:
    warn_once(
        f"status:{order}:{code}",
        "Unrecognised Instabox status — help us map it."
        "\n  status=%s type=%s → reported as 'unknown'",
        code,
        order,
    )


def _warn_unverified_shapes(order: str, raw: dict) -> None:
    """Report everything about this order that has never been seen live."""
    known = _KNOWN_BOX_KEYS if order == ORDER_TYPE_BOX else _KNOWN_DELIVERY_KEYS
    for key in sorted(set(raw) - known):
        warn_once(
            f"key:{order}:{key}",
            "Instabox sent a payload field we do not know."
            "\n  field=%s type=%s → ignored (it may carry something useful)",
            key,
            order,
        )

    meta = raw.get("meta")
    if not isinstance(meta, dict) or not meta.get("type"):
        warn_once(
            "meta:missing",
            "Instabox did not route this order — the order type was guessed "
            "from the payload's shape."
            "\n  guessed_type=%s → the status vocabulary may be the wrong one",
            order,
        )
    elif meta.get("brand") and meta.get("brand") != OWN_BRAND:
        warn_once(
            "brand:other",
            "This Instabox parcel is reported under another consumer brand of "
            "the same network. It is tracked the same way, but we would like to "
            "know it works; please attach the diagnostics.",
        )

    if order == ORDER_TYPE_DELIVERY:
        _report_structure("structure", order, raw)
        return

    # No Instabox order has been read yet, so the first locker order of a
    # session reports its shape once.
    _report_structure("first-order", order, raw)

    if raw.get("eta") or raw.get("etaInformation"):
        warn_once(
            "shape:box-eta",
            "An Instabox locker parcel carries an ETA, now reported as "
            "`planned_from`. Please tell us whether it matched when your parcel "
            "actually reached the locker."
            "\n  fields=%s",
            sorted(k for k in ("eta", "etaInformation") if raw.get(k)),
        )


def _report_structure(kind: str, order: str, raw: dict) -> None:
    """Log an order's full shape, field names and types only.

    A home delivery reports once per distinct shape, so a delivered one that
    carries fields an in-transit one does not reports as well; a locker order
    reports once per session.
    """
    lines = describe_structure(raw)
    key = f"{kind}:{order}" if kind == "first-order" else f"{kind}:" + "|".join(lines)
    warn_once(
        key,
        "Instabox order read on the tracking route (field names and types "
        "only, no values — safe to paste). No Instabox order of this kind has "
        "been seen by this integration yet, so this listing is the most useful "
        "thing you can send us, together with what Instabox's own page showed:"
        "\n  type=%s\n    %s",
        order,
        "\n    ".join(lines),
    )


# --- Mapping ------------------------------------------------------------------


def order_type(raw: dict) -> str:
    """Return ``BOX`` or ``DELIVERY`` for a raw payload.

    Prefers the ``meta`` call the client merges in. ``consignment.type`` is
    **not** a substitute: it is the direction and reads ``DELIVERY`` on locker
    orders too. Without a usable ``meta`` the payload's shape decides: a locker
    order's ``status`` is a bare string, a door delivery's is ``{state, date}``.
    """
    meta = raw.get("meta")
    if isinstance(meta, dict):
        reported = meta.get("type")
        if reported in (ORDER_TYPE_BOX, ORDER_TYPE_DELIVERY):
            return str(reported)
    return (
        ORDER_TYPE_DELIVERY if isinstance(raw.get("status"), dict) else ORDER_TYPE_BOX
    )


def map_parcel_status(code: str | None, order: str = ORDER_TYPE_BOX) -> ParcelStatus:
    """Map a raw status to a :class:`ParcelStatus`.

    ``None`` (an order not registered yet) is ``unknown`` silently; an
    unrecognised code is ``unknown`` with a one-shot warning. The route keeps no
    event history to fall back on.
    """
    if not code:
        return ParcelStatus.UNKNOWN
    status_map = _STATUS_MAP_BOX if order == ORDER_TYPE_BOX else _STATUS_MAP_DELIVERY
    mapped = status_map.get(code)
    if mapped is not None:
        return mapped
    _warn_unmapped_status(order, code)
    return ParcelStatus.UNKNOWN


def unmasked(value: Any) -> str | None:
    """Return a text field, or ``None`` when it is masked (``*****``) or absent."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or set(stripped) == {"*"}:
        return None
    return stripped


def tracking_url(tracking_code: str | None) -> str | None:
    """Return the consumer tracking link for a code."""
    if not tracking_code:
        return None
    return TRACKING_URL.format(tracking_code=tracking_code)


def is_outgoing(raw: dict) -> bool:
    """Whether this is something the user is *sending*, not receiving.

    ``consignment.type`` names the direction, and ``CollectedShippingLabel`` is a
    return label collected from the user. Neither has been seen on a live
    outgoing order, so the coordinator warns the first time this fires.
    """
    consignment = raw.get("consignment")
    if (
        isinstance(consignment, dict)
        and consignment.get("type") in OUTGOING_CONSIGNMENT_TYPES
    ):
        return True
    return raw_status(raw) == STATUS_COLLECTED_SHIPPING_LABEL


def raw_status(raw: dict) -> str | None:
    """Return the order's own status string, from either payload shape."""
    status = raw.get("status")
    if isinstance(status, dict):
        state = status.get("state")
        return str(state) if state else None
    return str(status) if status else None


def scrub(raw: dict) -> dict:
    """Return ``raw`` without access codes."""
    return _scrub(raw)


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _scrub(item)
            for key, item in value.items()
            if key not in _ACCESS_CODE_KEYS
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _locker_name(raw: dict) -> str | None:
    """Return the name of the locker an order is bound for, never its street."""
    candidates = [raw.get("lockerAddress")]
    attributes = raw.get("lockerAttributes")
    if isinstance(attributes, dict):
        candidates.append(attributes.get("address"))
    for address in candidates:
        if isinstance(address, dict) and (name := unmasked(address.get("name"))):
            return name
    return None


def zone_name(raw: dict) -> str | None:
    """Return the IANA zone the order names, for the coordinator to resolve."""
    name = raw.get("timeZone")
    return name if isinstance(name, str) and name else None


def _zone(raw: dict, zones: Mapping[str, tzinfo | None] | None) -> tzinfo:
    """Return the order's own time zone, else Home Assistant's."""
    name = zone_name(raw)
    if name is not None:
        if zones is not None:
            if (found := zones.get(name)) is not None:
                return found
        else:
            try:
                # suite: allow zoneinfo (only when the caller passes no zones; the coordinators do)
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError):
                pass
    return dt_util.get_default_time_zone()


def _get(raw: dict, block: str, key: str) -> Any:
    value = raw.get(block)
    return value.get(key) if isinstance(value, dict) else None


def normalize_parcel(
    raw: dict, *, zones: Mapping[str, tzinfo | None] | None = None
) -> dict:
    """Return a carrier-agnostic parcel dict with the scrubbed payload under ``raw``.

    * ``history`` is always ``None``: neither route returns an event list for a
      locker order, and a timeline built from polls would differ per install.
    * ``receiver`` is normally ``None``: the keyless read masks it.
    * ``weight`` and ``dimensions`` are never exposed.
    * A locker order's single ``eta`` is the delivery-into-locker time; it
      becomes ``planned_from``, ending at the end of that day, and is emptied
      once the parcel is in the locker. ``latestPickupDate`` is a collection
      deadline, not a delivery window, so it stays under ``raw``.
    """
    order = order_type(raw)
    status_code = raw_status(raw)
    status = map_parcel_status(status_code, order)
    delivered = status is ParcelStatus.DELIVERED
    zone = _zone(raw, zones)

    if status_code is not None:
        # Skipped for the placeholder of a code not registered yet.
        _warn_unverified_shapes(order, raw)

    tracking_code = raw.get("token")
    if order == ORDER_TYPE_BOX:
        # ``deliveredAt`` is the collection, but the moment still follows the
        # status, never the mere presence of the field.
        delivered_at = to_iso_timestamp(raw.get("deliveredAt")) if delivered else None
        eta = raw.get("eta") or _get(raw, "etaInformation", "eta")
        planned_from, planned_to = planned_window(eta, None, zone=zone)
    else:
        status_block = raw.get("status")
        if not isinstance(status_block, dict):
            status_block = {}
        delivered_at = to_iso_timestamp(status_block.get("date")) if delivered else None
        consignment = raw.get("consignment")
        if not isinstance(consignment, dict):
            consignment = {}
        planned_from, planned_to = planned_window(
            consignment.get("start"), consignment.get("stop"), zone=zone
        )

    planned_from, planned_to = planned_for_status(status, planned_from, planned_to)
    # A locker order ends at a locker by route, known from the first poll.
    pickup = is_pickup(order == ORDER_TYPE_BOX, status)

    return {
        "carrier": CARRIER,
        "barcode": tracking_code,
        "sender": unmasked(_get(raw, "merchant", "name")),
        "receiver": unmasked(_get(raw, "consumer", "name")),
        "contents": None,
        "status": status,
        "raw_status": status_code,
        "delivered": delivered,
        "delivered_at": delivered_at,
        "planned_from": planned_from,
        "planned_to": planned_to,
        "pickup": pickup,
        "pickup_point": _locker_name(raw) if pickup else None,
        "url": tracking_url(tracking_code),
        "weight": None,
        "dimensions": None,
        "history": None,
        "raw": scrub(raw),
    }
