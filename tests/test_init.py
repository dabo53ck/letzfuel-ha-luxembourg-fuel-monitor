"""Tests for setting up and removing a config entry."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.letzfuel_ha.const import DOMAIN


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
