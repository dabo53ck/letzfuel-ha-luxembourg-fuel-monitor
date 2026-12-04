"""Tests for the last known prices that carry the integration through an outage."""

from __future__ import annotations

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
    ISSUE_PARSE_ERROR,
    ISSUE_SOURCE_UNAVAILABLE,
    RECENT_HISTORY_DAYS,
    SOURCE_UNAVAILABLE_ISSUE_HOURS,
)
from custom_components.letzfuel_ha.models import FuelType
from custom_components.letzfuel_ha.providers.base import ProviderParseError
from custom_components.letzfuel_ha.statistics_import import (
    async_import_history_statistics,
)

from .ha_testing import MockConfigEntry

PRICE = "sensor.letzfuel_ha_diesel_price"
LAST_UPDATE = "sensor.letzfuel_ha_last_price_update"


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


def _source_down(mock_petrol_lu, price_entries, coordinator, status: int = 500) -> None:
    """Make petrol.lu answer ``status`` and skip the provider's short memory cache."""
    mock_petrol_lu(price_entries, petrol_status=status)
    coordinator.provider._cache = None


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
    mock_petrol_lu(price_entries, petrol_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PRICE).state == "1.865"
    attrs = hass.states.get(LAST_UPDATE).attributes
    assert attrs["last_fetch_success"] is False
    assert attrs["data_from_cache"] is True
    assert attrs["fetched_at"] == fetched_at
    await _unload(hass, config_entry)


async def test_setup_without_saved_prices_still_retries(
    hass: HomeAssistant, mock_petrol_lu, price_entries, config_entry
) -> None:
    """A fresh install has nothing to fall back on: setup is retried."""
    mock_petrol_lu(price_entries, petrol_status=500)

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
    mock_petrol_lu(price_entries, petrol_status=500)

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(PRICE).state == "1.865"
    assert hass.states.get("sensor.letzfuel_ha_diesel_price_tomorrow").state == "1.844"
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
    mock_petrol_lu(price_entries, petrol_status=500)

    await _setup(hass, config_entry)

    assert config_entry.runtime_data.source_failing_since == since
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_SOURCE_UNAVAILABLE)
    assert issue is not None
    assert issue.translation_placeholders == {
        "since": dt_util.as_local(since).strftime("%Y-%m-%d %H:%M")
    }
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

    with patch.object(
        coordinator.provider,
        "async_get_history",
        side_effect=ProviderParseError("boom"),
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
