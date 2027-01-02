"""Tests for the long-term statistics backfill."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from sqlalchemy.exc import SQLAlchemyError

from custom_components.letzfuel_ha.const import (
    OPT_HISTORY_IMPORT_ENABLED,
    OPT_HISTORY_IMPORT_MONTHS,
)
from custom_components.letzfuel_ha.models import FuelType, PricePoint
from custom_components.letzfuel_ha.statistics_import import (
    _daily_statistics,
    async_import_history_statistics,
)

from .ha_testing import async_wait_recording_done, do_adhoc_statistics

_TARGET = "homeassistant.components.recorder.statistics.async_import_statistics"
_READ = "homeassistant.components.recorder.statistics.statistics_during_period"
_DIESEL = "sensor.letzfuel_ha_diesel_price"
_DIESEL_CHANGE = "sensor.letzfuel_ha_diesel_change"
_BLOCKED = "Blocked attempt to insert duplicated statistic rows"


# A test that lets the recorder compile hours sets the time with ``freeze_time``,
# so before the recorder starts. Moving the clock back after that start made the
# result depend on the real time of day.


@pytest.fixture
def mock_recorder_before_hass(async_setup_recorder_instance: Any) -> None:
    """Prepare the recorder's test database before hass, for ``recorder_mock``."""


def _point(day: date, price: str) -> PricePoint:
    return PricePoint(day, FuelType.DIESEL, Decimal(price), Decimal(price))


def _hours(day: date) -> list[datetime]:
    """The starts (UTC) of the hours of the local ``day``: 23 to 25 of them."""
    hour = dt_util.as_utc(dt_util.start_of_local_day(day))
    end = dt_util.as_utc(dt_util.start_of_local_day(day + timedelta(days=1)))
    hours = []
    while hour < end:
        hours.append(hour)
        hour += timedelta(hours=1)
    return hours


def _recorded(
    start: datetime, mean: float, low: float | None = None, high: float | None = None
) -> dict[str, Any]:
    """An hourly row as the recorder returns it (statistics_during_period)."""
    return {
        "start": start.timestamp(),
        "end": (start + timedelta(hours=1)).timestamp(),
        "mean": mean,
        "min": mean if low is None else low,
        "max": mean if high is None else high,
    }


def _record_hours(
    hass: HomeAssistant, statistic_id: str, hours: dict[datetime, float]
) -> None:
    """Write hourly rows the way the recorder compiles them from the states."""
    metadata = StatisticMetaData(
        has_sum=False,
        mean_type=StatisticMeanType.ARITHMETIC,
        name=None,
        source="recorder",
        statistic_id=statistic_id,
        unit_class=None,
        unit_of_measurement="€/L",
    )
    async_import_statistics(
        hass,
        metadata,
        [StatisticData(start=s, mean=v, min=v, max=v) for s, v in hours.items()],
    )


async def _compile_hour(hass: HomeAssistant, start: datetime) -> None:
    """Let the recorder compile the hour from ``start``, as it does at its end."""
    for minute in range(0, 60, 5):
        do_adhoc_statistics(
            hass, start=dt_util.as_utc(start + timedelta(minutes=minute))
        )
        await async_wait_recording_done(hass)


async def _hourly(
    hass: HomeAssistant, recorder: Any, statistic_id: str, day: date
) -> dict[datetime, tuple[float | None, float | None, float | None]]:
    """The hourly mean, min and max the recorder holds for ``statistic_id``.

    Rounded: the recorder averages floats, so depending on the time of day a
    mean is off in the last digit (1.8649999999999998 for 1.865).
    """

    def _rounded(value: float | None) -> float | None:
        return None if value is None else round(value, 6)

    stats = await recorder.async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.start_of_local_day(day),
        dt_util.start_of_local_day(day + timedelta(days=1)),
        {statistic_id},
        "hour",
        None,
        {"mean", "min", "max"},
    )
    return {
        dt_util.utc_from_timestamp(row["start"]): (
            _rounded(row.get("mean")),
            _rounded(row.get("min")),
            _rounded(row.get("max")),
        )
        for row in stats.get(statistic_id, [])
    }


