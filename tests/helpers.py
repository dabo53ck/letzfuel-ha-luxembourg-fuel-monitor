"""Shared test helpers."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from custom_components.letzfuel_ha.models import FuelType


def lu_midnight(day: date) -> str:
    """Midnight of ``day`` in Luxembourg, with that day's UTC offset (CET/CEST)."""
    return datetime.combine(day, time(0), ZoneInfo("Europe/Luxembourg")).isoformat()


_COLUMNS = (FuelType.SP98, FuelType.SP95, FuelType.DIESEL)

PriceMap = dict[FuelType, tuple[Decimal | None, Decimal | None]]


def _fmt(value: Decimal | None) -> str:
    return "-" if value is None else f"{value}"


def build_petrol_lu_html(entries: list[tuple[date, PriceMap]]) -> str:
    """Render a petrol.lu-shaped price table.

    ``entries`` is ``[(effective_date, {fuel: (incl_vat, excl_vat)}), ...]``.
    """
    header = (
        "<tr><th>Date</th><th>Super 98 oct.</th><th>Super 95 oct.</th>"
        "<th>Diesel</th><th>Gasoil chauffage</th><th>Gasoil chauff. BTS</th>"
        "<th>TVA</th></tr>"
    )
    rows = [header]
    for day, prices in entries:
        d = day.strftime("%d/%m/%Y")
        incl = "".join(
            f"<td>{_fmt(prices.get(f, (None, None))[0])}</td>" for f in _COLUMNS
        )
        excl = "".join(
            f"<td>{_fmt(prices.get(f, (None, None))[1])}</td>" for f in _COLUMNS
        )
        rows.append(f"<tr><td>{d}</td>{incl}<td>-</td><td>1.355</td><td>TVAC</td></tr>")
        rows.append(f"<tr><td>{d}</td>{excl}<td>-</td><td>1.100</td><td>HTVA</td></tr>")
    return f"<html><body><h1>Official prices</h1><table>{''.join(rows)}</table></body></html>"


def sheet_json(rows: list[tuple[date, dict[FuelType, str]]]) -> dict:
    """Render a live-sheet-shaped payload.

    ``rows`` is ``[(effective_date, {fuel: "2.095"}), ...]``; missing fuels are
    blank cells, like in the real sheet.
    """
    header = ["Date", "Essence 95", "Essence 98", "Diesel", "46289"]
    order = (FuelType.SP95, FuelType.SP98, FuelType.DIESEL)
    table = [header, ["", "", "", "", ""]]
    for day, prices in rows:
        cells = [f"{prices[f]} €" if f in prices else "" for f in order]
        table.append([day.strftime("%d.%m.%Y"), *cells, ""])
    return {"data": [table], "sheetNames": ["Sheet1"], "refreshed": "2026-09-25"}


_GUICHET_LABELS = {
    FuelType.SP95: "Essence 95 Oct. (euros/l)",
    FuelType.SP98: "Essence 98 Oct. (euros/l)",
    FuelType.DIESEL: "Gasoil diesel (euros/l)",
}
_FR_MONTHS = (
    "janvier février mars avril mai juin juillet août septembre octobre "
    "novembre décembre"
).split()


def _difference(price: Decimal, before: Decimal | None) -> str:
    """The "Différence" cell: "/" if unchanged, else a signed value."""
    if before is None:
        return ""
    if price == before:
        return "/"
    return f"{price - before:+}".replace(".", ",")


def build_guichet_html(
    day: date,
    prices: dict[FuelType, Decimal],
    previous: dict[FuelType, Decimal] | None = None,
) -> str:
    """Render a guichet.lu-shaped page with one price set valid from ``day``.

    ``prices`` holds the price incl. VAT per fuel; the excl. VAT column is
    worked out from it, as on the real page. ``previous`` is the set before
    it, for the "Différence" column; without it the column is left blank.
    """
    rows = "".join(
        f'<tr><th scope="row">{_GUICHET_LABELS[fuel]}</th>'
        f"<td>{str((price / Decimal('1.17')).quantize(Decimal('0.0001'))).replace('.', ',')}</td>"
        f"<td>{str(price).replace('.', ',')}</td>"
        f"<td>{_difference(price, (previous or {}).get(fuel))}</td></tr>"
        for fuel, price in prices.items()
    )
    heating = (
        '<tr><th colspan="2">Gasoil chauffage 10 ppm S (euros/l)</th>'
        "<td>1,0947</td><td>1,248</td><td>-0,067</td></tr>"
    )
    when = f"{day.day:02d} {_FR_MONTHS[day.month - 1]} {day.year}"
    return (
        "<html><body><table><caption>Prix des carburants</caption>"
        f"<tbody>{rows}</tbody></table>"
        f"<table><tbody>{heating}</tbody></table>"
        f"<p>Prix applicables à partir du <strong>{when}</strong></p>"
        "</body></html>"
    )
