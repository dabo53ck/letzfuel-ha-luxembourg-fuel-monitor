"""Tests for the last known prices that carry the integration through an outage."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.letzfuel_ha.const import (
    DOMAIN,
    EVENT_PRICE_CHANGE_ANNOUNCED,
    EVENT_PRICE_CHANGE_CORRECTED,
    EVENT_PRICE_CHANGED,
    ISSUE_PARSE_ERROR,
    ISSUE_SOURCE_OUTDATED,
    ISSUE_SOURCE_UNAVAILABLE,
    RECENT_HISTORY_DAYS,
    SOURCE_UNAVAILABLE_ISSUE_HOURS,
)
from custom_components.letzfuel_ha.models import FuelType
from custom_components.letzfuel_ha.providers.base import (
    ProviderConnectionError,
    ProviderParseError,
)
from custom_components.letzfuel_ha.providers.guichet_lu import (
    GUICHET_URL,
    GuichetLuProvider,
)
from custom_components.letzfuel_ha.providers.petrol_lu import PetrolLuProvider
from custom_components.letzfuel_ha.statistics_import import (
    async_import_history_statistics,
)

from .ha_testing import AiohttpClientMocker, MockConfigEntry
from .helpers import sheet_json

PRICE = "sensor.letzfuel_ha_diesel_price"
TOMORROW = "sensor.letzfuel_ha_diesel_price_tomorrow"
LAST_UPDATE = "sensor.letzfuel_ha_last_price_update"
IMPORT_STATISTICS = (
    "homeassistant.components.recorder.statistics.async_import_statistics"
)


def _cache_key(entry: MockConfigEntry) -> str:
    return f"{DOMAIN}.{entry.entry_id}.prices"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _source_down(
    mock_petrol_lu,
    price_entries,
    coordinator,
    status: int = 500,
    guichet_status: int = 500,
    **kwargs,
) -> None:
    """Make petrol.lu answer ``status`` and skip the short page caches.

    guichet.lu fails as well unless asked otherwise, so the saved prices are
    what is left.
    """
    mock_petrol_lu(
        price_entries, petrol_status=status, guichet_status=guichet_status, **kwargs
    )
    coordinator.provider._cache = None
    coordinator.price_fallback._cache = None


def _stored_cache(fetched_at: str) -> dict:
    """What the store holds after a fetch at ``fetched_at``."""
    today = dt_util.now().date()
    return {
        "version": 1,
        "minor_version": 1,
        "key": "unused",
        "data": {
            "fetched_at": fetched_at,
            "points": [
                [(today - timedelta(days=8)).isoformat(), "diesel", "1.800", "1.539"],
                [today.isoformat(), "diesel", "1.865", "1.594"],
                [today.isoformat(), "sp95", "1.792", "1.531"],
                [today.isoformat(), "sp98", "1.983", "1.695"],
            ],
        },
    }


async def test_setup_uses_last_known_prices_while_source_is_down(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, price_entries, config_entry
) -> None:
    """With saved prices, a petrol.lu error at start-up doesn't block setup."""
    fetched_at = (dt_util.utcnow() - timedelta(hours=3)).isoformat()
    hass_storage[_cache_key(config_entry)] = _stored_cache(fetched_at)
    mock_petrol_lu(price_entries, petrol_status=500, guichet_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PRICE).state == "1.865"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is False
    assert attrs["data_from_cache"] is True
    assert attrs["fetched_at"] == fetched_at
    await _unload(hass, config_entry)


