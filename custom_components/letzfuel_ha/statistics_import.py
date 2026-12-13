"""Backfill each price sensor's long-term statistics from the provider history.

Luxembourg's source publishes prices back to 2017. Importing that
history into the recorder means each ``sensor.*_price`` entity's own history
graph (and the ``statistics`` / ``trend`` helpers built on it) shows data from
before the integration was installed, instead of starting empty.

This uses ``async_import_statistics`` against the real entity ids, so the
back-history merges into the same series the recorder keeps going forward.
The hours the recorder still has to compile are left to it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN, UNIT_EUR_PER_LITER
from .coordinator import LuxFuelCoordinator
from .models import PricePoint
from .providers.base import ProviderError

_LOGGER = logging.getLogger(__name__)

_RECORDER_SOURCE = "recorder"


async def async_import_history_statistics(
    hass: HomeAssistant,
    coordinator: LuxFuelCoordinator,
    months: int,
) -> None:
    """Best-effort backfill of price-sensor statistics (never raises)."""
    if "recorder" not in hass.config.components:
        _LOGGER.debug("Recorder not enabled; skipping history import")
        return
    if coordinator.source_failing_since is not None:
        # The provider failed or was outdated at the last refresh, so its
        # history may stop before the prices in force: filled up to
        # yesterday, its old prices would overwrite the statistics of the days
        # since. (A failed refresh can't tell whether the provider is
        # outdated.) The import runs again on the next start.
        newest = coordinator.provider_outdated_newest
        _LOGGER.warning(
            "Price history not imported, %s %s",
            coordinator.provider.name,
            f"is outdated: its newest prices are from {newest.isoformat()}"
            if newest is not None
            else "can't be used at the moment",
        )
        return
    try:
        await _async_import(hass, coordinator, months)
    except ProviderError as err:
        # The source is down (or its page changed); the coordinator already
        # reports that. The import runs again on the next start.
        _LOGGER.warning(
            "Price history not imported, %s: %s", coordinator.provider.name, err
        )
    except Exception:
        _LOGGER.exception("Historical statistics import failed")


async def _async_import(
    hass: HomeAssistant,
    coordinator: LuxFuelCoordinator,
    months: int,
) -> None:
    """Import daily mean/min/max price statistics for each tracked fuel."""
    # Imported here so the integration loads even when the recorder is absent
    # (e.g. minimal test setups).
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.models import (
        StatisticMeanType,
        StatisticMetaData,
    )
    from homeassistant.components.recorder.statistics import async_import_statistics

    entity_registry = er.async_get(hass)
    since = dt_util.now().date() - timedelta(days=max(months, 1) * 31)
    history = await coordinator.provider.async_get_history(since)
    today = dt_util.now().date()
    # Today's hours are left to the recorder: it compiles each hour once it has
    # ended, and a row imported for that hour first makes the whole compile
    # fail, for every sensor.
    until = today - timedelta(days=1)

    # Every fuel is read before anything is written: if the recorder can't be
    # read, nothing is imported, and the import runs again at the next start.
    imports: list[tuple[str, list[Any]]] = []
    for fuel in coordinator.tracked_fuels:
        unique_id = f"{coordinator.config_entry.entry_id}_{fuel.value}_price"
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        if entity_id is None:
            continue

        points = sorted(
            (p for p in history if p.fuel == fuel and p.effective_date <= today),
            key=lambda p: p.effective_date,
        )
        if len(points) < 2:
            continue

        rows = await get_instance(hass).async_add_executor_job(
            _statistics_rows,
            hass,
            entity_id,
            points,
            since,
            until,
            coordinator.use_incl_vat,
        )
        if rows:
            imports.append((entity_id, rows))

    for entity_id, rows in imports:
        metadata = StatisticMetaData(
            has_sum=False,
            mean_type=StatisticMeanType.ARITHMETIC,
            name=None,
            source=_RECORDER_SOURCE,
            statistic_id=entity_id,
            unit_class=None,
            unit_of_measurement=UNIT_EUR_PER_LITER,
        )
        async_import_statistics(hass, metadata, rows)
        _LOGGER.debug("Imported %d statistics points for %s", len(rows), entity_id)


def _statistics_rows(
    hass: HomeAssistant,
    statistic_id: str,
    points: list[PricePoint],
    since: date,
    until: date,
    use_incl_vat: bool,
) -> list[Any]:
    """The rows to import for ``statistic_id`` (see _daily_statistics).

    Runs in the recorder's executor, as it reads the hours the recorder holds.
    """
    from homeassistant.components.recorder.models import StatisticData
    from homeassistant.components.recorder.statistics import (
        get_last_statistics,
        statistics_during_period,
    )

    recorded = statistics_during_period(
        hass,
        dt_util.start_of_local_day(since),
        dt_util.start_of_local_day(until + timedelta(days=1)),
        {statistic_id},
        "hour",
        None,
        {"mean", "min", "max"},
    ).get(statistic_id, [])
    if not recorded:
        # Nothing in the window: a fresh install, or Home Assistant was off for
        # longer than the window and the recorder still has to catch up on its
        # last days. The newest hour it holds tells them apart.
        recorded = get_last_statistics(
            hass, 1, statistic_id, False, {"mean", "min", "max"}
        ).get(statistic_id, [])
    return _daily_statistics(
        StatisticData,
        points,
        since,
        until,
        use_incl_vat=use_incl_vat,
        recorded=recorded,
    )


def _daily_statistics(
    statistic_data_cls: type,
    points: list[PricePoint],
    since: date,
    until: date,
    *,
    use_incl_vat: bool = True,
    recorded: Iterable[Mapping[str, Any]] = (),
) -> list[Any]:
    """Forward-fill the change points into one statistics row per day.

    The prices follow the price display setting, so the imported history lines
    up with the values the sensor records from now on.

    ``recorded`` are the hourly rows the recorder holds from ``since`` to
    ``until``, or its newest row if it holds none there. The hours after the
    newest one may still have to be compiled: after Home Assistant was off, the
    recorder catches up only once Home Assistant has started. A row imported
    for one of them first makes that whole compile fail, so those days are left
    to the recorder and imported at a later start. With no recorded hour at all
    (a fresh install), every day is imported.
    """
    tz = dt_util.get_default_time_zone()
    newest_recorded = max(
        (dt_util.utc_from_timestamp(row["start"]) for row in recorded), default=None
    )
    rows: list[Any] = []
    idx = 0
    current_price: float | None = None
    day = max(since, points[0].effective_date)

    while day <= until:
        while idx < len(points) and points[idx].effective_date <= day:
            point = points[idx]
            current_price = float(
                point.price_incl_vat if use_incl_vat else point.price_excl_vat
            )
            idx += 1
        start = dt_util.start_of_local_day(day).astimezone(tz)
        if current_price is not None and (
            newest_recorded is None or start <= newest_recorded
        ):
            rows.append(
                statistic_data_cls(
                    start=start,
                    mean=current_price,
                    min=current_price,
                    max=current_price,
                )
            )
        day += timedelta(days=1)
    return rows
