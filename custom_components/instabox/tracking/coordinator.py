"""Coordinator for the tracking hub: polls the codes the user entered."""

from __future__ import annotations

import asyncio
import logging

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from ..const import CONF_PARCELS, CONF_TRACKING_CODE
from ..coordinator import Entry, InstaboxCoordinator
from .api import InstaboxTrackingClient, InstaboxTrackingError
from .parcels import is_outgoing, normalize_parcel

_LOGGER = logging.getLogger(__name__)

# Base for the 429 backoff when the response carries no ``Retry-After``:
# ``BACKOFF_BASE_SECONDS * 2**consecutive_429``, capped.
BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 3600


def _short(code: str) -> str:
    """Return the code's last characters: the full code opens the order."""
    return f"…{code[-4:]}" if len(code) > 4 else "…"


class InstaboxTrackingCoordinator(InstaboxCoordinator):
    """Polls each tracked code and publishes the canonical parcel lists."""

    stop_when_idle = True

    def __init__(
        self,
        hass: HomeAssistant,
        client: InstaboxTrackingClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(hass, entry)
        self._client = client
        # code -> last good payload, so a failed fetch or a not-found blip keeps
        # the parcel visible.
        self._raw_cache: dict[str, dict] = {}
        # Codes found delivered on an earlier poll: their payload can never
        # change again, so they cost no more requests.
        self._delivered_codes: set[str] = set()
        # Codes whose last fetch failed, so a lasting failure logs once.
        self._failing_codes: set[str] = set()
        self._consecutive_429 = 0

    @property
    def delivered_codes(self) -> set[str]:
        """Codes currently skipped from the fetch (diagnostics only)."""
        return self._delivered_codes

    def _tracked(self) -> list[str]:
        return [
            item[CONF_TRACKING_CODE]
            for item in self.config_entry.options.get(CONF_PARCELS, [])
            if item.get(CONF_TRACKING_CODE)
        ]

    async def _async_poll(self) -> list[dict]:
        codes = self._tracked()
        tracked = set(codes)
        for code in list(self._raw_cache):
            if code not in tracked:
                del self._raw_cache[code]
                self._client.forget(code)
        self._delivered_codes &= tracked
        self._failing_codes &= tracked

        to_fetch = [code for code in codes if code not in self._delivered_codes]
        results = await asyncio.gather(
            *(self._client.async_get_parcel(code) for code in to_fetch),
            return_exceptions=True,
        )

        raws: dict[str, dict] = {}
        errors = 0
        retry_afters: list[float] = []
        saw_429 = False
        for code, result in zip(to_fetch, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, (InstaboxTrackingError, aiohttp.ClientError)):
                    raise result
                errors += 1
                # Some aiohttp errors quote the URL, which holds the code.
                reason = str(result).replace(code, _short(code))
                if (
                    isinstance(result, InstaboxTrackingError)
                    and result.status_code == 429
                ):
                    saw_429 = True
                    if result.retry_after is not None:
                        retry_afters.append(result.retry_after)
                if code in self._failing_codes:
                    _LOGGER.debug(
                        "Instabox fetch still failing for %s: %s", _short(code), reason
                    )
                else:
                    self._failing_codes.add(code)
                    _LOGGER.warning(
                        "Instabox fetch failed for %s: %s", _short(code), reason
                    )
                if (cached := self._raw_cache.get(code)) is not None:
                    raws[code] = cached
                continue

            if code in self._failing_codes:
                self._failing_codes.discard(code)
                _LOGGER.info("Instabox fetch for %s recovered", _short(code))

            if result is None:
                # Unknown, or not handed over yet: keep what we had, else a
                # pending placeholder so the user still sees the parcel.
                raws[code] = self._raw_cache.get(code) or {"token": code}
                continue

            result.setdefault("token", code)
            self._raw_cache[code] = result
            raws[code] = result

        for code in self._delivered_codes:
            if (cached := self._raw_cache.get(code)) is not None:
                raws[code] = cached

        if saw_429:
            # One hot parcel's cadence must not keep hammering an endpoint that
            # just asked everyone to slow down.
            self._consecutive_429 += 1
            retry_after = (
                max(retry_afters)
                if retry_afters
                else min(
                    BACKOFF_BASE_SECONDS * 2**self._consecutive_429,
                    BACKOFF_CAP_SECONDS,
                )
            )
            raise UpdateFailed("Instabox rate-limited (429)", retry_after=retry_after)
        self._consecutive_429 = 0

        if to_fetch and errors == len(to_fetch) and not raws:
            raise UpdateFailed("Instabox unreachable for all tracked parcels")

        # A parcel that has never been fetched successfully still needs its
        # place in the data: without it the sensor is dropped from the registry
        # and polling can stop before the parcel is ever retried.
        never_fetched = {code for code in to_fetch if code not in raws}
        for code in never_fetched:
            raws[code] = {"token": code}

        zones = await self._async_zones(list(raws.values()))
        entries = [
            Entry(code, normalize_parcel(raw, zones=zones), is_outgoing(raw))
            for code, raw in raws.items()
        ]
        self._delivered_codes = {
            entry.code for entry in entries if entry.parcel["delivered"]
        }
        return self._publish(
            entries,
            fetched=not to_fetch or errors < len(to_fetch),
            never_fetched=never_fetched,
        )