async def test_setup_retries_when_both_sources_fail(
    hass: HomeAssistant, mock_petrol_lu, price_entries, config_entry
) -> None:
    """A fresh install with petrol.lu and guichet.lu down: setup is retried."""
    mock_petrol_lu(price_entries, petrol_status=500, guichet_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


def _stored_last_seen() -> dict:
    """What an earlier version left in the entry's store: the last prices only."""
    today = dt_util.now().date()
    yesterday = (today - timedelta(days=1)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()

    def fuel(current: str, upcoming: str | None = None) -> dict:
        return {
            "current_date": yesterday,
            "current_price": current,
            "upcoming_date": tomorrow if upcoming else None,
            "upcoming_price": upcoming,
            "announced_date": None,
            "announced_price": None,
            "announced_base": None,
        }

    return {
        "version": 1,
        "minor_version": 1,
        "key": "unused",
        "data": {
            "diesel": fuel("1.865", "1.844"),
            "sp95": fuel("1.792"),
            "sp98": fuel("1.983"),
        },
    }


async def test_update_during_an_outage_uses_the_last_prices_seen(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, price_entries, config_entry
) -> None:
    """Updating from a version without saved prices while petrol.lu is down."""
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = _stored_last_seen()
    mock_petrol_lu(price_entries, petrol_status=500, guichet_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PRICE).state == "1.865"
    assert hass.states.get(TOMORROW).state == "1.844"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is False
    assert attrs["data_from_cache"] is True
    # The prices seen are not saved as fetched rows; only the outage start is.
    assert "points" not in hass_storage[_cache_key(config_entry)]["data"]
    await _unload(hass, config_entry)


async def test_outage_while_running_keeps_the_prices(
    hass: HomeAssistant, mock_petrol_lu, price_entries, init_integration
) -> None:
    """A failed refresh keeps the sensors available; recovery clears the flag."""
    coordinator = init_integration.runtime_data
    fetched_at = coordinator.data.fetched_at

    _source_down(mock_petrol_lu, price_entries, coordinator)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(PRICE).state == "1.865"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is False
    assert attrs["data_from_cache"] is True
    assert attrs["fetched_at"] == fetched_at.isoformat()

    _source_down(mock_petrol_lu, price_entries, coordinator, status=200)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is True
    assert attrs["data_from_cache"] is False


async def test_prices_are_saved_after_a_fetch(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, config_entry
) -> None:
    """Only the recent rows are saved, enough for the trend and the change sensors."""
    today = dt_util.now().date()
    old = today - timedelta(days=RECENT_HISTORY_DAYS + 10)
    prices = {
        FuelType.DIESEL: (Decimal("1.700"), Decimal("1.453")),
        FuelType.SP95: (Decimal("1.700"), Decimal("1.453")),
        FuelType.SP98: (Decimal("1.900"), Decimal("1.624")),
    }
    mock_petrol_lu(
        [
            (old, prices),
            (
                today,
                {
                    FuelType.DIESEL: (Decimal("1.865"), Decimal("1.594")),
                    FuelType.SP95: (Decimal("1.792"), Decimal("1.531")),
                    FuelType.SP98: (Decimal("1.983"), Decimal("1.695")),
                },
            ),
        ]
    )

    await _setup(hass, config_entry)
    await hass.async_block_till_done()

    saved = hass_storage[_cache_key(config_entry)]["data"]
    dates = {row[0] for row in saved["points"]}
    assert dates == {today.isoformat()}
    assert [today.isoformat(), "diesel", "1.865", "1.594"] in saved["points"]
    await _unload(hass, config_entry)


async def test_issue_after_a_long_outage_and_cleared_on_recovery(
    hass: HomeAssistant, mock_petrol_lu, price_entries, init_integration
) -> None:
    """A short outage stays quiet; a long one raises a repair issue."""
    coordinator = init_integration.runtime_data
    registry = ir.async_get(hass)
    start = dt_util.utcnow()

    _source_down(mock_petrol_lu, price_entries, coordinator)
    with patch("homeassistant.util.dt.utcnow", return_value=start):
        await coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE) is None

    later = start + timedelta(hours=SOURCE_UNAVAILABLE_ISSUE_HOURS)
    with patch("homeassistant.util.dt.utcnow", return_value=later):
        await coordinator.async_refresh()
    issue = registry.async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE)
    assert issue is not None
    assert issue.translation_placeholders == {
        "since": dt_util.as_local(start).strftime("%Y-%m-%d %H:%M")
    }

    _source_down(mock_petrol_lu, price_entries, coordinator, status=200)
    await coordinator.async_refresh()
    assert registry.async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE) is None


async def test_outage_start_survives_a_restart(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, price_entries, config_entry
) -> None:
    """A restart during an outage must not start the 12 hours again."""
    since = dt_util.utcnow() - timedelta(hours=SOURCE_UNAVAILABLE_ISSUE_HOURS + 1)
    stored = _stored_cache("2026-05-27T16:30:00+00:00")
    stored["data"]["failing_since"] = since.isoformat()
    hass_storage[_cache_key(config_entry)] = stored
    mock_petrol_lu(price_entries, petrol_status=500, guichet_status=500)

    await _setup(hass, config_entry)

    assert config_entry.runtime_data.source_failing_since == since
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE)
    assert issue is not None
    assert issue.translation_placeholders == {
        "since": dt_util.as_local(since).strftime("%Y-%m-%d %H:%M")
    }
    await _unload(hass, config_entry)


@pytest.mark.parametrize(
    "value",
    [
        "not a time",
        "2026-13-45T00:00:00+00:00",  # well formed, but no such day
        "2026-12-01T10:00:00",  # no time zone
    ],
)
async def test_unreadable_saved_outage_start_starts_a_new_count(
    hass: HomeAssistant,
    hass_storage,
    mock_petrol_lu,
    price_entries,
    config_entry,
    value: str,
) -> None:
    """A broken value on disk is replaced, it doesn't stop the setup."""
    stored = _stored_cache((dt_util.utcnow() - timedelta(hours=1)).isoformat())
    stored["data"]["failing_since"] = value
    hass_storage[_cache_key(config_entry)] = stored
    mock_petrol_lu(price_entries, petrol_status=500, guichet_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    coordinator = config_entry.runtime_data
    assert coordinator.source_failing_since is not None
    assert dt_util.utcnow() - coordinator.source_failing_since < timedelta(minutes=1)
    assert hass_storage[_cache_key(config_entry)]["data"]["failing_since"] == (
        coordinator.source_failing_since.isoformat()
    )
    await _unload(hass, config_entry)


async def test_outage_start_is_saved_and_cleared_on_recovery(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, price_entries, init_integration
) -> None:
    """The start of an outage is kept on disk only while it lasts."""
    coordinator = init_integration.runtime_data
    key = _cache_key(init_integration)

    _source_down(mock_petrol_lu, price_entries, coordinator)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    saved = hass_storage[key]["data"]
    assert saved["failing_since"] == coordinator.source_failing_since.isoformat()
    assert saved["points"]

    _source_down(mock_petrol_lu, price_entries, coordinator, status=200)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert "failing_since" not in hass_storage[key]["data"]
    assert hass_storage[key]["data"]["points"]


async def test_parse_error_keeps_the_prices_and_raises_its_issue(
    hass: HomeAssistant, init_integration
) -> None:
    """An unreadable page also falls back, and still says why."""
    coordinator = init_integration.runtime_data

    with (
        patch.object(
            coordinator.provider,
            "async_get_history",
            side_effect=ProviderParseError("boom"),
        ),
        patch.object(
            coordinator.price_fallback,
            "async_get_set",
            side_effect=ProviderConnectionError("down too"),
        ),
    ):
        await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.using_cached_prices
    assert hass.states.get(PRICE).state == "1.865"
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_PARSE_ERROR) is not None


