"""What both sources' coordinators share: polling tiers, lists, contents and events.

Each source fetches its own way and hands :meth:`InstaboxCoordinator._publish`
a list of :class:`Entry`; from there on the two behave identically, so the
sensors, the calendar and the bus events do not care where a parcel came from.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
import hashlib
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    HOT_INTERVAL_MINUTES,
    HOT_LOOKAHEAD_HOURS,
    MID_INTERVAL_MINUTES,
    QUIET_WINDOW_END_HOUR,
    QUIET_WINDOW_START_HOUR,
    STAGGER_MINUTES,
    ParcelStatus,
)
from .contents import ContentsStore
from .parcel_contract import apply_delivered_filter, sort_parcels_by_ts
from .report import warn_once
from .tracking.parcels import zone_name

_LOGGER = logging.getLogger(__name__)


def _stagger_minutes(entry_id: str) -> int:
    """Deterministic per-install offset, stable across restarts."""
    digest = hashlib.sha256(entry_id.encode()).hexdigest()
    return int(digest, 16) % STAGGER_MINUTES


def _in_quiet_window(moment: datetime) -> bool:
    """Whether ``moment`` (local time) falls in the no-polling window."""
    return QUIET_WINDOW_START_HOUR <= moment.hour < QUIET_WINDOW_END_HOUR


def _next_anchor(now: datetime) -> datetime:
    """Return the next of the two daily anchors (00:00 / 06:00 local)."""
    six_today = now.replace(
        hour=QUIET_WINDOW_END_HOUR, minute=0, second=0, microsecond=0
    )
    if now < six_today:
        return six_today
    return (now + timedelta(days=1)).replace(
        hour=QUIET_WINDOW_START_HOUR, minute=0, second=0, microsecond=0
    )


def _hottest_tier_minutes(
    active_parcels: list[dict], now: datetime, *, stop_when_idle: bool
) -> int | None:
    """Return the polling tier, or ``None`` to stop polling.

    Only a tracking hub stops: with nothing in flight there is nothing to ask
    about. An account keeps the mid tier, because a poll is how a new parcel on
    the account is discovered.
    """
    if not active_parcels:
        return None if stop_when_idle else MID_INTERVAL_MINUTES

    for parcel in active_parcels:
        if parcel["status"] != ParcelStatus.OUT_FOR_DELIVERY:
            continue
        planned_dt = dt_util.parse_datetime(parcel.get("planned_from") or "")
        if planned_dt is None:
            return HOT_INTERVAL_MINUTES
        if dt_util.as_utc(now) >= dt_util.as_utc(planned_dt) - timedelta(
            hours=HOT_LOOKAHEAD_HOURS
        ):
            return HOT_INTERVAL_MINUTES

    return MID_INTERVAL_MINUTES


# Home Assistant floors the loop time when it schedules a refresh, so a poll
# aimed exactly at an anchor can fire up to a second early, land just outside
# the quiet window and reschedule itself for the same anchor in a tight loop.
_ANCHOR_SLACK = timedelta(seconds=2)


def _next_update_interval(
    now: datetime, tier_minutes: int | None, entry_id: str
) -> timedelta | None:
    """Turn a tier into the next ``update_interval``, honouring the quiet window."""
    if tier_minutes is None:
        return None

    if _in_quiet_window(now):
        return _next_anchor(now) - now + _ANCHOR_SLACK

    stagger = timedelta(minutes=_stagger_minutes(entry_id))
    candidate = now + timedelta(minutes=tier_minutes) + stagger
    if _in_quiet_window(candidate):
        return _next_anchor(now) - now + _ANCHOR_SLACK
    return candidate - now


@dataclass
class Entry:
    """One normalised parcel, with the code its contents are keyed on."""

    code: str
    parcel: dict
    outgoing: bool = False


class InstaboxCoordinator(DataUpdateCoordinator[list[dict]]):
    """Publishes the canonical parcel lists and fires the parcel events.

    ``data`` is the active incoming parcels, ``delivered`` the collected ones,
    and ``outgoing`` / ``delivered_outgoing`` the same split for parcels the
    user is sending.
    """

    config_entry: ConfigEntry
    # Whether polling stops entirely when nothing is in flight.
    stop_when_idle = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            # Recomputed after every refresh; start hot so the first poll is prompt.
            update_interval=timedelta(minutes=HOT_INTERVAL_MINUTES),
        )
        self.contents_store = ContentsStore(hass, entry.entry_id)
        self.delivered: list[dict] = []
        self.outgoing: list[dict] = []
        self.delivered_outgoing: list[dict] = []
        # id(published parcel) -> the code its contents are keyed on, rebuilt
        # every poll.
        self._parcel_codes: dict[int, str] = {}
        # barcode -> last seen status per direction, and (planned_from,
        # planned_to). ``None`` until the first refresh, so a restart does not
        # announce every parcel again.
        self._known_state: dict[str, ParcelStatus] | None = None
        self._known_outgoing_state: dict[str, ParcelStatus] | None = None
        self._known_delivery_times: dict[str, tuple[str | None, str | None]] | None = (
            None
        )
        self._cached_device_id: str | None = None
        self._current_tier_minutes: int | None = None
        self.last_success_time: datetime | None = None

    @property
    def current_tier_minutes(self) -> int | None:
        """Tier minutes computed on the last refresh (diagnostics only)."""
        return self._current_tier_minutes

    @property
    def known_codes(self) -> set[str]:
        """Every code a published parcel is keyed on, for ``update_contents``."""
        return set(self._parcel_codes.values())

    def _all_parcels(self) -> list[dict]:
        return [
            *(self.data or []),
            *self.delivered,
            *self.outgoing,
            *self.delivered_outgoing,
        ]

    def _apply_contents(self, parcel: dict, code: str) -> dict:
        """Put the user's own contents text over the carrier's, when there is one."""
        user_value = self.contents_store.get(code)
        if user_value is not None:
            parcel["contents"] = user_value
        return parcel

    @callback
    def async_reapply_contents(self) -> None:
        """Show a changed contents value without polling the carrier again.

        Publishes new dicts: Home Assistant's current states hold the old ones,
        so changing those in place would look like no change at all.
        """
        codes: dict[int, str] = {}

        def reapplied(parcels: list[dict]) -> list[dict]:
            fresh = []
            for parcel in parcels:
                code = self._parcel_codes.get(id(parcel), parcel.get("barcode") or "")
                copy = self._apply_contents({**parcel, "contents": None}, code)
                codes[id(copy)] = code
                fresh.append(copy)
            return fresh

        self.data = reapplied(self.data or [])
        self.delivered = reapplied(self.delivered)
        self.outgoing = reapplied(self.outgoing)
        self.delivered_outgoing = reapplied(self.delivered_outgoing)
        self._parcel_codes = codes
        self.async_update_listeners()

    def _device_id(self) -> str | None:
        """Resolve (and cache) this entry's device id for event payloads."""
        if self._cached_device_id is not None:
            return self._cached_device_id
        registry = dr.async_get(self.hass)
        device = next(
            iter(
                dr.async_entries_for_config_entry(registry, self.config_entry.entry_id)
            ),
            None,
        )
        if device is not None:
            self._cached_device_id = device.id
        return self._cached_device_id

    async def _async_zones(self, raws: list[dict]) -> dict[str, tzinfo | None]:
        """Resolve every time zone the orders name, off the event loop."""
        return {
            name: await dt_util.async_get_time_zone(name)
            for raw in raws
            if (name := zone_name(raw)) is not None
        }

    async def _async_update_data(self) -> list[dict]:
        try:
            return await self._async_poll()
        except Exception:
            # The base class keeps the last interval after a failure, which
            # after an overnight poll is the whole quiet window.
            now = dt_util.now()
            tier = _hottest_tier_minutes(
                (self.data or []) + self.outgoing, now, stop_when_idle=False
            )
            self.update_interval = _next_update_interval(
                now, tier, self.config_entry.entry_id
            )
            raise

    async def _async_poll(self) -> list[dict]:
        raise NotImplementedError

    def _publish(
        self,
        entries: list[Entry],
        *,
        fetched: bool,
        never_fetched: Collection[str] = (),
    ) -> list[dict]:
        """Overlay contents, split, sort, fire events and schedule the next poll.

        ``fetched`` says whether anything came from the carrier this poll, so a
        poll served entirely from cache does not stamp the last-update sensor.
        """
        for entry in entries:
            self._apply_contents(entry.parcel, entry.code)
        self._parcel_codes = {id(entry.parcel): entry.code for entry in entries}

        if any(entry.outgoing for entry in entries):
            warn_once(
                "direction:outgoing",
                "Instabox reported a parcel you are sending for the first time. "
                "That split has never been checked against a real parcel, so "
                "please tell us whether it got it right. If it is one you are "
                "receiving, it is now on the wrong sensor.",
            )

        delivered_in, active_in = _split_delivered(
            [entry.parcel for entry in entries if not entry.outgoing]
        )
        delivered_out, self.outgoing = _split_delivered(
            [entry.parcel for entry in entries if entry.outgoing]
        )
        self.delivered = apply_delivered_filter(delivered_in, self.config_entry)
        self.delivered_outgoing = apply_delivered_filter(
            delivered_out, self.config_entry
        )

        # Events and remembered state cover every parcel; the retention option
        # only limits what the delivered sensors show. A never-fetched parcel
        # stays out: its placeholder status is not the carrier's, and the first
        # real one would otherwise fire as a change or a delivery. One already
        # known keeps its remembered state.
        combined_in = [
            parcel
            for parcel in active_in + delivered_in
            if self._parcel_codes[id(parcel)] not in never_fetched
            or parcel["barcode"] in (self._known_state or {})
        ]
        combined_out = [
            parcel
            for parcel in self.outgoing + delivered_out
            if self._parcel_codes[id(parcel)] not in never_fetched
            or parcel["barcode"] in (self._known_outgoing_state or {})
        ]
        self._fire_change_events(combined_in)
        self._fire_outgoing_change_events(combined_out)
        self._known_state = _status_map(combined_in)
        self._known_outgoing_state = _status_map(combined_out)
        self._known_delivery_times = {
            parcel["barcode"]: (parcel.get("planned_from"), parcel.get("planned_to"))
            for parcel in combined_in
            if parcel.get("barcode")
        }

        if fetched:
            self.last_success_time = datetime.now(UTC)

        now = dt_util.now()
        # A parcel the user sends out for delivery is just as hot as one arriving.
        self._current_tier_minutes = _hottest_tier_minutes(
            active_in + self.outgoing, now, stop_when_idle=self.stop_when_idle
        )
        self.update_interval = _next_update_interval(
            now, self._current_tier_minutes, self.config_entry.entry_id
        )
        return active_in

    def _fire_change_events(self, parcels: list[dict]) -> None:
        """Fire registered / status-changed / delivered / delivery-time events.

        Silent on the first refresh. The hop **to** ``delivered`` fires only
        ``_parcel_delivered``; a barcode first seen already delivered fires
        nothing; an ETA going to ``None`` is silent.
        """
        if self._known_state is None:
            return

        known_times = self._known_delivery_times or {}
        device_id = self._device_id()

        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode:
                continue
            new_status = parcel["status"]
            if barcode not in self._known_state:
                if new_status != ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_registered",
                        {**parcel, "device_id": device_id},
                    )
                continue

            old_status = self._known_state[barcode]
            if old_status != new_status:
                if new_status == ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_delivered",
                        {**parcel, "device_id": device_id},
                    )
                else:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_status_changed",
                        {
                            **parcel,
                            "device_id": device_id,
                            "old_status": old_status,
                            "new_status": new_status,
                        },
                    )

            old_from, old_to = known_times.get(barcode, (None, None))
            new_from = parcel.get("planned_from")
            new_to = parcel.get("planned_to")
            if (new_from is not None and new_from != old_from) or (
                new_to is not None and new_to != old_to
            ):
                self.hass.bus.async_fire(
                    f"{DOMAIN}_parcel_delivery_time_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_planned_from": old_from,
                        "new_planned_from": new_from,
                        "old_planned_to": old_to,
                        "new_planned_to": new_to,
                    },
                )

    def _fire_outgoing_change_events(self, parcels: list[dict]) -> None:
        """Fire outgoing status-changed / delivered events.

        No ``registered`` and no delivery-time event for outgoing, as in the
        rest of the suite.
        """
        if self._known_outgoing_state is None:
            return
        device_id = self._device_id()
        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode or barcode not in self._known_outgoing_state:
                continue
            old_status = self._known_outgoing_state[barcode]
            new_status = parcel["status"]
            if old_status == new_status:
                continue
            if new_status == ParcelStatus.DELIVERED:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_delivered",
                    {**parcel, "device_id": device_id},
                )
            else:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_status_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_status": old_status,
                        "new_status": new_status,
                    },
                )


def _split_delivered(parcels: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (delivered, active), both sorted per the contract."""
    delivered = sort_parcels_by_ts(
        [p for p in parcels if p["delivered"]], "delivered_at", descending=True
    )
    active = sort_parcels_by_ts(
        [p for p in parcels if not p["delivered"]], "planned_from"
    )
    return delivered, active


def _status_map(parcels: list[dict]) -> dict[str, ParcelStatus]:
    return {p["barcode"]: p["status"] for p in parcels if p.get("barcode")}
