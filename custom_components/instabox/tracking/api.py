"""Client for the keyless tracking route.

Reading one order takes two calls, and the first one is not optional:

``GET /v3/orders/{code}/meta``
    The router. Returns ``{type, country, brand, defaultLocale, system}`` with
    no credential. ``type`` picks both the read route below *and* the status
    vocabulary: the backend runs two, in which ``Delivered`` means different
    things.

``GET /box/{code}`` (``type == BOX``) or ``GET /v3/orders/{code}`` (``DELIVERY``)
    The order itself. The routes are not interchangeable: a locker order is
    ``ORDER_NOT_FOUND`` on the orders route and vice versa.

The ``/v3/*`` routes answer **HTTP 200 with the failure in the body**, while
``/box/`` answers a real ``404``, so the client needs both checks.

* ``async_get_parcel`` returns the raw order dict, with the ``meta`` response
  merged in under ``meta``,
* returns ``None`` when the code is unknown or not handed over yet (a normal
  state, never an error),
* raises :class:`InstaboxTrackingError` for anything else, with
  ``status_code`` and ``retry_after`` set on a 429 for the coordinator's backoff,
* lets ``aiohttp.ClientError`` propagate untouched.
"""

from __future__ import annotations

from typing import Any

import aiohttp

from ..const import (
    BOX_URL,
    ERROR_ORDER_NOT_FOUND,
    META_URL,
    ORDER_TYPE_BOX,
    ORDER_TYPE_DELIVERY,
    ORDER_URL,
)
from ..report import warn_once


class InstaboxTrackingError(Exception):
    """Raised when the tracking route returns an unexpected response."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Store the detail, the status code and the ``Retry-After`` header."""
        super().__init__(f"Instabox tracking request failed: {detail}")
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after


class InstaboxTrackingClient:
    """Client for the keyless tracking endpoints.

    The tracking page can also ask for an e-mail address, but that only
    unmasks the recipient's own name, address and phone in the response, and
    every field a parcel sensor reads is served without it, so this client
    never sends one.
    """

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialise the client with an aiohttp session."""
        self._session = session
        # An order does not change type, so the router runs once per code and
        # every later poll is a single request.
        self._meta_cache: dict[str, dict[str, Any]] = {}
        # Codes the router does not know but the locker route serves.
        self._box_only: set[str] = set()

    def forget(self, tracking_code: str) -> None:
        """Drop a code's cached routing, so a re-added parcel is re-routed."""
        self._meta_cache.pop(tracking_code, None)
        self._box_only.discard(tracking_code)

    async def async_get_parcel(self, tracking_code: str) -> dict[str, Any] | None:
        """Fetch one order, or ``None`` when the code is unknown."""
        if tracking_code in self._box_only:
            return await self._async_get_box(tracking_code)
        meta = self._meta_cache.get(tracking_code)
        if meta is None:
            meta = await self._async_get_meta(tracking_code)
            if meta is None:
                # Instabox locker orders are unknown to the router but served
                # on the locker route, so not-found there is not the last word.
                box = await self._async_get_box(tracking_code, fallback=True)
                if box is not None:
                    self._box_only.add(tracking_code)
                return box
            self._meta_cache[tracking_code] = meta

        order_type = meta.get("type")
        if order_type == ORDER_TYPE_BOX:
            payload = await self._async_get_box(tracking_code)
        elif order_type == ORDER_TYPE_DELIVERY:
            payload = await self._async_get_conspectus(tracking_code)
        else:
            # Try both routes rather than drop the parcel; the mapping falls
            # back to the payload's shape when the type is one it does not know.
            warn_once(
                f"order-type:{order_type}",
                "Unrecognised Instabox order type — help us map it. Only BOX "
                "and DELIVERY are known, so this is a route we have not seen."
                "\n  meta.type=%s → trying both read routes",
                str(order_type),
            )
            payload = await self._async_get_box(tracking_code)
            if payload is None:
                payload = await self._async_get_conspectus(tracking_code)

        if payload is None:
            return None
        return {**payload, "meta": meta}

    async def _async_get_meta(self, tracking_code: str) -> dict[str, Any] | None:
        body = await self._async_get_json(META_URL.format(tracking_code=tracking_code))
        return self._unwrap(body)

    async def _async_get_box(
        self, tracking_code: str, *, fallback: bool = False
    ) -> dict[str, Any] | None:
        try:
            body = await self._async_get_json(
                BOX_URL.format(tracking_code=tracking_code), not_found_status=404
            )
        except InstaboxTrackingError as err:
            # A code the router does not know may be mistyped or not handed
            # over yet: only a 404 from /box is confirmed, so any other refusal
            # keeps it pending instead of failing the poll.
            status = err.status_code
            if (
                fallback
                and status is not None
                and 400 <= status < 500
                and status != 429
            ):
                return None
            raise
        if body is None:
            return None
        if not isinstance(body, dict):
            raise InstaboxTrackingError("unexpected box body (not a JSON object)")
        return body

    async def _async_get_conspectus(self, tracking_code: str) -> dict[str, Any] | None:
        body = await self._async_get_json(ORDER_URL.format(tracking_code=tracking_code))
        payload = self._unwrap(body)
        if payload is None:
            return None
        conspectus = payload.get("conspectus")
        if isinstance(conspectus, dict):
            return conspectus
        # Keys only: this payload carries an address and a door code.
        warn_once(
            "conspectus:missing",
            "Instabox returned a home delivery in a shape we did not expect: no "
            "'conspectus' in the envelope. The parcel is still read, but its "
            "fields may be mapped wrongly."
            "\n  keys=%s",
            sorted(payload),
        )
        return payload

    async def _async_get_json(
        self, url: str, *, not_found_status: int | None = None
    ) -> Any:
        """GET ``url`` and parse the body, or ``None`` for a semantic 404."""
        async with self._session.get(url) as response:
            if not_found_status is not None and response.status == not_found_status:
                return None
            if response.status == 429:
                header = response.headers.get("Retry-After")
                try:
                    retry_after = float(header) if header else None
                except ValueError:
                    # An HTTP-date, not seconds: the coordinator's own backoff applies.
                    retry_after = None
                raise InstaboxTrackingError(
                    "HTTP 429", status_code=429, retry_after=retry_after
                )
            if response.status != 200:
                raise InstaboxTrackingError(
                    f"HTTP {response.status}", status_code=response.status
                )
            try:
                # Consumer endpoints routinely serve JSON as text/plain.
                return await response.json(content_type=None)
            except ValueError as err:
                raise InstaboxTrackingError(f"unparseable body ({err})") from err

    def _unwrap(self, body: Any) -> dict[str, Any] | None:
        """Return the payload of a ``/v3/*`` envelope, or ``None`` if unknown."""
        if not isinstance(body, dict):
            raise InstaboxTrackingError("unexpected body (not a JSON object)")

        error = body.get("errorCode")
        if error == ERROR_ORDER_NOT_FOUND:
            return None
        if error:
            raise InstaboxTrackingError(str(error))
        if body.get("status") == "FAILED":
            raise InstaboxTrackingError(str(body.get("errorMsg") or "FAILED"))

        payload = body.get("payload")
        if not isinstance(payload, dict):
            # The tracking code is not logged: it is the only key this route has.
            warn_once(
                "envelope:hollow",
                "Instabox answered a lookup with a success envelope but no "
                "payload. The parcel is shown as pending."
                "\n  keys=%s",
                sorted(body),
            )
            return None
        return payload
