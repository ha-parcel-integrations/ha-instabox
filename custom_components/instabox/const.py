"""Constants for the Instabox parcel tracker integration."""

from enum import StrEnum

from homeassistant.const import Platform

DOMAIN = "instabox"


class ParcelStatus(StrEnum):
    """Carrier-agnostic parcel status.

    **Do not extend or rename these members.** Every integration in the parcel
    suite publishes exactly this vocabulary on the ``status`` field of each
    normalised parcel, so cross-carrier automations and the aggregator can
    target ``status: out_for_delivery`` regardless of carrier. Listed in
    roughly the order a parcel moves through.
    """

    REGISTERED = "registered"  # Sender announced the parcel; not handed over yet
    IN_TRANSIT = "in_transit"  # In the carrier's network
    OUT_FOR_DELIVERY = "out_for_delivery"  # On a delivery vehicle today
    AT_PICKUP_POINT = "at_pickup_point"  # Ready to collect at a pickup location
    DELIVERED = "delivered"  # Handed over
    RETURNING = "returning"  # Failed delivery, going back to sender
    PROBLEM = "problem"  # Carrier reports an exception/issue
    UNKNOWN = "unknown"  # Raw status we have not mapped yet


# Two independently configured sources, picked from the config flow's menu.
CONF_SOURCE = "source"
SOURCE_ACCOUNT = "account"
SOURCE_TRACKING = "tracking"

# Both sources read their status from the same tracking route, so both get the
# same platforms.
PLATFORMS = [Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]

# Every optional key the parcel contract defines. Every capability set below
# must be a subset of this, so a typo fails a test instead of silently dropping
# this carrier off a table on the docs site.
KNOWN_CAPABILITIES = frozenset(
    {
        "weight",
        "dimensions",
        "delivery_window",
        "pickup_point",
        "url",
        "history",
        "contents",
    }
)

# The account source reads every parcel's status through the tracking route, so
# both variants are identical while that bridge holds. ``url`` is built from the
# tracking code and always filled. The locker name and the locker ETA are what
# the shared tracking backend reports, but no Instabox parcel has shown them
# yet, so they stay pending until one does.
CAPABILITIES_BY_VARIANT = {
    "Tracking": frozenset({"url"}),
    "Account": frozenset({"url"}),
}
PENDING_CAPABILITIES_BY_VARIANT = {
    "Tracking": frozenset({"delivery_window", "pickup_point"}),
    "Account": frozenset({"delivery_window", "pickup_point"}),
}

# The ``?template=`` parameter matters: without it the link opens a blank form,
# and the report comes back missing the version and the log line we need.
NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-instabox/issues/new"
    "?template=unrecognised_status.yml"
)

# --- Tracking route ---------------------------------------------------------
#
# Keyless: the tracking code alone reads the order. ``META_URL`` routes it, then
# one of the two read URLs below serves it, because locker orders and door
# deliveries live on different routes with different shapes and different
# status vocabularies. ``track.instabox.com`` is a front-end only; the API sits
# on the shared backend host below.
TRACKING_API_BASE = "https://tracking.budbee.com/api"
META_URL = f"{TRACKING_API_BASE}/v3/orders/{{tracking_code}}/meta"
BOX_URL = f"{TRACKING_API_BASE}/box/{{tracking_code}}"
ORDER_URL = f"{TRACKING_API_BASE}/v3/orders/{{tracking_code}}"
TRACKING_URL = "https://track.instabox.com/{tracking_code}"
TRACKING_LINK_HOST = "track.instabox.com"

# ``meta.type``: which read route serves the order, and which status map applies.
ORDER_TYPE_BOX = "BOX"  # to a locker; read via BOX_URL
ORDER_TYPE_DELIVERY = "DELIVERY"  # to the door; read via ORDER_URL

# ``/v3/*`` routes report a failure inside an HTTP 200; ``/box/`` answers a real
# 404 instead.
ERROR_ORDER_NOT_FOUND = "ORDER_NOT_FOUND"

# ``meta.brand`` of an Instabox order. The backend also serves its sibling
# brands, so anything else is worth hearing about.
OWN_BRAND = "INSTABOX"

# ``consignment.type`` is the shipment's direction, not its destination: it
# reads ``DELIVERY`` on locker orders too. These two are the user sending.
OUTGOING_CONSIGNMENT_TYPES = frozenset({"RETURN", "ON_DEMAND_PICKUP"})

# A return label collected from the user is outgoing whatever the consignment
# says, and it is the one outgoing signal in both status maps.
STATUS_COLLECTED_SHIPPING_LABEL = "CollectedShippingLabel"