async def test_history_import_skipped_quietly_while_source_is_down(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    init_integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The statistics backfill logs a warning, not a traceback, during an outage."""
    _source_down(mock_petrol_lu, price_entries, init_integration.runtime_data)
    hass.config.components.add("recorder")

    await async_import_history_statistics(hass, init_integration.runtime_data, 12)

    assert "Historical statistics import failed" not in caplog.text
    assert "Price history not imported" in caplog.text


# -- guichet.lu while petrol.lu is down --------------------------------------

D = Decimal
GUICHET_TODAY = {
    FuelType.DIESEL: D("1.772"),
    FuelType.SP95: D("1.604"),
    FuelType.SP98: D("1.698"),
}


def _guichet_calls(aioclient_mock: AiohttpClientMocker) -> int:
    return sum(1 for call in aioclient_mock.mock_calls if str(call[1]) == GUICHET_URL)


def _assert_source(hass: HomeAssistant, provider: type) -> None:
    """Both sensors name the source the shown prices came from."""
    for entity_id in (PRICE, LAST_UPDATE):
        attrs = hass.states.get(entity_id).attributes
        assert attrs["source"] == provider.name, entity_id
        assert attrs["source_url"] == provider.source_url, entity_id
        assert attrs["attribution"] == provider.attribution, entity_id


async def test_guichet_prices_while_petrol_lu_is_down(
    hass: HomeAssistant,
    hass_storage,
    mock_petrol_lu,
    price_entries,
    config_entry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The issue #32 case: a new price from today on, petrol.lu still down."""
    today = dt_util.now().date()
    before_today = price_entries[:2]  # petrol.lu's last row is 8 days old
    mock_petrol_lu(before_today)
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    changed: list = []
    hass.bus.async_listen(EVENT_PRICE_CHANGED, changed.append)

    _source_down(
        mock_petrol_lu,
        before_today,
        coordinator,
        guichet_status=200,
        guichet_set=(today, GUICHET_TODAY),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(PRICE)
    assert state.state == "1.772"
    assert state.attributes["previous_price"] == 1.865
    assert [
        c["new_price"] for c in changed[0].data["changes"] if c["fuel"] == "diesel"
    ] == [1.772]
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is True
    assert attrs["data_from_cache"] is False
    assert attrs["fallback_source"] == "guichet.lu"
    _assert_source(hass, GuichetLuProvider)
    assert [c.data["provider"] for c in changed] == [GuichetLuProvider.name]
    assert coordinator.source_failing_since is not None
    saved = hass_storage[_cache_key(config_entry)]["data"]
    assert [today.isoformat(), "diesel", "1.772", "1.5145"] in saved["points"]
    assert saved["failing_since"] == coordinator.source_failing_since.isoformat()

    # petrol.lu is back: its rows count again and guichet.lu is left alone.
    _source_down(mock_petrol_lu, price_entries, coordinator, status=200)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert _guichet_calls(aioclient_mock) == 0
    assert hass.states.get(PRICE).state == "1.865"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["fallback_source"] is None
    assert attrs["data_from_cache"] is False
    _assert_source(hass, PetrolLuProvider)
    assert "failing_since" not in hass_storage[_cache_key(config_entry)]["data"]
    await _unload(hass, config_entry)


def _disagreement(source: str) -> str:
    return f"Announcement source live_sheet disagrees with {source} on today's price"


async def test_feed_disagreement_names_guichet_while_it_stands_in(
    hass: HomeAssistant, mock_petrol_lu, price_entries, init_integration, caplog
) -> None:
    """The feed is compared with guichet.lu's prices, so the log names it."""
    caplog.set_level(logging.DEBUG, logger="custom_components.letzfuel_ha")
    coordinator = init_integration.runtime_data
    today = dt_util.now().date()

    # The feed still lists petrol.lu's 1.865; guichet.lu shows 1.772.
    _source_down(
        mock_petrol_lu,
        price_entries,
        coordinator,
        guichet_status=200,
        guichet_set=(today, GUICHET_TODAY),
    )
    caplog.clear()
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.announcement_status["live_sheet"]["outcome"] == "inconsistent"
    assert _disagreement(GuichetLuProvider.name) in caplog.text
    assert _disagreement(PetrolLuProvider.name) not in caplog.text


async def test_feed_disagreement_names_the_saved_prices(
    hass: HomeAssistant, mock_petrol_lu, price_entries, init_integration, caplog
) -> None:
    """With both sources down the feed is compared with the saved prices."""
    caplog.set_level(logging.DEBUG, logger="custom_components.letzfuel_ha")
    coordinator = init_integration.runtime_data
    today = dt_util.now().date()
    feed = sheet_json(
        [
            (
                today,
                {
                    FuelType.DIESEL: "1.800",
                    FuelType.SP95: "1.792",
                    FuelType.SP98: "1.983",
                },
            )
        ]
    )

    _source_down(mock_petrol_lu, price_entries, coordinator, sheet_payload=feed)
    caplog.clear()
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(LAST_UPDATE).attributes["data_from_cache"] is True
    assert coordinator.announcement_status["live_sheet"]["outcome"] == "inconsistent"
    assert _disagreement("the saved prices") in caplog.text
    assert _disagreement(PetrolLuProvider.name) not in caplog.text


async def test_guichet_prices_survive_a_restart(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, price_entries, config_entry
) -> None:
    """What guichet.lu showed is kept for when it fails as well."""
    today = dt_util.now().date()
    mock_petrol_lu(price_entries, petrol_status=500, guichet_set=(today, GUICHET_TODAY))
    await _setup(hass, config_entry)
    assert hass.states.get(PRICE).state == "1.772"
    await _unload(hass, config_entry)

    mock_petrol_lu(price_entries, petrol_status=500, guichet_status=500)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PRICE).state == "1.772"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["data_from_cache"] is True
    assert attrs["fallback_source"] is None
    await _unload(hass, config_entry)


async def test_fresh_install_while_petrol_lu_is_down(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, price_entries, config_entry
) -> None:
    """Nothing saved yet: guichet.lu's prices get the entry started."""
    mock_petrol_lu(price_entries, petrol_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PRICE).state == "1.865"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["fallback_source"] == "guichet.lu"
    assert hass_storage[_cache_key(config_entry)]["data"]["points"]
    await _unload(hass, config_entry)


async def test_guichet_row_for_tomorrow_corrects_an_announcement(
    hass: HomeAssistant, mock_petrol_lu, price_entries, init_integration
) -> None:
    """guichet.lu lists tomorrow's price at noon; it overrules a wrong announcement.

    On 2026-12-07 the announcement feed had a typo (1.722 for 1.772).
    """
    coordinator = init_integration.runtime_data
    today = dt_util.now().date()
    tomorrow = today + timedelta(days=1)
    corrected: list = []
    hass.bus.async_listen(EVENT_PRICE_CHANGE_CORRECTED, corrected.append)
    coordinator._last_seen["diesel"].update(
        announced_date=tomorrow.isoformat(),
        announced_price="1.722",
        announced_base="1.865",
    )

    _source_down(
        mock_petrol_lu,
        price_entries,
        coordinator,
        guichet_status=200,
        guichet_set=(tomorrow, GUICHET_TODAY),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(PRICE).state == "1.865"
    assert hass.states.get(TOMORROW).state == "1.772"
    assert len(corrected) == 1
    (change,) = corrected[0].data["changes"]
    assert change["announced_price"] == 1.722
    assert change["corrected_price"] == 1.772


# -- petrol.lu answers, but with outdated prices -----------------------------
#
# On 2026-12-08 petrol.lu came back after a week of errors, showing the prices
# of 2026-12-02 as the newest. Those must not replace the newer prices from
# guichet.lu, nor fire "changed" events or end up in the statistics.

STALE_DAYS = 6
#: petrol.lu's newest row in these tests, STALE_DAYS old.
STALE = {
    FuelType.DIESEL: D("1.831"),
    FuelType.SP95: D("1.559"),
    FuelType.SP98: D("1.651"),
}


def _row(prices: dict[FuelType, Decimal]) -> dict:
    """A petrol.lu row: incl. VAT and the matching excl. VAT price."""
    return {
        fuel: (incl, (incl / D("1.17")).quantize(D("0.0001")))
        for fuel, incl in prices.items()
    }


def _stale_entries() -> list:
    """petrol.lu as it came back: nothing after STALE_DAYS ago."""
    today = dt_util.now().date()
    return [
        (
            today - timedelta(days=20),
            _row(
                {
                    FuelType.DIESEL: D("1.800"),
                    FuelType.SP95: D("1.540"),
                    FuelType.SP98: D("1.640"),
                }
            ),
        ),
        (today - timedelta(days=STALE_DAYS), _row(STALE)),
    ]


def _stored_rows(entries: list, **extra: str) -> dict:
    """The prices store holding ``entries`` (plus e.g. ``failing_since``)."""
    return {
        "version": 1,
        "minor_version": 1,
        "key": "unused",
        "data": {
            "fetched_at": (dt_util.utcnow() - timedelta(hours=1)).isoformat(),
            "points": [
                [day.isoformat(), fuel.value, str(incl), str(excl)]
                for day, prices in entries
                for fuel, (incl, excl) in prices.items()
            ],
            **extra,
        },
    }


def _stored_seen(day, prices: dict[FuelType, Decimal]) -> dict:
    """The change-detection store after the prices of ``day`` were shown."""
    return {
        "version": 1,
        "minor_version": 1,
        "key": "unused",
        "data": {
            fuel.value: {
                "current_date": day.isoformat(),
                "current_price": str(incl),
                "upcoming_date": None,
                "upcoming_price": None,
                "announced_date": None,
                "announced_price": None,
                "announced_base": None,
            }
            for fuel, incl in prices.items()
        },
    }


def _local(when) -> str:
    return dt_util.as_local(when).strftime("%Y-%m-%d %H:%M")


async def test_outdated_petrol_lu_keeps_the_newer_prices(
    hass: HomeAssistant,
    hass_storage,
    mock_petrol_lu,
    config_entry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The 2026-12-08 case, on a running install."""
    today = dt_util.now().date()
    stale = _stale_entries()
    newer_day = today - timedelta(days=1)
    newer = (newer_day, GUICHET_TODAY)
    registry = ir.async_get(hass)
    mock_petrol_lu(stale)
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    assert hass.states.get(PRICE).state == "1.831"
    assert coordinator.fallback_source is None

    # petrol.lu fails for a long time; guichet.lu has newer prices.
    start = dt_util.utcnow()
    later = start + timedelta(hours=SOURCE_UNAVAILABLE_ISSUE_HOURS)
    _source_down(
        mock_petrol_lu, stale, coordinator, guichet_status=200, guichet_set=newer
    )
    with patch("homeassistant.util.dt.utcnow", return_value=start):
        await coordinator.async_refresh()
    _source_down(
        mock_petrol_lu, stale, coordinator, guichet_status=200, guichet_set=newer
    )
    with patch("homeassistant.util.dt.utcnow", return_value=later):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(PRICE).state == "1.772"
    assert registry.async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE) is not None

    changed: list = []
    hass.bus.async_listen(EVENT_PRICE_CHANGED, changed.append)
    caplog.clear()

    # petrol.lu answers again, with its old prices.
    _source_down(
        mock_petrol_lu,
        stale,
        coordinator,
        status=200,
        guichet_status=200,
        guichet_set=newer,
    )
    with patch("homeassistant.util.dt.utcnow", return_value=later):
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(PRICE)
    assert state.state == "1.772"
    assert state.attributes["previous_price"] == 1.831
    assert changed == []
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is True
    assert attrs["data_from_cache"] is False
    assert attrs["fallback_source"] == "guichet.lu"
    _assert_source(hass, GuichetLuProvider)
    assert coordinator.source_failing_since == start
    stale_day = today - timedelta(days=STALE_DAYS)
    assert coordinator.provider_outdated_newest == stale_day
    saved = hass_storage[_cache_key(config_entry)]["data"]
    assert [newer_day.isoformat(), "diesel", "1.772", "1.5145"] in saved["points"]
    assert [stale_day.isoformat(), "diesel", "1.831", "1.5650"] in saved["points"]
    assert saved["failing_since"] == start.isoformat()
    # The issue says what is wrong now; the outage issue is gone.
    assert registry.async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE) is None
    issue = registry.async_get_issue(DOMAIN, ISSUE_SOURCE_OUTDATED)
    assert issue is not None
    assert issue.translation_placeholders == {
        "since": _local(start),
        "newest": stale_day.isoformat(),
    }
    assert "outdated" in caplog.text

    # guichet.lu fails as well: the newer prices stay, from the saved rows.
    _source_down(mock_petrol_lu, stale, coordinator, status=200)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(PRICE).state == "1.772"
    assert changed == []
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["data_from_cache"] is True
    assert attrs["fallback_source"] is None

    # petrol.lu catches up: its rows count again, quietly.
    caught_up = [*stale, (newer_day, _row(GUICHET_TODAY))]
    _source_down(mock_petrol_lu, caught_up, coordinator, status=200)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(PRICE).state == "1.772"
    assert changed == []
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["fallback_source"] is None
    assert attrs["data_from_cache"] is False
    _assert_source(hass, PetrolLuProvider)
    assert coordinator.source_failing_since is None
    assert coordinator.provider_outdated_newest is None
    assert registry.async_get_issue(DOMAIN, ISSUE_SOURCE_OUTDATED) is None
    assert "failing_since" not in hass_storage[_cache_key(config_entry)]["data"]
    await _unload(hass, config_entry)


async def test_restart_while_petrol_lu_is_outdated(
    hass: HomeAssistant,
    hass_storage,
    mock_petrol_lu,
    config_entry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """After a restart the saved newer prices still win; no statistics import."""
    today = dt_util.now().date()
    stale = _stale_entries()
    newer_day = today - timedelta(days=1)
    since = dt_util.utcnow() - timedelta(hours=2)
    hass_storage[_cache_key(config_entry)] = _stored_rows(
        [*stale, (newer_day, _row(GUICHET_TODAY))], failing_since=since.isoformat()
    )
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = _stored_seen(
        newer_day, GUICHET_TODAY
    )
    mock_petrol_lu(stale, guichet_set=(newer_day, GUICHET_TODAY))
    changed: list = []
    hass.bus.async_listen(EVENT_PRICE_CHANGED, changed.append)

    await _setup(hass, config_entry)

    coordinator = config_entry.runtime_data
    assert hass.states.get(PRICE).state == "1.772"
    assert changed == []
    assert coordinator.fallback_source == "guichet.lu"
    assert coordinator.source_failing_since == since
    assert coordinator.provider_outdated_newest == today - timedelta(days=STALE_DAYS)

    hass.config.components.add("recorder")
    with patch(IMPORT_STATISTICS) as mock_import:
        await async_import_history_statistics(hass, coordinator, 12)
    assert not mock_import.called
    assert "Price history not imported" in caplog.text
    await _unload(hass, config_entry)


async def test_fresh_install_while_petrol_lu_is_outdated(
    hass: HomeAssistant, mock_petrol_lu, config_entry, aioclient_mock
) -> None:
    """Nothing saved: one look at guichet.lu shows petrol.lu is behind."""
    today = dt_util.now().date()
    stale = _stale_entries()
    mock_petrol_lu(stale, guichet_set=(today - timedelta(days=1), GUICHET_TODAY))

    await _setup(hass, config_entry)

    state = hass.states.get(PRICE)
    assert state.state == "1.772"
    # petrol.lu's older rows still give the price before.
    assert state.attributes["previous_price"] == 1.831
    coordinator = config_entry.runtime_data
    assert coordinator.fallback_source == "guichet.lu"
    assert coordinator.provider_outdated_newest == today - timedelta(days=STALE_DAYS)
    assert _guichet_calls(aioclient_mock) == 1
    await _unload(hass, config_entry)


async def test_fresh_install_on_the_eve_of_a_change(
    hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """guichet.lu already shows tomorrow's set; its differences give today's.

    Today SP95 costs 1.604 (petrol.lu still says 1.559); diesel stays 1.831
    until tomorrow, when it goes down to 1.772.
    """
    today = dt_util.now().date()
    tomorrow = today + timedelta(days=1)
    in_force = {**STALE, FuelType.SP95: D("1.604"), FuelType.SP98: D("1.698")}
    mock_petrol_lu(_stale_entries(), guichet_set=(tomorrow, GUICHET_TODAY, in_force))

    await _setup(hass, config_entry)

    assert hass.states.get("sensor.letzfuel_ha_sp95_e10_price").state == "1.604"
    assert hass.states.get(PRICE).state == "1.831"
    assert hass.states.get(TOMORROW).state == "1.772"
    coordinator = config_entry.runtime_data
    # The price tomorrow sensor of SP95 is disabled by default.
    sp95 = coordinator.data.prices[FuelType.SP95]
    assert sp95.upcoming.price_incl_vat == D("1.604")
    assert not sp95.has_pending_change
    assert coordinator.fallback_source == "guichet.lu"
    await _unload(hass, config_entry)


async def test_eve_of_a_change_with_petrol_lu_up_to_date(
    hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """Tomorrow's set on guichet.lu and today's prices on petrol.lu agree."""
    today = dt_util.now().date()
    stale = _stale_entries()
    mock_petrol_lu(stale, guichet_set=(today + timedelta(days=1), GUICHET_TODAY, STALE))

    await _setup(hass, config_entry)

    coordinator = config_entry.runtime_data
    assert hass.states.get(PRICE).state == "1.831"
    assert coordinator.fallback_source is None
    assert coordinator.provider_outdated_newest is None
    assert coordinator.source_failing_since is None
    await _unload(hass, config_entry)


async def test_petrol_lu_is_checked_against_guichet_once_a_day(
    hass: HomeAssistant, mock_petrol_lu, price_entries, config_entry, aioclient_mock
) -> None:
    """At setup and after midnight, and only if petrol.lu has no row for today."""
    before_today = price_entries[:2]
    mock_petrol_lu(before_today)
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    assert _guichet_calls(aioclient_mock) == 1
    assert coordinator.fallback_source is None

    coordinator.price_fallback._cache = None
    await coordinator.async_refresh()
    assert _guichet_calls(aioclient_mock) == 1

    coordinator.price_fallback._cache = None
    await coordinator._async_midnight_trigger(dt_util.now())
    assert _guichet_calls(aioclient_mock) == 2
    assert hass.states.get(PRICE).state == "1.865"

    # With today's row petrol.lu is current; no need to ask.
    mock_petrol_lu(price_entries)
    coordinator.provider._cache = None
    coordinator.price_fallback._cache = None
    await coordinator._async_midnight_trigger(dt_util.now())
    assert _guichet_calls(aioclient_mock) == 0
    await _unload(hass, config_entry)


async def test_midnight_check_finds_a_change_petrol_lu_missed(
    hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """petrol.lu stops updating while running: the midnight check notices."""
    today = dt_util.now().date()
    stale = _stale_entries()
    mock_petrol_lu(stale)
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    changed: list = []
    hass.bus.async_listen(EVENT_PRICE_CHANGED, changed.append)

    _source_down(
        mock_petrol_lu,
        stale,
        coordinator,
        status=200,
        guichet_status=200,
        guichet_set=(today, GUICHET_TODAY),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(PRICE).state == "1.831"  # no check outside midnight

    await coordinator._async_midnight_trigger(dt_util.now())
    await hass.async_block_till_done()

    assert hass.states.get(PRICE).state == "1.772"
    assert coordinator.fallback_source == "guichet.lu"
    diesel = [c for c in changed[0].data["changes"] if c["fuel"] == "diesel"]
    assert diesel == [
        {
            "fuel": "diesel",
            "old_price": 1.831,
            "new_price": 1.772,
            "effective_date": today.isoformat(),
        }
    ]
    await _unload(hass, config_entry)


async def test_guichet_equal_prices_on_a_later_day_are_no_sign(
    hass: HomeAssistant, mock_petrol_lu, config_entry
) -> None:
    """A newer set on guichet.lu with the same road fuel prices (only heating
    oil changed, as on 2025-09-26) doesn't make petrol.lu outdated."""
    today = dt_util.now().date()
    mock_petrol_lu(_stale_entries(), guichet_set=(today, STALE))

    await _setup(hass, config_entry)

    coordinator = config_entry.runtime_data
    assert hass.states.get(PRICE).state == "1.831"
    assert coordinator.fallback_source is None
    assert coordinator.provider_outdated_newest is None
    await _unload(hass, config_entry)


async def test_guichet_rows_for_today_from_the_eve_during_an_outage(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, config_entry
) -> None:
    """petrol.lu down and the saved rows behind: guichet.lu's differences fill in
    today's prices; when petrol.lu is back with the same prices it counts again."""
    today = dt_util.now().date()
    stale = _stale_entries()
    hass_storage[_cache_key(config_entry)] = _stored_rows(stale)
    in_force = {**STALE, FuelType.SP95: D("1.604")}
    tomorrow_set = {**GUICHET_TODAY, FuelType.SP98: D("1.651")}
    mock_petrol_lu(
        stale,
        petrol_status=500,
        guichet_set=(today + timedelta(days=1), tomorrow_set, in_force),
    )

    await _setup(hass, config_entry)

    coordinator = config_entry.runtime_data
    assert hass.states.get("sensor.letzfuel_ha_sp95_e10_price").state == "1.604"
    assert hass.states.get("sensor.letzfuel_ha_sp98_price").state == "1.651"
    assert hass.states.get(TOMORROW).state == "1.772"

    # petrol.lu is back and current: SP95 1.604 since three days ago.
    current = [*stale, (today - timedelta(days=3), _row(in_force))]
    _source_down(mock_petrol_lu, current, coordinator, status=200)
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.fallback_source is None
    assert coordinator.source_failing_since is None
    assert coordinator.provider_outdated_newest is None
    state = hass.states.get("sensor.letzfuel_ha_sp95_e10_price")
    assert state.state == "1.604"
    # guichet.lu's row for tomorrow stays until petrol.lu lists that day.
    assert hass.states.get(TOMORROW).state == "1.772"
    await _unload(hass, config_entry)


async def test_history_import_skipped_after_an_outage_at_startup(
    hass: HomeAssistant,
    hass_storage,
    mock_petrol_lu,
    config_entry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """petrol.lu fails at startup and then answers with old prices.

    The first refresh only saw the error, so it couldn't tell that petrol.lu
    is behind; the import must not fill the old prices up to today anyway.
    """
    today = dt_util.now().date()
    stale = _stale_entries()
    newer = (today - timedelta(days=1), GUICHET_TODAY)
    hass_storage[_cache_key(config_entry)] = _stored_rows(
        [*stale, (newer[0], _row(GUICHET_TODAY))],
        failing_since=(dt_util.utcnow() - timedelta(hours=2)).isoformat(),
    )
    mock_petrol_lu(stale, petrol_status=500, guichet_set=newer)
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    assert hass.states.get(PRICE).state == "1.772"
    assert coordinator.provider_outdated_newest is None

    _source_down(
        mock_petrol_lu,
        stale,
        coordinator,
        status=200,
        guichet_status=200,
        guichet_set=newer,
    )
    hass.config.components.add("recorder")
    with patch(IMPORT_STATISTICS) as mock_import:
        await async_import_history_statistics(hass, coordinator, 12)

    assert not mock_import.called
    assert "Price history not imported" in caplog.text
    await _unload(hass, config_entry)


#: The set guichet.lu publishes at noon for tomorrow in the tests below.
NEXT = {
    FuelType.DIESEL: D("1.750"),
    FuelType.SP95: D("1.590"),
    FuelType.SP98: D("1.680"),
}


def _sheet(*rows: tuple) -> dict:
    """The announcement sheet listing ``(day, {fuel: incl})`` rows."""
    return sheet_json(
        [
            (day, {fuel: str(incl) for fuel, incl in prices.items()})
            for day, prices in rows
        ]
    )


async def test_tomorrow_from_guichet_stays_when_petrol_lu_catches_up(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, config_entry, freezer
) -> None:
    """petrol.lu catches up on the eve of a change, before it lists tomorrow.

    guichet.lu's row for tomorrow stays until petrol.lu lists that day, so
    tomorrow's price doesn't go away and the change isn't announced twice.
    """
    today = dt_util.now().date()
    freezer.move_to(dt_util.start_of_local_day() + timedelta(hours=13))
    tomorrow = today + timedelta(days=1)
    newer_day = today - timedelta(days=1)
    stale = _stale_entries()
    caught_up = [*stale, (newer_day, _row(GUICHET_TODAY))]
    hass_storage[_cache_key(config_entry)] = _stored_rows(
        caught_up, failing_since=(dt_util.utcnow() - timedelta(hours=2)).isoformat()
    )
    hass_storage[f"{DOMAIN}.{config_entry.entry_id}"] = _stored_seen(
        newer_day, GUICHET_TODAY
    )
    guichet = (tomorrow, NEXT, GUICHET_TODAY)
    sheet = _sheet((newer_day, GUICHET_TODAY))
    mock_petrol_lu(stale, guichet_set=guichet, sheet_payload=sheet)
    announced: list = []
    corrected: list = []
    hass.bus.async_listen(EVENT_PRICE_CHANGE_ANNOUNCED, announced.append)
    hass.bus.async_listen(EVENT_PRICE_CHANGE_CORRECTED, corrected.append)

    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data
    assert coordinator.provider_outdated_newest is not None
    assert hass.states.get(TOMORROW).state == "1.75"
    assert len(announced) == 1

    async def refresh(hour: int, entries: list, sheet: dict) -> None:
        freezer.move_to(dt_util.start_of_local_day() + timedelta(hours=hour))
        _source_down(
            mock_petrol_lu,
            entries,
            coordinator,
            status=200,
            guichet_status=200,
            guichet_set=guichet,
            sheet_payload=sheet,
        )
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    # Still outdated: guichet.lu's row for tomorrow settles the announcement.
    await refresh(14, stale, sheet)
    # petrol.lu catches up, but lists tomorrow only late in the evening.
    await refresh(15, caught_up, sheet)
    assert coordinator.provider_outdated_newest is None
    assert coordinator.fallback_source is None
    assert hass.states.get(TOMORROW).state == "1.75"
    # The announcement feed lists tomorrow, then petrol.lu does.
    await refresh(17, caught_up, _sheet((newer_day, GUICHET_TODAY), (tomorrow, NEXT)))
    await refresh(22, [*caught_up, (tomorrow, _row(NEXT))], sheet)

    assert hass.states.get(TOMORROW).state == "1.75"
    assert len(announced) == 1
    assert corrected == []
    await _unload(hass, config_entry)


async def test_saved_row_far_ahead_goes_with_the_outage(
    hass: HomeAssistant, hass_storage, mock_petrol_lu, config_entry
) -> None:
    """A saved row dated days ahead (a wrong date on guichet.lu) isn't kept.

    Prices are published the day before, so only a saved row for tomorrow
    can still be news once petrol.lu is up to date again. One further ahead
    would stay until its day and then pass for a price petrol.lu missed.
    """
    today = dt_util.now().date()
    newer_day = today - timedelta(days=1)
    caught_up = [*_stale_entries(), (newer_day, _row(GUICHET_TODAY))]
    hass_storage[_cache_key(config_entry)] = _stored_rows(
        [*caught_up, (today + timedelta(days=10), _row(NEXT))],
        failing_since=(dt_util.utcnow() - timedelta(hours=2)).isoformat(),
    )
    mock_petrol_lu(caught_up, guichet_set=(newer_day, GUICHET_TODAY))
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data

    assert coordinator.source_failing_since is None
    diesel = coordinator.data.prices[FuelType.DIESEL]
    assert diesel.upcoming is None
    assert not diesel.has_pending_change
    saved = hass_storage[_cache_key(config_entry)]["data"]["points"]
    assert all(day <= today.isoformat() for day, *_ in saved)
    await _unload(hass, config_entry)


async def test_guichet_set_far_ahead_is_not_used(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    config_entry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While petrol.lu is down, a guichet.lu set dated days ahead is a mistake.

    It counts as unreadable, so the saved prices are used and nothing with
    that date is saved.
    """
    today = dt_util.now().date()
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data

    _source_down(
        mock_petrol_lu,
        price_entries,
        coordinator,
        guichet_status=200,
        guichet_set=(today + timedelta(days=10), NEXT, GUICHET_TODAY),
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["fallback_source"] is None
    assert attrs["data_from_cache"] is True
    assert hass.states.get(PRICE).state == "1.865"
    assert coordinator.data.prices[FuelType.DIESEL].upcoming is None
    assert "more than a day ahead" in caplog.text
    await _unload(hass, config_entry)
