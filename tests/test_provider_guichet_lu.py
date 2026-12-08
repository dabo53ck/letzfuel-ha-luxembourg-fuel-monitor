"""Tests for the guichet.lu provider, the stand-in while petrol.lu is down."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from custom_components.letzfuel_ha.models import FuelType, PricePoint
from custom_components.letzfuel_ha.providers.base import (
    ProviderConnectionError,
    ProviderParseError,
)
from custom_components.letzfuel_ha.providers.guichet_lu import (
    GUICHET_URL,
    GuichetLuProvider,
    _parse_prices,
    _parse_set,
)

from .ha_testing import AiohttpClientMocker
from .helpers import build_guichet_html

SAMPLE = (Path(__file__).parent / "fixtures" / "guichet_lu_sample.html").read_text(
    encoding="utf-8"
)
D = Decimal


def test_parse_sample_page() -> None:
    """The three road fuels, with the date they apply from."""
    points = {p.fuel: p for p in _parse_prices(SAMPLE)}

    assert set(points) == set(FuelType)
    day = date(2026, 12, 8)
    assert points[FuelType.DIESEL] == PricePoint(
        day, FuelType.DIESEL, D("1.772"), D("1.5145")
    )
    assert points[FuelType.SP95] == PricePoint(
        day, FuelType.SP95, D("1.604"), D("1.3709")
    )
    assert points[FuelType.SP98] == PricePoint(
        day, FuelType.SP98, D("1.698"), D("1.4513")
    )


def test_heating_oil_rows_are_not_read_as_diesel() -> None:
    """'Gasoil chauffage' and the industrial gas oil rows are other products."""
    diesel = [p for p in _parse_prices(SAMPLE) if p.fuel is FuelType.DIESEL]
    assert [p.price_incl_vat for p in diesel] == [D("1.772")]


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("08 décembre 2026", date(2026, 12, 8)),
        ("1er février 2027", date(2027, 2, 1)),
        ("15 aout 2027", date(2027, 8, 15)),
        ("3 Mars 2027", date(2027, 3, 3)),
    ],
)
def test_date_spellings(phrase: str, expected: date) -> None:
    html = SAMPLE.replace("08 décembre 2026", phrase)
    assert {p.effective_date for p in _parse_prices(html)} == {expected}


@pytest.mark.parametrize(
    ("broken", "why"),
    [
        (SAMPLE.replace("Prix applicables", "Prix valables"), "no date"),
        (SAMPLE.replace("08 décembre 2026", "08 brumaire 2026"), "unknown month"),
        (SAMPLE.replace("Gasoil diesel", "Gasoil routier"), "diesel row missing"),
        (SAMPLE.replace("<td>1,604</td>", "<td>/</td>"), "SP95 price missing"),
        (
            SAMPLE.replace("<td>1,772</td>", "<td>2,772</td>"),
            "excl. and incl. disagree",
        ),
        ("<html><body><p>Maintenance</p></body></html>", "no table"),
    ],
)
def test_unreadable_page_raises(broken: str, why: str) -> None:
    with pytest.raises(ProviderParseError):
        _parse_prices(broken)


def test_helper_page_parses() -> None:
    """The page the coordinator tests use reads like the real one."""
    html = build_guichet_html(
        date(2026, 12, 8),
        {
            FuelType.DIESEL: D("1.772"),
            FuelType.SP95: D("1.604"),
            FuelType.SP98: D("1.698"),
        },
    )
    points = {p.fuel: p for p in _parse_prices(html)}
    assert points[FuelType.DIESEL].price_incl_vat == D("1.772")
    assert points[FuelType.DIESEL].price_excl_vat == D("1.5145")


def test_previous_set_from_the_difference_column() -> None:
    """The set before this one: the price minus the difference, "/" if unchanged."""
    found = _parse_set(SAMPLE)

    assert found.day == date(2026, 12, 8)
    assert found.previous == {
        FuelType.DIESEL: D("1.831"),
        FuelType.SP95: D("1.604"),
        FuelType.SP98: D("1.698"),
    }


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("/", D("1.772")),
        ("-0,059", D("1.831")),
        ("\u22120,059", D("1.831")),
        ("+0,035", D("1.737")),
        ("0,035", D("1.737")),
        ("", None),
        ("n.c.", None),
    ],
)
def test_difference_spellings(cell: str, expected: Decimal | None) -> None:
    """An unreadable difference only leaves that fuel's previous price out."""
    html = SAMPLE.replace("<td>-0,059</td>", f"<td>{cell}</td>", 1)

    found = _parse_set(html)

    assert found.previous.get(FuelType.DIESEL) == expected
    assert len(found.points) == 3


def test_page_without_difference_column() -> None:
    """Prices without a "Différence" column still read; nothing is known before."""
    prices = {
        FuelType.DIESEL: D("1.772"),
        FuelType.SP95: D("1.604"),
        FuelType.SP98: D("1.698"),
    }
    html = build_guichet_html(date(2026, 12, 8), prices)
    html = html.replace("<td></td></tr>", "</tr>")

    found = _parse_set(html)

    assert {p.fuel: p.price_incl_vat for p in found.points} == prices
    assert found.previous == {}


def test_helper_page_with_previous_set() -> None:
    """The coordinator tests' page carries the set before it like the real one."""
    html = build_guichet_html(
        date(2026, 12, 9),
        {
            FuelType.DIESEL: D("1.772"),
            FuelType.SP95: D("1.604"),
            FuelType.SP98: D("1.698"),
        },
        {FuelType.DIESEL: D("1.831"), FuelType.SP95: D("1.604")},
    )

    assert _parse_set(html).previous == {
        FuelType.DIESEL: D("1.831"),
        FuelType.SP95: D("1.604"),
    }


async def test_fetch_and_short_cache(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(GUICHET_URL, text=SAMPLE)
    provider = GuichetLuProvider(async_get_clientsession(hass))

    first = await provider.async_get_history()
    second = await provider.async_get_history(since=date(2026, 12, 9))

    assert len(first) == 3
    assert second == []
    assert aioclient_mock.call_count == 1


async def test_http_error_raises_connection_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(GUICHET_URL, status=503)
    provider = GuichetLuProvider(async_get_clientsession(hass))

    with pytest.raises(ProviderConnectionError):
        await provider.async_get_history()


async def test_set_dated_more_than_a_day_ahead_is_unreadable(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Prices are published the day before, so a later date is a mistake."""
    today = dt_util.now().date()
    prices = {
        FuelType.DIESEL: D("1.750"),
        FuelType.SP95: D("1.590"),
        FuelType.SP98: D("1.680"),
    }
    aioclient_mock.get(
        GUICHET_URL, text=build_guichet_html(today + timedelta(days=1), prices)
    )
    provider = GuichetLuProvider(async_get_clientsession(hass))
    assert (await provider.async_get_set()).day == today + timedelta(days=1)

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        GUICHET_URL, text=build_guichet_html(today + timedelta(days=10), prices)
    )
    provider = GuichetLuProvider(async_get_clientsession(hass))
    with pytest.raises(ProviderParseError, match="more than a day ahead"):
        await provider.async_get_set()