# --- Account ----------------------------------------------------------------
#
# The login and the inbox sit on two bases of one host: ``/v1/auth/*`` under
# ``/mobile-user``, the inbox and the order router on the root.
ACCOUNT_API_BASE = "https://tracking-api.instabee.com"
AUTH_BASE = f"{ACCOUNT_API_BASE}/mobile-user"
AUTH_INIT_URL = f"{AUTH_BASE}/v1/auth/init"
AUTH_CONFIRM_URL = f"{AUTH_BASE}/v1/auth/confirm"
AUTH_LOGIN_URL = f"{AUTH_BASE}/v1/auth/login"
AUTH_REFRESH_URL = f"{AUTH_BASE}/v1/auth/refresh-token"
PUBLIC_LOGIN_URL = f"{ACCOUNT_API_BASE}/public/jwt/login"
CARDS_ACTIVE_URL = f"{ACCOUNT_API_BASE}/jwt/cards/active"
CARDS_INACTIVE_URL = f"{ACCOUNT_API_BASE}/jwt/cards/inactive"
ACCOUNT_META_URL = f"{ACCOUNT_API_BASE}/meta/{{token}}"
START_PAGE_URL = f"{ACCOUNT_API_BASE}/{{path}}/{{token}}/start-page"
# The order detail page's path segment per card ``meta.type``.
START_PAGE_PATHS = {
    "HOME": "home",
    "LOCKER": "locker",
    "LOCKER_RETURN": "locker-return",
    "LOCKER_TO_LOCKER_SENDER": "locker-to-locker-sender",
    "LOCKER_TO_LOCKER_RECIPIENT": "locker-to-locker-recipient",
}

# Sent on every account call.
IBEE_BRAND = "instabox"
IBEE_CLIENT_PLATFORM = "android"
IBEE_API_VERSION = "20261021"

# The login's two channels: a closed enum on the server.
CHANNEL_EMAIL = "email"
CHANNEL_SMS = "sms"

# Country picked at setup -> the locale the login sends, and the dialling code
# a local phone number gets.
# The login takes a language-country tag, as the app builds it.
COUNTRY_LOCALES = {
    "BE": "nl-BE",
    "DK": "da-DK",
    "FI": "fi-FI",
    "NL": "nl-NL",
    "NO": "no-NO",
    "SE": "sv-SE",
}
COUNTRY_DIALLING_CODES = {
    "BE": "32",
    "DK": "45",
    "FI": "358",
    "NL": "31",
    "NO": "47",
    "SE": "46",
}
DEFAULT_COUNTRY = "SE"

# Config entry data of an account entry. Spelled as the server spells them, so
# the diagnostics redaction list matches what is stored.
CONF_INPUT = "input"
CONF_CHANNEL = "channel"
CONF_COUNTRY = "country"
CONF_DEVICE_ID = "deviceId"
CONF_ACCESS_TOKEN = "accessToken"
CONF_ACCESS_TOKEN_EXPIRES_AT = "accessTokenExpiresAt"
CONF_REFRESH_TOKEN = "refreshToken"

# Refresh a little before the access token runs out, so a poll never races it.
TOKEN_REFRESH_MARGIN_SECONDS = 60

# Polls a finished inbox order gets to resolve before it is left alone.
INACTIVE_UNREAD_POLLS = 3

# The card buckets of the inbox. Direction comes from the API itself.
CARDS_RECEIVING = "receiving"
CARDS_SENDING = "sending"

# --- Tracked codes and options ----------------------------------------------
#
# Tracking hub only: the user-entered codes, as a list of ``{tracking_code}``
# dicts in the entry options, so a per-parcel field can slot in later.
CONF_PARCELS = "parcels"
CONF_TRACKING_CODE = "tracking_code"
CONF_CONTENTS = "contents"
CONF_CONFIG_ENTRY_ID = "config_entry_id"

# Delivered-parcels retention: keep delivered parcels visible for the last N
# days, or keep only the N most recent — identical across the suite.
CONF_DELIVERED_FILTER_TYPE = "delivered_filter_type"
CONF_DELIVERED_FILTER_AMOUNT = "delivered_filter_amount"
DEFAULT_DELIVERED_FILTER_TYPE = "days"
DEFAULT_DELIVERED_FILTER_AMOUNT = 7

# No ``include_history`` option: neither route returns an event list for a
# locker order, so ``history`` is always ``None``, and a toggle that can never
# produce anything is worse than no toggle.

# Dynamic, status-driven polling — unconditional, no user-facing interval.
#
# Quiet window: no polling between these local hours except the two anchors.
QUIET_WINDOW_START_HOUR = 0
QUIET_WINDOW_END_HOUR = 6

# Hot = an active parcel is out_for_delivery within HOT_LOOKAHEAD_HOURS of its
# planned_from (or has none); mid = anything else in flight. The tracking hub
# stops entirely when nothing is in flight; an account never does, because a
# poll is the only way a new parcel on the account is discovered.
HOT_INTERVAL_MINUTES = 15
MID_INTERVAL_MINUTES = 45
HOT_LOOKAHEAD_HOURS = 1

# Small, stable per-install offset so installs do not all poll on the same
# second. Deterministic (hash of the config entry id), not random.
STAGGER_MINUTES = 7
