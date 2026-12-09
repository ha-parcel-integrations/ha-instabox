"""Synthetic Instabox payloads shared by the test modules.

Every value here is made up. No Instabox order or inbox has been read yet: the
locker order follows the shape the shared tracking backend serves, and the
login and inbox responses follow the field names the app sends and reads.
Treat a test built on them as a guard on our own mapping, not as proof of the
carrier's shape. One module, so a correction lands in one place.
"""

from __future__ import annotations

from typing import Any

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.instabox.const import (
    ACCOUNT_META_URL,
    AUTH_CONFIRM_URL,
    AUTH_INIT_URL,
    AUTH_LOGIN_URL,
    BOX_URL,
    CARDS_ACTIVE_URL,
    CARDS_INACTIVE_URL,
    DOMAIN,
    META_URL,
    ORDER_URL,
    PUBLIC_LOGIN_URL,
    START_PAGE_URL,
)

ACTIVE_CODE = "IBXTEST0001"
DELIVERED_CODE = "IBXTEST0002"
DELIVERY_CODE = "IBXTEST0003"
ORDER_TOKEN = "IBXORDER0004"

MASK = "*****"

EMAIL = "tester@example.com"
PHONE = "+46700000000"
USER_ID = "user-0001"
DEVICE_ID = "00000000-0000-4000-8000-000000000000"
VERIFICATION_ID = "verification-0001"
CONFIRMED_ID = "verification-0002"
ACCESS_TOKEN = "access-0001"
REFRESH_TOKEN = "refresh-0001"
NEW_ACCESS_TOKEN = "access-0002"
NEW_REFRESH_TOKEN = "refresh-0002"
FAR_EXPIRY = "2099-01-01T00:00:00Z"

META_BOX = {
    "type": "BOX",
    "country": "SE",
    "brand": "INSTABOX",
    "defaultLocale": "sv_SE",
    "system": "INSTABOX",
}
META_DELIVERY = {**META_BOX, "type": "DELIVERY"}


def meta_url(code: str) -> str:
    return META_URL.format(tracking_code=code)


def box_url(code: str) -> str:
    return BOX_URL.format(tracking_code=code)


def order_url(code: str) -> str:
    return ORDER_URL.format(tracking_code=code)


def envelope(payload: object) -> dict:
    """Wrap a payload the way every ``/v3/*`` route does."""
    return {
        "status": "COMPLETED",
        "payload": payload,
        "errorCode": None,
        "errorMsg": None,
    }


def not_found() -> dict:
    """The failure envelope an unknown code gets, inside an HTTP 200."""
    return {
        "status": "FAILED",
        "payload": None,
        "errorCode": "ORDER_NOT_FOUND",
        "errorMsg": "Order not found",
    }


def box_sample(code: str = ACTIVE_CODE, status: str = "NotStarted") -> dict:
    """A locker order, as the box route returns it: flat, no envelope."""
    locker_address = {
        "name": "Instabox Example Store",
        "street": "Exempelgatan 1",
        "city": "Exempelstad",
        "postalCode": "000 00",
        "countryCode": "SE",
        "coordinate": {"latitude": 59.0, "longitude": 18.0},
        "directions": "Inside, next to the entrance",
    }
    return {
        "authorized": False,
        "token": code,
        "createdAt": "2026-04-27T09:14:02Z",
        "timeZone": "Europe/Stockholm",
        "status": status,
        "pickedUpFromMerchant": False,
        "deliveredAt": None,
        "latestPickupDate": None,
        "eta": None,
        "etaInformation": None,
        "orderLocation": {
            "parcelsPickedUpFromMerchant": False,
            "distributionCity": "Example Terminal",
        },
        # DELIVERY is the direction here, not the destination: still a locker order.
        "consignment": {"type": "DELIVERY", "cancellation": None, "stop": None},
        "recall": {"recalled": False, "reason": None},
        "returns": {"enabled": False, "returnableParcelCount": 0},
        "merchant": {
            "name": "Example Shop",
            "logo": None,
            "supportEmail": None,
            "supportPhone": None,
            "supportLink": None,
        },
        "lockerIdentifier": "SE-LOCKER-001",
        "lockerBrands": ["Instabox"],
        "lockerAddress": dict(locker_address),
        "lockerAttributes": {
            "identifier": "SE-LOCKER-001",
            "address": dict(locker_address),
            "acceptedBrands": [],
            "color": "GREEN",
            "visualBranding": "Instabox",
            "demand": {"level": "NORMAL", "title": None, "text": None},
            "openHours": {"monday": {"open": "08:00", "close": "22:00"}},
            "entryAccessCode": "0000",
        },
        "openHours": {"monday": {"open": "08:00", "close": "22:00"}},
        "demand": {"level": "NORMAL", "title": None, "text": None},
        "consumer": {"name": MASK, "email": MASK, "phoneNumber": MASK},
        "consumerAddress": {
            "street": MASK,
            "street2": MASK,
            "postalCode": MASK,
            "city": MASK,
            "countryCode": "SE",
            "coordinate": {"latitude": 59.1, "longitude": 18.1},
            "settings": None,
        },
        "identificationAtLocker": {"code": "1234"},
        "rating": None,
        "campaign": None,
        "nudges": [],
        "canSwitchDeliveryType": False,
        "canSwitchLocker": False,
        "canExtendPickupTime": False,
        "meta": dict(META_BOX),
    }


