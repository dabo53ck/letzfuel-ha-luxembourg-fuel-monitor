"""Tests for setting up and removing a config entry."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.letzfuel_ha.const import (
    DOMAIN,
    ISSUE_ANNOUNCEMENTS_UNAVAILABLE,
    ISSUE_DUPLICATE_NOTIFICATIONS,
    ISSUE_PARSE_ERROR,
    ISSUE_SOURCE_OUTDATED,
    ISSUE_SOURCE_UNAVAILABLE,
    ISSUE_STALE_DATA,
)

from .ha_testing import MockConfigEntry


async def test_remove_entry_deletes_its_stored_data(
    hass: HomeAssistant, hass_storage, init_integration: MockConfigEntry
) -> None:
    """Removing the entry leaves none of its files behind in .storage."""
    entry_id = init_integration.entry_id
    keys = [
        f"{DOMAIN}.{entry_id}",
        f"{DOMAIN}.{entry_id}.prices",
        f"{DOMAIN}.{entry_id}.notifications",
    ]
    for key in keys:
        hass_storage.setdefault(key, {"version": 1, "data": {}})
    other = f"{DOMAIN}.another_entry.prices"
    hass_storage[other] = {"version": 1, "data": {}}

    assert await hass.config_entries.async_remove(entry_id)
    await hass.async_block_till_done()

    assert not [key for key in keys if key in hass_storage]
    assert other in hass_storage


async def test_remove_entry_deletes_its_repair_issues(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Removing the entry also removes its repair issues right away.

    Covers every issue the coordinator and the duplicate check raise, one of
    them ignored; an issue of another integration with the same id stays.
    """
    issue_ids = [
        ISSUE_STALE_DATA,
        ISSUE_PARSE_ERROR,
        ISSUE_ANNOUNCEMENTS_UNAVAILABLE,
        ISSUE_SOURCE_UNAVAILABLE,
        ISSUE_SOURCE_OUTDATED,
        ISSUE_DUPLICATE_NOTIFICATIONS,
    ]
    for issue_id in issue_ids:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=issue_id,
        )
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_STALE_DATA, True)
    ir.async_create_issue(
        hass,
        "other_integration",
        ISSUE_STALE_DATA,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_STALE_DATA,
    )
    registry = ir.async_get(hass)

    assert await hass.config_entries.async_remove(init_integration.entry_id)
    await hass.async_block_till_done()

    assert not [key for key in registry.issues if key[0] == DOMAIN]
    assert registry.async_get_issue("other_integration", ISSUE_STALE_DATA)
