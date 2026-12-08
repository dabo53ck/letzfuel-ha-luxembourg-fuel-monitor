"""guichet.lu: the government portal's page of the current maximum prices.

Source: https://guichet.public.lu/fr/citoyens/outils/prix-prod-petrol.html

The page shows a single price set (excl. VAT, incl. VAT and the difference to
the previous set) and the day it applies from ("Prix applicables à partir du
08 décembre 2026"). It is updated around noon the day before, so the set can be
tomorrow's. The coordinator asks it while the configured provider fails or is
outdated, and once a day to check that the provider is up to date; it is not a
selectable provider.

The "Différence" column compares each price with the set before ("/" when it
didn't change). While the page already shows tomorrow's set, that gives the
prices in force today.

The tables carry no ids or classes, so rows are found by their French labels.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from aiohttp import ClientError, ClientSession, ClientTimeout
from homeassistant.util import dt as dt_util

from ..const import USER_AGENT, VAT_DIVISOR
from ..models import FuelType, PricePoint
from .base import FuelProvider, ProviderConnectionError, ProviderParseError
from .petrol_lu import _parse_decimal

if TYPE_CHECKING:
    from bs4 import BeautifulSoup

GUICHET_URL = "https://guichet.public.lu/fr/citoyens/outils/prix-prod-petrol.html"
_REQUEST_TIMEOUT = 30
_CACHE_TTL = 300  # seconds

# Row label (accents removed, lower case) -> fuel. "gasoil chauffage" and the
# industrial gas oil rows start differently and are skipped.
_ROW_LABELS: tuple[tuple[str, FuelType], ...] = (
    ("essence 95", FuelType.SP95),
    ("essence 98", FuelType.SP98),
    ("gasoil diesel", FuelType.DIESEL),
)
_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "janvier fevrier mars avril mai juin juillet aout septembre "
            "octobre novembre decembre"
        ).split(),
        start=1,
    )
}
_DATE_RE = re.compile(
    r"applicables? a partir du\s+(\d{1,2})(?:er)?\s+([a-z]+)\s+(\d{4})"
)
# The page rounds incl. VAT to 3 decimals; excl. VAT has 4.
_VAT_TOLERANCE = Decimal("0.002")
# A signed amount such as "-0,059", "+0,035" or "0,035" (also with the minus
# sign U+2212 or a dash U+2013).
_DIFFERENCE_RE = re.compile(r"([+\-\u2212\u2013]?)\s*(\d+(?:[.,]\d+)?)")


@dataclass(frozen=True)
class GuichetSet:
    """The price set on the page and what it can tell about the set before."""

    #: The day the prices apply from (today, an earlier day, or tomorrow).
    day: date
    points: list[PricePoint]
    #: Price incl. VAT per fuel in the set before, from the "Différence"
    #: column. A fuel is missing when its difference can't be read.
    previous: dict[FuelType, Decimal] = field(default_factory=dict)


class GuichetLuProvider(FuelProvider):
    """Reader for the guichet.lu maximum price page."""

    key = "guichet_lu"
    name = "guichet.lu"
    source_url = GUICHET_URL
    attribution = "Maximum prices published on guichet.lu"

    def __init__(self, session: ClientSession) -> None:
        """Store the shared aiohttp session."""
        self._session = session
        self._cache: GuichetSet | None = None
        self._cache_at: float = 0.0
        self._lock = asyncio.Lock()

    async def async_get_set(self) -> GuichetSet:
        """The price set on the page (cached for a few minutes).

        Prices are published the day before they apply, so a set dated
        further ahead is a mistake on the page and counts as unreadable.
        """
        async with self._lock:
            now = asyncio.get_running_loop().time()
            if self._cache is None or now - self._cache_at > _CACHE_TTL:
                self._cache = _parse_set(await self._async_fetch())
                self._cache_at = now
            found = self._cache
        if found.day > dt_util.now().date() + timedelta(days=1):
            raise ProviderParseError(
                f"guichet.lu: the prices apply from {found.day.isoformat()}, "
                "more than a day ahead"
            )
        return found

    async def async_get_history(self, since: date | None = None) -> list[PricePoint]:
        """The one price set on the page (cached for a few minutes)."""
        points = (await self.async_get_set()).points
        if since is not None:
            return [p for p in points if p.effective_date >= since]
        return list(points)

    async def _async_fetch(self) -> str:
        """GET the price page."""
        try:
            async with self._session.get(
                GUICHET_URL,
                headers={"User-Agent": USER_AGENT},
                timeout=ClientTimeout(total=_REQUEST_TIMEOUT),
            ) as response:
                if response.status != 200:
                    raise ProviderConnectionError(
                        f"guichet.lu returned HTTP {response.status}"
                    )
                return await response.text()
        except (ClientError, TimeoutError) as err:
            raise ProviderConnectionError(f"Could not reach guichet.lu: {err}") from err


def _plain(text: str) -> str:
    """Lower case, accents removed, whitespace collapsed."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.lower().split())