def test_daily_statistics_forward_fills() -> None:
    start = date(2026, 8, 1)
    points = [_point(date(2026, 8, 1), "1.80"), _point(date(2026, 8, 4), "1.86")]
    rows = _daily_statistics(dict, points, start, date(2026, 8, 5))

    # one row per day, price carried forward until the next change
    assert len(rows) == 5
    assert rows[0]["mean"] == 1.8
    assert rows[2]["mean"] == 1.8  # 2026-08-03, still the old price
    assert rows[3]["mean"] == 1.86  # 2026-08-04, change day
    assert all(r["start"].minute == 0 and r["start"].second == 0 for r in rows)


def test_daily_statistics_follow_price_display() -> None:
    start = date(2026, 8, 1)
    points = [PricePoint(start, FuelType.DIESEL, Decimal("1.80"), Decimal("1.50"))]

    incl = _daily_statistics(dict, points, start, start)
    excl = _daily_statistics(dict, points, start, start, use_incl_vat=False)

    assert incl[0]["mean"] == 1.8
    assert excl[0]["mean"] == 1.5


def test_daily_statistics_leave_midnights_to_the_recorder() -> None:
    """Midnights after the recorder's newest hour are left to it (#39).

    After Home Assistant was off over midnight, the recorder compiles the hours
    it missed at the next start; a row imported for one of them first makes
    that compile fail.
    """
    first = date(2026, 12, 1)
    points = [_point(first, "1.80"), _point(date(2026, 12, 3), "1.86")]
    newest = _hours(date(2026, 12, 2))[5]
    recorded = [_recorded(_hours(first)[3], 1.8), _recorded(newest, 1.8)]

    rows = _daily_statistics(dict, points, first, date(2026, 12, 4), recorded=recorded)

    assert [r["start"].date() for r in rows] == [first, date(2026, 12, 2)]
    # No recorded hours at all (a fresh install): every day is imported.
    assert len(_daily_statistics(dict, points, first, date(2026, 12, 4))) == 4


def test_daily_statistics_correct_wrong_hours() -> None:
    """Hours recorded with a wrong price get the day's official price (#38)."""
    day = date(2026, 12, 8)
    points = [
        _point(date(2026, 12, 4), "1.831"),
        _point(day, "1.772"),
        _point(date(2026, 12, 9), "1.772"),
    ]
    hours = _hours(day)
    recorded = [_recorded(hours[0], 1.772)]
    recorded += [_recorded(h, 1.831) for h in hours[1:13]]  # 01:00 to 12:00
    # The rest is right; float noise from the recorder's averaging is no change.
    recorded += [_recorded(h, 1.772 + 1e-12) for h in hours[13:]]

    rows = _daily_statistics(dict, points, day, day, recorded=recorded)

    # The midnight row is right as well, so it isn't written again.
    assert sorted(r["start"] for r in rows) == hours[1:13]
    assert {(r["mean"], r["min"], r["max"]) for r in rows} == {(1.772,) * 3}


def test_daily_statistics_correct_only_recorded_hours() -> None:
    """Only hours the recorder holds are corrected; none are added (#38)."""
    day = date(2026, 12, 8)
    points = [_point(date(2026, 12, 4), "1.831"), _point(day, "1.772")]
    hours = _hours(day)
    # Two hours with the old price, one without a value; Home Assistant was
    # off for the rest of the day.
    recorded = [
        _recorded(hours[0], 1.772),
        _recorded(hours[3], 1.831),
        _recorded(hours[5], 1.831),
        _recorded(hours[7], 1.772) | {"min": None},
    ]

    rows = _daily_statistics(dict, points, day, day, recorded=recorded)

    assert sorted(r["start"] for r in rows) == [hours[3], hours[5], hours[7]]
    assert {(r["mean"], r["min"], r["max"]) for r in rows} == {(1.772,) * 3}


def test_daily_statistics_change_hour_takes_new_price() -> None:
    """The first hour of a change day gets the new price, in one row (#38).

    The sensor shows the old price for a few minutes after midnight.
    """
    day = date(2026, 12, 8)
    points = [_point(date(2026, 12, 4), "1.831"), _point(day, "1.772")]
    recorded = [_recorded(_hours(day)[0], 1.7779, low=1.772, high=1.831)]

    rows = _daily_statistics(dict, points, day, day, recorded=recorded)

    assert len(rows) == 1
    assert rows[0]["start"] == _hours(day)[0]
    assert (rows[0]["mean"], rows[0]["min"], rows[0]["max"]) == (1.772,) * 3


