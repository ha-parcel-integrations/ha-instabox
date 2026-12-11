"""Coordinator for an Instabox account: the inbox, bridged to the tracking route.

Each inbox card is read on the tracking route, in this order:

1. the card's own ``meta.token``;
2. else the ``orderToken`` the logged-in order router gives for that token;
3. else the card is published with status ``unknown``.

The winning token is cached per card. Inactive cards are finished parcels:
each is resolved once and never polled again.

Each card keeps a trace of what every step answered (outcomes only, never a
token), and diagnostics adds a live read of the app's own detail page, so one
diagnostics file shows which route, if any, can read an Instabox parcel.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from ..const import INACTIVE_UNREAD_POLLS
from ..coordinator import Entry, InstaboxCoordinator
from ..report import warn_once
from ..tracking.api import InstaboxTrackingClient, InstaboxTrackingError
from ..tracking.parcels import normalize_parcel
from .api import InstaboxAccountClient, InstaboxAccountError, InstaboxAuthError
from .parcels import (
    attach_card,
    card_key,
    card_meta,
    card_token,
    iter_cards,
    normalize_card,
    note_cards,
)

_LOGGER = logging.getLogger(__name__)

BRIDGE_CARD_TOKEN = "the card's own token"
BRIDGE_ORDER_TOKEN = "the order router's orderToken"


@dataclass
class _Resolved:
    """A card and what the tracking route said about it (``None``: nothing)."""

    card: dict
    outgoing: bool
    raw: dict[str, Any] | None


def describe_start_page(payload: dict[str, Any]) -> dict[str, Any]:
    """Describe the app's order detail page by its shape, never its text."""
    sections = payload.get("sections")
    described: list[dict[str, Any]] = []
    journey: dict[str, Any] | None = None
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict):
            continue
        content = section.get("content")
        described.append(
            {
                "type": str(section.get("type")),
                "content_keys": sorted(content)
                if isinstance(content, dict)
                else type(content).__name__,
            }
        )
        if isinstance(content, dict) and isinstance(content.get("checkpoints"), list):
            points = [p for p in content["checkpoints"] if isinstance(p, dict)]
            journey = {
                "checkpoints": len(points),
                "checkpoint_keys": sorted({k for p in points for k in p}),
                "icons": sorted({str(p.get("icon")) for p in points}),
                "all_timestamped": all(p.get("timestamp") for p in points),
            }
    return {
        "keys": sorted(payload),
        "sections": described,
        "journey": journey,
    }


class _TransientError(Exception):
    """The tracking route or the network failed for one card this poll."""


