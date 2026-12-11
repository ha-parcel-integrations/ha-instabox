"""Tests for the keyless tracking-route client."""

import logging

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.instabox.tracking.api import (
    InstaboxTrackingClient,
    InstaboxTrackingError,
)
from tests.payloads import (
    ACTIVE_CODE,
    META_BOX,
    META_DELIVERY,
    box_sample,
    box_url,
    delivery_sample,
    envelope,
    meta_url,
    not_found,
    order_url,
)

CODE = ACTIVE_CODE


@pytest.fixture
async def client(hass, aioclient_mock):
    return InstaboxTrackingClient(async_get_clientsession(hass))


def _urls(aioclient_mock) -> list[str]:
    return [str(call[1]) for call in aioclient_mock.mock_calls]


async def test_box_order_is_routed_to_the_box_endpoint(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=envelope(META_BOX))
    aioclient_mock.get(box_url(CODE), json=box_sample(CODE))

    parcel = await client.async_get_parcel(CODE)

    assert parcel["token"] == CODE
    assert parcel["meta"] == META_BOX
    assert _urls(aioclient_mock) == [meta_url(CODE), box_url(CODE)]


async def test_meta_is_cached_and_forgotten(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=envelope(META_BOX))
    aioclient_mock.get(box_url(CODE), json=box_sample(CODE))

    await client.async_get_parcel(CODE)
    await client.async_get_parcel(CODE)
    assert _urls(aioclient_mock).count(meta_url(CODE)) == 1

    client.forget(CODE)
    await client.async_get_parcel(CODE)
    assert _urls(aioclient_mock).count(meta_url(CODE)) == 2


async def test_delivery_order_reads_the_conspectus(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=envelope(META_DELIVERY))
    aioclient_mock.get(
        order_url(CODE), json=envelope({"conspectus": delivery_sample(CODE)})
    )

    parcel = await client.async_get_parcel(CODE)

    assert parcel["status"]["state"] == "OnRouteDelivery"
    assert parcel["meta"]["type"] == "DELIVERY"


async def test_delivery_without_conspectus_warns_and_reads_the_payload(
    client, aioclient_mock, caplog
):
    aioclient_mock.get(meta_url(CODE), json=envelope(META_DELIVERY))
    aioclient_mock.get(order_url(CODE), json=envelope({"token": CODE}))

    with caplog.at_level(logging.WARNING):
        parcel = await client.async_get_parcel(CODE)

    assert parcel["token"] == CODE
    assert "no 'conspectus'" in caplog.text


async def test_unknown_code_is_none(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=not_found())
    aioclient_mock.get(box_url(CODE), status=404)
    assert await client.async_get_parcel(CODE) is None


@pytest.mark.parametrize("status", [400, 403, 410])
async def test_unknown_code_refused_by_the_locker_route_stays_pending(
    client, aioclient_mock, status
):
    aioclient_mock.get(meta_url(CODE), json=not_found())
    aioclient_mock.get(box_url(CODE), status=status)
    assert await client.async_get_parcel(CODE) is None


@pytest.mark.parametrize("status", [429, 500])
async def test_unknown_code_still_raises_on_a_locker_route_outage(
    client, aioclient_mock, status
):
    aioclient_mock.get(meta_url(CODE), json=not_found())
    aioclient_mock.get(box_url(CODE), status=status)
    with pytest.raises(InstaboxTrackingError):
        await client.async_get_parcel(CODE)


async def test_a_locker_order_the_router_does_not_know_is_read_directly(
    client, aioclient_mock, caplog
):
    sample = box_sample(status="PickedUp")
    aioclient_mock.get(meta_url(CODE), json=not_found())
    aioclient_mock.get(box_url(CODE), json=sample)
    with caplog.at_level(logging.WARNING):
        first = await client.async_get_parcel(CODE)
        second = await client.async_get_parcel(CODE)

    assert first == second == sample
    # The router is asked once; later polls go straight to the locker route.
    assert [str(call[1]) for call in aioclient_mock.mock_calls].count(
        meta_url(CODE)
    ) == 1
    assert "did not route this order" not in caplog.text

    client.forget(CODE)
    await client.async_get_parcel(CODE)
    assert [str(call[1]) for call in aioclient_mock.mock_calls].count(
        meta_url(CODE)
    ) == 2