def test_daily_statistics_leave_hours_past_the_newest_row() -> None:
    """Hours after the provider's newest row aren't corrected (#38).

    There the price is only carried forward, and the provider may have
    stopped updating.
    """
    newest = date(2026, 12, 8)
    later = newest + timedelta(days=2)
    points = [_point(date(2026, 12, 4), "1.831"), _point(newest, "1.772")]
    recorded = [_recorded(h, 1.748) for h in _hours(later)]

    rows = _daily_statistics(dict, points, newest, later, recorded=recorded)

    # The daily rows are written as before; the recorded hours aren't touched.
    assert [r["start"].date() for r in rows] == [
        newest,
        newest + timedelta(days=1),
        later,
    ]
    assert {r["mean"] for r in rows} == {1.772}


def test_daily_statistics_follow_a_switched_price_display() -> None:
    """After the price display is switched, the recorded hours follow (#38).

    Otherwise the hours recorded before would stay on the old basis while the
    daily rows move to the new one.
    """
    day = date(2026, 8, 1)
    points = [PricePoint(day, FuelType.DIESEL, Decimal("1.80"), Decimal("1.50"))]
    recorded = [_recorded(h, 1.8) for h in _hours(day)]

    # Unchanged display: the statistics are right and nothing is written.
    assert _daily_statistics(dict, points, day, day, recorded=recorded) == []

    rows = _daily_statistics(
        dict, points, day, day, use_incl_vat=False, recorded=recorded
    )

    assert sorted(dt_util.as_utc(r["start"]) for r in rows) == _hours(day)
    assert {r["mean"] for r in rows} == {1.5}


@pytest.mark.parametrize(
    ("day", "hours"),
    [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)],
    ids=["spring-forward", "fall-back"],
)
async def test_daily_statistics_correct_dst_days(
    hass: HomeAssistant, day: date, hours: int
) -> None:
    """Every hour of a 23- or 25-hour day gets that day's price (#38)."""
    await hass.config.async_set_time_zone("Europe/Luxembourg")
    after = day + timedelta(days=1)
    points = [_point(day, "1.700"), _point(after, "1.750")]
    # Recorded with the next day's price from the start of the day on.
    recorded = [_recorded(h, 1.75) for h in _hours(day) + _hours(after)]
    assert len(_hours(day)) == hours

    rows = _daily_statistics(dict, points, day, after, recorded=recorded)

    # Compared in UTC: the two local 02:00 of the fall-back night compare equal.
    assert sorted(dt_util.as_utc(r["start"]) for r in rows) == _hours(day)
    assert {r["mean"] for r in rows} == {1.7}