class InstaboxAccountCoordinator(InstaboxCoordinator):
    """Polls one account's inbox and reads each parcel's status."""

    # A poll is how a new parcel on the account is discovered.
    stop_when_idle = False

    def __init__(
        self,
        hass: HomeAssistant,
        client: InstaboxAccountClient,
        tracking: InstaboxTrackingClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(hass, entry)
        self._client = client
        self._tracking = tracking
        # card key -> the token that resolved on the tracking route.
        self._winning: dict[str, str] = {}
        # Card keys whose last read failed: the first failure warns, repeats
        # log at DEBUG and a recovery once at INFO.
        self._failing: set[str] = set()
        # card key -> last resolution of an active card, kept through a
        # transient failure.
        self._last: dict[str, _Resolved] = {}
        # card key -> the one resolution of an inactive card.
        self._inactive: dict[str, _Resolved] = {}
        self._unread_polls: dict[str, int] = {}
        # card key -> what each bridge step answered, for diagnostics.
        self._traces: dict[str, dict[str, Any]] = {}
        self._cards: dict[str, dict] = {}

    async def _async_poll(self) -> list[dict]:
        try:
            active = await self._client.async_get_cards(active=True)
            inactive = await self._client.async_get_cards(active=False)
        except InstaboxAuthError as err:
            raise ConfigEntryAuthFailed("Instabox sign-in expired") from err
        except InstaboxAccountError as err:
            raise UpdateFailed(f"Instabox inbox unavailable: {err}") from err
        note_cards(active)
        note_cards(inactive)

        resolved: list[_Resolved] = []
        active_keys: set[str] = set()
        for card, outgoing in iter_cards(active):
            if (key := card_key(card)) is None:
                self._warn_keyless(card)
                continue
            active_keys.add(key)
            self._note_card(key, card, "active")
            try:
                result = await self._async_resolve(card, outgoing, key)
            except _TransientError:
                result = self._last.get(key) or _Resolved(card, outgoing, None)
            else:
                self._last[key] = result
            resolved.append(result)

        inactive_keys: set[str] = set()
        inactive_results: set[int] = set()
        for card, outgoing in iter_cards(inactive):
            if (key := card_key(card)) is None:
                self._warn_keyless(card)
                continue
            inactive_keys.add(key)
            self._note_card(key, card, "inactive")
            if (done := self._inactive.get(key)) is None:
                try:
                    done = await self._async_resolve(card, outgoing, key)
                except _TransientError:
                    continue
                # A finished order the bridge cannot read gets a few more polls,
                # then is left alone: old orders may no longer resolve at all.
                tries = self._unread_polls.get(key, 0) + 1
                if done.raw is not None or tries >= INACTIVE_UNREAD_POLLS:
                    self._inactive[key] = done
                    self._unread_polls.pop(key, None)
                else:
                    self._unread_polls[key] = tries
            inactive_results.add(id(done))
            resolved.append(done)

        self._last = {k: v for k, v in self._last.items() if k in active_keys}
        self._failing &= active_keys | inactive_keys
        self._inactive = {k: v for k, v in self._inactive.items() if k in inactive_keys}
        self._unread_polls = {
            k: v for k, v in self._unread_polls.items() if k in inactive_keys
        }
        seen = active_keys | inactive_keys
        self._traces = {k: v for k, v in self._traces.items() if k in seen}
        self._cards = {k: v for k, v in self._cards.items() if k in seen}
        self._winning = {
            k: v
            for k, v in self._winning.items()
            if k in active_keys or k in inactive_keys
        }

        zones = await self._async_zones([r.raw for r in resolved if r.raw])
        entries: list[Entry] = []
        for result in resolved:
            if result.raw is None:
                parcel = normalize_card(result.card)
            else:
                parcel = attach_card(
                    normalize_parcel(result.raw, zones=zones), result.card
                )
            # A finished card counts only once it is delivered; anything else
            # on it (returned, cancelled, unreadable) is over and not tracked.
            if id(result) in inactive_results and not parcel["delivered"]:
                continue
            if not parcel.get("barcode"):
                continue
            entries.append(Entry(parcel["barcode"], parcel, result.outgoing))

        return self._publish(entries, fetched=True)

    def _note_card(self, key: str, card: dict, bucket: str) -> None:
        trace = self._traces.setdefault(key, {})
        trace["bucket"] = bucket
        trace["type"] = card_meta(card).get("type")
        self._cards[key] = card

    async def async_card_report(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return each card's bridge trace plus a live read of its detail page.

        Outcomes, key names and enum values only: never a token or display text.
        """
        report: list[dict[str, Any]] = []
        for key, trace in list(self._traces.items())[:limit]:
            card = self._cards.get(key, {})
            token = card_token(card)
            order_type = str(card_meta(card).get("type") or "")
            if token is None:
                page: Any = "no token"
            else:
                try:
                    payload = await self._client.async_get_start_page(order_type, token)
                except InstaboxAuthError:
                    page = "sign-in rejected"
                except InstaboxAccountError as err:
                    page = f"refused: HTTP {err.status_code} {err.error_code}"
                except aiohttp.ClientError as err:
                    page = f"error: {type(err).__name__}"
                else:
                    page = (
                        describe_start_page(payload)
                        if payload is not None
                        else "not found, or a type without a detail page"
                    )
            report.append({**trace, "start_page": page})
        return report

    @staticmethod
    def _warn_keyless(card: dict) -> None:
        warn_once(
            "inbox:keyless-card",
            "An Instabox inbox parcel has neither an id nor a token, so it "
            "cannot be tracked.\n  keys=%s",
            sorted(card),
        )

    async def _async_resolve(self, card: dict, outgoing: bool, key: str) -> _Resolved:
        """Read a card's parcel through the bridge; raise ``_TransientError`` on a blip."""
        try:
            raw = await self._async_bridge(card, key)
        except InstaboxAuthError as err:
            raise ConfigEntryAuthFailed("Instabox sign-in expired") from err
        except (
            InstaboxTrackingError,
            InstaboxAccountError,
            aiohttp.ClientError,
        ) as err:
            if key in self._failing:
                _LOGGER.debug("Instabox inbox parcel still unreadable: %s", err)
            else:
                self._failing.add(key)
                _LOGGER.warning("Instabox could not read an inbox parcel: %s", err)
            raise _TransientError from err
        if key in self._failing:
            self._failing.discard(key)
            _LOGGER.info("Instabox inbox parcel readable again")
        if raw is None:
            warn_once(
                "bridge:none",
                "Instabox could not read the status of a parcel in your account. "
                "It is shown as 'unknown' until we learn how. Neither its own "
                "token nor the order router's answer resolved on the tracking "
                "route; please tell us whether the parcel is new or already "
                "on its way.\n  raw_status=%s",
                normalize_card(card)["raw_status"],
            )
        return _Resolved(card, outgoing, raw)

    async def _async_bridge(self, card: dict, key: str) -> dict[str, Any] | None:
        trace = self._traces.setdefault(key, {})
        for step in ("card_token", "order_router", "order_token"):
            trace.pop(step, None)
        trace["read_through"] = None

        if (known := self._winning.get(key)) is not None:
            raw = await self._tracking.async_get_parcel(known)
            if raw is not None:
                trace["read_through"] = "the token that worked before"
                return raw

        token = card_token(card)
        if token is None:
            trace["card_token"] = "missing"
            return None
        raw = await self._async_step(trace, "card_token", token)
        if raw is not None:
            self._win(key, token, BRIDGE_CARD_TOKEN)
            trace["read_through"] = BRIDGE_CARD_TOKEN
            return raw

        try:
            meta = await self._client.async_get_order_meta(token)
        except InstaboxAuthError:
            raise
        except InstaboxAccountError as err:
            trace["order_router"] = f"refused: HTTP {err.status_code} {err.error_code}"
            _LOGGER.debug("Instabox order router refused a card token: %s", err)
            return None
        order_token = meta.get("orderToken") if meta else None
        if not order_token:
            if meta is None:
                trace["order_router"] = "not found"
            else:
                trace["order_router"] = f"no orderToken; keys={sorted(meta)}"
                warn_once(
                    "bridge:meta-shape",
                    "The Instabox order router answered without an orderToken."
                    "\n  keys=%s",
                    sorted(meta),
                )
            return None
        order_token = str(order_token)
        if order_token == token:
            trace["order_router"] = "orderToken is the card's own token"
            return None
        trace["order_router"] = "orderToken"
        raw = await self._async_step(trace, "order_token", order_token)
        if raw is not None:
            self._win(key, order_token, BRIDGE_ORDER_TOKEN)
            trace["read_through"] = BRIDGE_ORDER_TOKEN
        return raw

    async def _async_step(
        self, trace: dict[str, Any], step: str, token: str
    ) -> dict[str, Any] | None:
        """Read ``token`` on the tracking route and note the outcome under ``step``."""
        try:
            raw = await self._tracking.async_get_parcel(token)
        except (InstaboxTrackingError, aiohttp.ClientError) as err:
            status = getattr(err, "status_code", None)
            trace[step] = f"error: {type(err).__name__}" + (
                f" HTTP {status}" if status else ""
            )
            raise
        trace[step] = "found" if raw is not None else "not found"
        return raw

    def _win(self, key: str, token: str, bridge: str) -> None:
        self._winning[key] = token
        if bridge == BRIDGE_CARD_TOKEN:
            # Confirmed on a real account; only the order router is still unseen.
            return
        warn_once(
            f"bridge:{bridge}",
            "Instabox read a parcel in your account through %s. That route has "
            "never been confirmed; please tell us it worked.",
            bridge,
        )