def _parse_prices(html: str) -> list[PricePoint]:
    """Read the three road fuels and their date; all of it or nothing."""
    return _parse_set(html).points


def _parse_set(html: str) -> GuichetSet:
    """The prices as in ``_parse_prices``, plus the set before where readable."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    day = _parse_effective_date(soup)

    points: dict[FuelType, PricePoint] = {}
    previous: dict[FuelType, Decimal] = {}
    for row in soup.find_all("tr"):
        label_cell = row.find("th")
        if label_cell is None:
            continue
        label = _plain(label_cell.get_text(" ", strip=True))
        fuel = next((f for prefix, f in _ROW_LABELS if label.startswith(prefix)), None)
        if fuel is None or fuel in points:
            continue
        cells = [td.get_text(strip=True) for td in row.find_all("td")]
        excl = _parse_decimal(cells[0]) if len(cells) > 1 else None
        incl = _parse_decimal(cells[1]) if len(cells) > 1 else None
        if excl is None or incl is None:
            raise ProviderParseError(f"guichet.lu: no price in the {fuel} row")
        if abs(excl * VAT_DIVISOR - incl) > _VAT_TOLERANCE:
            raise ProviderParseError(
                f"guichet.lu: {fuel} {excl} excl. VAT doesn't match {incl} incl. VAT"
            )
        points[fuel] = PricePoint(
            effective_date=day, fuel=fuel, price_incl_vat=incl, price_excl_vat=excl
        )
        difference = _parse_difference(cells[2]) if len(cells) > 2 else None
        if difference is not None and incl - difference > 0:
            previous[fuel] = incl - difference

    missing = [f.value for f in FuelType if f not in points]
    if missing:
        raise ProviderParseError(f"guichet.lu: no row for {', '.join(missing)}")
    return GuichetSet(
        day=day,
        points=sorted(points.values(), key=lambda p: p.fuel.value),
        previous=previous,
    )


def _parse_difference(text: str) -> Decimal | None:
    """The change to the set before: 0 for "/", None if it can't be read."""
    text = text.strip()
    if text == "/":
        return Decimal(0)
    match = _DIFFERENCE_RE.fullmatch(text)
    if match is None:
        return None
    sign, digits = match.groups()
    value = Decimal(digits.replace(",", "."))
    return value if sign in ("", "+") else -value


def _parse_effective_date(soup: BeautifulSoup) -> date:
    """The day the prices apply from."""
    match = _DATE_RE.search(_plain(soup.get_text(" ")))
    if match is None:
        raise ProviderParseError(
            "guichet.lu: the date the prices apply from is missing"
        )
    day, month_name, year = match.groups()
    month = _MONTHS.get(month_name)
    if month is None:
        raise ProviderParseError(f"guichet.lu: unknown month {month_name!r}")
    try:
        return date(int(year), month, int(day))
    except ValueError as err:
        raise ProviderParseError(f"guichet.lu: invalid date ({err})") from err