def waiting_sample(code: str = ACTIVE_CODE) -> dict:
    """A locker order sitting in the box: the route's ``Delivered``."""
    sample = box_sample(code, status="Delivered")
    sample["deliveredAt"] = "2026-04-29T13:12:42Z"
    sample["latestPickupDate"] = "2026-05-02T13:12:42Z"
    return sample


def collected_sample(code: str = DELIVERED_CODE) -> dict:
    """A locker order the user has collected: ``PickedUp``."""
    sample = waiting_sample(code)
    sample["status"] = "PickedUp"
    return sample


def outgoing_sample(code: str = ACTIVE_CODE) -> dict:
    """A locker-to-locker return the user is sending."""
    sample = box_sample(code, status="Collected")
    sample["consignment"] = {"type": "RETURN", "cancellation": None, "stop": None}
    return sample


def delivery_sample(code: str = DELIVERY_CODE, state: str = "OnRouteDelivery") -> dict:
    """A door delivery's conspectus."""
    return {
        "token": code,
        "createdAt": "2026-04-27T09:14:02Z",
        "timeZone": "Europe/Stockholm",
        "status": {"state": state, "date": "2026-04-29T13:12:42Z"},
        "consignment": {
            "type": "DELIVERY",
            "start": "2026-04-29T13:00:00Z",
            "stop": "2026-04-29T15:00:00Z",
            "cancellation": None,
        },
        "routedEta": None,
        "eta": {"date": "2026-04-29T13:40:00Z", "remainingStopCount": 4},
        "merchant": {"name": "Example Shop", "logo": None},
        "consumer": {"name": MASK, "phoneNumber": MASK},
        "address": {
            "street": MASK,
            "postalCode": MASK,
            "city": MASK,
            "countryCode": "SE",
            "coordinate": {"latitude": 59.1, "longitude": 18.1},
            "settings": {"doorCode": "4321"},
        },
        "driver": {"id": 1234, "name": MASK, "icon": None},
        "orderLocation": {"parcelsPickedUpFromMerchant": True},
        "identification": {"code": "9876", "needsVerification": False},
        "deliveryPinCode": "5555",
        "settings": {"outsideDoorOk": False, "knockOnDoor": True},
        "deliverySettings": {"accessMode": None, "estateType": "HOUSE"},
        "returns": None,
        "recall": None,
        "nudges": [],
        "cancellation": None,
        "latestPickupDate": None,
        "canSwitchDeliveryType": False,
        "canSwitchLocker": False,
        "canExtendPickupTime": False,
        "meta": dict(META_DELIVERY),
    }


# --- account ------------------------------------------------------------------