async def test_history_import_targets_real_sensors(
    recorder_mock: Any, hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """It imports statistics for each price sensor's actual entity_id."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    coordinator = config_entry.runtime_data

    with patch(_TARGET) as mock_import:
        await async_import_history_statistics(hass, coordinator, 12)

    assert mock_import.called
    metadatas = [call.args[1] for call in mock_import.call_args_list]
    stat_ids = {meta["statistic_id"] for meta in metadatas}

    assert "sensor.letzfuel_ha_diesel_price" in stat_ids
    for meta in metadatas:
        assert meta["source"] == "recorder"
        assert meta["statistic_id"].startswith("sensor.letzfuel_ha_")
        assert meta["unit_of_measurement"] == "€/L"
        assert meta["mean_type"] is not None
    # The days up to yesterday; today's hours are left to the recorder (#39).
    today = dt_util.start_of_local_day()
    for call in mock_import.call_args_list:
        starts = [row["start"] for row in call.args[2]]
        assert max(starts) == today - timedelta(days=1)

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_history_import_noop_without_recorder(
    hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """No recorder component -> silent skip, no exception, no call."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    with patch(_TARGET) as mock_import:
        await async_import_history_statistics(hass, config_entry.runtime_data, 12)

    assert not mock_import.called

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-10 08:30:00+00:00")  # 00:30 local
async def test_history_import_leaves_todays_hours_to_the_recorder(
    recorder_mock: Any,
    hass: HomeAssistant,
    mock_petrol_lu,
    config_entry,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A start shortly after midnight doesn't block the recorder's compile (#39).

    The recorder compiles the hour from 00:00 at about 01:00. A row imported
    for that hour before makes the whole compile fail, for every sensor.
    """
    midnight = dt_util.start_of_local_day()
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)

    await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    await async_wait_recording_done(hass)
    freezer.move_to(midnight + timedelta(hours=1, seconds=10))
    await _compile_hour(hass, midnight)

    assert _BLOCKED not in caplog.text
    hour = dt_util.as_utc(midnight)
    diesel = await _hourly(hass, recorder_mock, _DIESEL, midnight.date())
    assert diesel == {hour: (1.865, 1.865, 1.865)}
    # The compile covers all sensors, not only the one the import wrote for.
    change = await _hourly(hass, recorder_mock, _DIESEL_CHANGE, midnight.date())
    assert list(change) == [hour]

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-10 06:00:00+00:00")  # 22:00 local (US/Pacific)
async def test_history_import_after_a_downtime_keeps_the_recorders_hours(
    recorder_mock: Any,
    hass: HomeAssistant,
    mock_petrol_lu,
    config_entry,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The recorder's catch-up compile after a downtime still works (#39).

    After Home Assistant was off over midnight, the recorder compiles the hours
    it missed only once Home Assistant has started, so after the import.
    """
    from homeassistant.components.recorder.tasks import CompileMissingStatisticsTask

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    # Home Assistant runs until 23:00; the recorder compiles 22:00 to 23:00.
    freezer.move_to("2026-12-10 07:00:10+00:00")
    await _compile_hour(hass, dt_util.parse_datetime("2026-12-10 06:00:00+00:00"))
    # Off until 08:00 two days later, so over two midnights.
    freezer.move_to("2026-12-11 16:00:00+00:00")
    yesterday = dt_util.now().date() - timedelta(days=1)

    await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    recorder_mock.queue_task(CompileMissingStatisticsTask())
    await async_wait_recording_done(hass)

    assert _BLOCKED not in caplog.text
    for statistic_id in (_DIESEL, _DIESEL_CHANGE):
        hours = await _hourly(hass, recorder_mock, statistic_id, yesterday)
        assert sorted(hours) == _hours(yesterday), statistic_id

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize("recorder_config", [{"purge_keep_days": 2}])
@pytest.mark.freeze_time("2026-10-01 06:00:00+00:00")  # 23:00 local (US/Pacific)
async def test_history_import_after_a_downtime_longer_than_its_window(
    recorder_mock: Any,
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    config_entry,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A downtime longer than the import window doesn't block the recorder (#39).

    The window then holds no recorded hour, as after a fresh install, but the
    recorder still has to catch up on the last days.
    """
    from homeassistant.components.recorder.tasks import CompileMissingStatisticsTask

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    freezer.move_to("2026-10-01 07:00:10+00:00")
    await _compile_hour(hass, dt_util.parse_datetime("2026-10-01 06:00:00+00:00"))
    # Off for 40 days, longer than the one month imported. petrol.lu has
    # published since.
    freezer.move_to("2026-11-10 16:00:00+00:00")
    mock_petrol_lu([(day + timedelta(days=40), p) for day, p in price_entries])
    yesterday = dt_util.now().date() - timedelta(days=1)

    await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    recorder_mock.queue_task(CompileMissingStatisticsTask())
    await async_wait_recording_done(hass)

    assert _BLOCKED not in caplog.text
    for statistic_id in (_DIESEL, _DIESEL_CHANGE):
        hours = await _hourly(hass, recorder_mock, statistic_id, yesterday)
        assert sorted(hours) == _hours(yesterday), statistic_id

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-09 06:00:00+00:00")  # 22:00 local
async def test_history_import_after_a_night_off_keeps_the_recorders_hours(
    recorder_mock: Any,
    hass: HomeAssistant,
    mock_petrol_lu,
    config_entry,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The recorder still compiles the first hour of a day it missed (#39).

    Home Assistant was off from 23:00 the day before yesterday until 08:00
    today. The recorder compiles yesterday's first hour after the import.
    """
    yesterday = dt_util.start_of_local_day() + timedelta(days=1)
    midnight = yesterday + timedelta(days=1)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)
    freezer.move_to(yesterday - timedelta(hours=1) + timedelta(seconds=10))
    await _compile_hour(hass, yesterday - timedelta(hours=2))
    freezer.move_to(midnight + timedelta(hours=8))

    await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    await async_wait_recording_done(hass)
    await _compile_hour(hass, yesterday)

    assert _BLOCKED not in caplog.text
    hour = dt_util.as_utc(yesterday)
    for statistic_id in (_DIESEL, _DIESEL_CHANGE):
        hours = await _hourly(hass, recorder_mock, statistic_id, yesterday.date())
        assert hour in hours, statistic_id

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-10 06:00:00+00:00")  # 22:00 local
async def test_history_import_on_a_reload_after_midnight(
    recorder_mock: Any,
    hass: HomeAssistant,
    mock_petrol_lu,
    config_entry,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A reload at 00:30 with the recorder's hours in place blocks nothing (#39).

    The import runs as it does in use, from the setup. A second run finds the
    statistics right and writes nothing (#38).
    """
    midnight = dt_util.start_of_local_day() + timedelta(days=1)
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry,
        options={OPT_HISTORY_IMPORT_ENABLED: True, OPT_HISTORY_IMPORT_MONTHS: 1},
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    # The recorder compiles 22:00 and 23:00 at the end of each hour.
    for hour in (midnight - timedelta(hours=2), midnight - timedelta(hours=1)):
        freezer.move_to(hour + timedelta(hours=1, seconds=10))
        await _compile_hour(hass, hour)
    freezer.move_to(midnight + timedelta(minutes=30))

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    freezer.move_to(midnight + timedelta(hours=1, seconds=10))
    await _compile_hour(hass, midnight)

    assert _BLOCKED not in caplog.text
    hour = dt_util.as_utc(midnight)
    for statistic_id in (_DIESEL, _DIESEL_CHANGE):
        assert hour in await _hourly(hass, recorder_mock, statistic_id, midnight.date())
    with patch(_TARGET) as mock_import:
        await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    assert not mock_import.called

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_history_import_skipped_when_the_recorded_hours_cant_be_read(
    recorder_mock: Any,
    hass: HomeAssistant,
    mock_petrol_lu,
    config_entry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without the recorded hours nothing is imported, for any fuel (#39).

    Rows imported blindly could block the recorder's compile; the import runs
    again at the next start.
    """
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    reads: list[set[str]] = []

    def _read(*args: Any) -> dict[str, list[Any]]:
        # The first fuel is read; the database fails for the second.
        reads.append(set(args[3]))
        if len(reads) > 1:
            raise SQLAlchemyError("database is locked")
        return {}

    with patch(_READ, side_effect=_read), patch(_TARGET) as mock_import:
        await async_import_history_statistics(hass, config_entry.runtime_data, 12)

    assert reads == [{_DIESEL}, {"sensor.letzfuel_ha_sp95_e10_price"}]
    assert not mock_import.called
    assert "Historical statistics import failed" in caplog.text

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-12-10 20:00:00+00:00")  # 12:00 local
async def test_history_import_corrects_wrong_hours(
    recorder_mock: Any, hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """After the import, each hour of a past day has that day's price (#38)."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    # Diesel costs 1.865 since 8 days ago (see the price_entries fixture). Five
    # days ago the sensor showed 1.831 from 01:00 to 12:00, as it can while
    # petrol.lu is down.
    day = dt_util.now().date() - timedelta(days=5)
    hours = _hours(day)
    _record_hours(
        hass,
        _DIESEL,
        {h: 1.831 if 1 <= i <= 12 else 1.865 for i, h in enumerate(hours)},
    )
    await async_wait_recording_done(hass)

    await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    await async_wait_recording_done(hass)

    recorded = await _hourly(hass, recorder_mock, _DIESEL, day)
    assert sorted(recorded) == hours
    assert set(recorded.values()) == {(1.865, 1.865, 1.865)}

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_history_import_writes_nothing_when_the_statistics_are_right(
    recorder_mock: Any, hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """A start with the right prices in the statistics writes nothing (#38)."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await async_import_history_statistics(hass, config_entry.runtime_data, 1)
    await async_wait_recording_done(hass)

    with patch(_TARGET) as mock_import:
        await async_import_history_statistics(hass, config_entry.runtime_data, 1)

    assert not mock_import.called

    await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


def test_daily_statistics_carries_price_from_before_the_window() -> None:
    old = [_point(date(2020, 1, 1), "1.20"), _point(date(2020, 2, 1), "1.25")]
    rows = _daily_statistics(dict, old, date.today() - timedelta(days=3), date.today())
    # points are all far in the past, but forward-fill still emits the carried
    # price for every day in the window
    assert rows and all(r["mean"] == 1.25 for r in rows)