async def test_box_404_is_none(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=envelope(META_BOX))
    aioclient_mock.get(box_url(CODE), status=404)
    assert await client.async_get_parcel(CODE) is None


async def test_delivery_not_found_is_none(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=envelope(META_DELIVERY))
    aioclient_mock.get(order_url(CODE), json=not_found())
    assert await client.async_get_parcel(CODE) is None


async def test_unknown_order_type_tries_both_routes(client, aioclient_mock, caplog):
    aioclient_mock.get(meta_url(CODE), json=envelope({**META_BOX, "type": "DRONE"}))
    aioclient_mock.get(box_url(CODE), status=404)
    aioclient_mock.get(
        order_url(CODE), json=envelope({"conspectus": delivery_sample(CODE)})
    )

    with caplog.at_level(logging.WARNING):
        parcel = await client.async_get_parcel(CODE)

    assert parcel["meta"]["type"] == "DRONE"
    assert "meta.type=DRONE" in caplog.text


async def test_other_error_code_raises(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json={**not_found(), "errorCode": "BAD_REQUEST"})
    with pytest.raises(InstaboxTrackingError, match="BAD_REQUEST"):
        await client.async_get_parcel(CODE)


async def test_failed_envelope_without_code_raises(client, aioclient_mock):
    aioclient_mock.get(
        meta_url(CODE),
        json={"status": "FAILED", "payload": None, "errorCode": None, "errorMsg": None},
    )
    with pytest.raises(InstaboxTrackingError, match="FAILED"):
        await client.async_get_parcel(CODE)


async def test_hollow_envelope_is_pending(client, aioclient_mock, caplog):
    aioclient_mock.get(meta_url(CODE), json=envelope(None))
    aioclient_mock.get(box_url(CODE), status=404)
    with caplog.at_level(logging.WARNING):
        assert await client.async_get_parcel(CODE) is None
    assert "no payload" in caplog.text


async def test_non_object_bodies_raise(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), json=["x"])
    with pytest.raises(InstaboxTrackingError):
        await client.async_get_parcel(CODE)

    aioclient_mock.clear_requests()
    aioclient_mock.get(meta_url(CODE), json=envelope(META_BOX))
    aioclient_mock.get(box_url(CODE), json=["x"])
    with pytest.raises(InstaboxTrackingError):
        await client.async_get_parcel(CODE)


async def test_unparseable_body_raises(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), text="<html>")
    with pytest.raises(InstaboxTrackingError, match="unparseable"):
        await client.async_get_parcel(CODE)


async def test_http_error_raises_with_status(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), status=503)
    with pytest.raises(InstaboxTrackingError) as err:
        await client.async_get_parcel(CODE)
    assert err.value.status_code == 503


@pytest.mark.parametrize(
    ("header", "expected"), [("30", 30.0), ("soon", None), (None, None)]
)
async def test_429_carries_retry_after(client, aioclient_mock, header, expected):
    aioclient_mock.get(
        meta_url(CODE),
        status=429,
        headers={"Retry-After": header} if header else None,
    )
    with pytest.raises(InstaboxTrackingError) as err:
        await client.async_get_parcel(CODE)
    assert err.value.status_code == 429
    assert err.value.retry_after == expected


async def test_network_error_propagates(client, aioclient_mock):
    aioclient_mock.get(meta_url(CODE), exc=aiohttp.ClientError("boom"))
    with pytest.raises(aiohttp.ClientError):
        await client.async_get_parcel(CODE)