def card(
    token: str | None = ACTIVE_CODE,
    card_id: str | None = "card-0001",
    card_type: str = "locker",
    badge: str | None = "IN_TRANSIT",
) -> dict:
    """An inbox card."""
    return {
        "title": "Example Shop",
        "logoUrl": "https://example.com/logo.png",
        "description": "On its way",
        "destination": "Instabox Example Store",
        "badges": [{"type": badge, "text": "On its way"}] if badge else [],
        "color": "GREEN",
        "meta": {
            "type": card_type,
            "id": card_id,
            "token": token,
            "createdAt": "2026-04-27T09:14:02Z",
            "supported": True,
            "forceWeb": False,
            "canonicalUrl": "https://track.instabox.com/sv/example",
        },
    }


def cards(
    receiving: list[dict] | None = None, sending: list[dict] | None = None
) -> dict:
    """An inbox response."""
    return {
        "receiving": receiving or [],
        "sending": sending or [],
        "cachedAt": "2026-04-29T12:00:00Z",
    }


def login_response(user_id: str | None = USER_ID, expiry: Any = FAR_EXPIRY) -> dict:
    return {
        "userId": user_id,
        "accessToken": ACCESS_TOKEN,
        "accessTokenExpiresAt": expiry,
        "refreshToken": REFRESH_TOKEN,
    }


def refresh_response(expiry: Any = FAR_EXPIRY) -> dict:
    return {
        "accessToken": NEW_ACCESS_TOKEN,
        "accessTokenExpiresAt": expiry,
        "refreshToken": NEW_REFRESH_TOKEN,
    }


def error_body(code: str = "validation_failed") -> dict:
    return {
        "status": 400,
        "correlationId": "corr-0001",
        "error": {"code": code, "message": "Something went wrong"},
    }


def mock_login(aioclient_mock, *, user_id: str | None = USER_ID) -> None:
    """Register a working init → confirm → login → post-login sequence."""
    aioclient_mock.post(AUTH_INIT_URL, json={"verificationId": VERIFICATION_ID})
    aioclient_mock.post(AUTH_CONFIRM_URL, json={"verificationId": CONFIRMED_ID})
    aioclient_mock.post(AUTH_LOGIN_URL, json=login_response(user_id))
    aioclient_mock.get(PUBLIC_LOGIN_URL, json={})


def mock_inbox(
    aioclient_mock, active: dict | None = None, inactive: dict | None = None
) -> None:
    aioclient_mock.get(CARDS_ACTIVE_URL, json=active or cards())
    aioclient_mock.get(CARDS_INACTIVE_URL, json=inactive or cards())


def mock_box(aioclient_mock, sample: dict) -> None:
    """Register the keyless route for one locker order."""
    code = sample["token"]
    aioclient_mock.get(meta_url(code), json=envelope(sample["meta"]))
    aioclient_mock.get(box_url(code), json=sample)


def mock_unknown(aioclient_mock, code: str) -> None:
    aioclient_mock.get(meta_url(code), json=not_found())
    aioclient_mock.get(box_url(code), status=404)


def start_page_url(path: str, token: str) -> str:
    return START_PAGE_URL.format(path=path, token=token)


def account_meta_url(token: str) -> str:
    return ACCOUNT_META_URL.format(token=token)


def account_entry(hass, *, expiry: Any = FAR_EXPIRY, **data: Any) -> MockConfigEntry:
    """An account entry as the config flow stores it, added to ``hass``."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=USER_ID,
        title="Instabox (t…@example.com)",
        data={
            "source": "account",
            "input": EMAIL,
            "channel": "email",
            "country": "SE",
            "deviceId": DEVICE_ID,
            "accessToken": ACCESS_TOKEN,
            "accessTokenExpiresAt": expiry,
            "refreshToken": REFRESH_TOKEN,
            **data,
        },
        options={"delivered_filter_type": "parcels", "delivered_filter_amount": 7},
    )
    entry.add_to_hass(hass)
    return entry


def tracking_entry(hass, *codes: str) -> MockConfigEntry:
    """The tracking hub, added to ``hass``."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_tracking",
        title="Instabox (tracking codes)",
        data={"source": "tracking"},
        options={
            "parcels": [{"tracking_code": code} for code in codes],
            "delivered_filter_type": "parcels",
            "delivered_filter_amount": 7,
        },
    )
    entry.add_to_hass(hass)
    return entry
