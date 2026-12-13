"""Tests for the built-in notifications and the recipient flow."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.letzfuel_ha.const import (
    CONF_PRIMARY_FUEL,
    CONF_PROVIDER,
    CONF_TANK_SIZE,
    CONF_TRACKED_FUELS,
    DEFAULT_PROVIDER,
    DOMAIN,
    ISSUE_DUPLICATE_NOTIFICATIONS,
    OPT_HISTORY_IMPORT_ENABLED,
    RECOMMENDATION_STATES,
    SUBENTRY_NOTIFICATION,
)
from custom_components.letzfuel_ha.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.letzfuel_ha.models import FuelType
from custom_components.letzfuel_ha.notification_texts import TEXTS
from custom_components.letzfuel_ha.notifications import (
    announced_lines,
    corrected_lines,
    default_language,
    effective_lines,
    payload,
)
from custom_components.letzfuel_ha.repairs import async_create_fix_flow

from .ha_testing import (
    MockConfigEntry,
    async_mock_service,
)
from .helpers import sheet_json

PERSON = "person.alex"


def _phone(hass: HomeAssistant, name: str = "phone") -> tuple[str, list[ServiceCall]]:
    """A Companion app device with its notify entity and a recording service."""
    entry = MockConfigEntry(domain="mobile_app", title=name, data={"device_name": name})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("mobile_app", name)}, name=name
    )
    er.async_get(hass).async_get_or_create(
        "notify",
        "mobile_app",
        f"{name}-notify",
        config_entry=entry,
        device_id=device.id,
        suggested_object_id=name,
    )
    return device.id, async_mock_service(hass, "notify", f"mobile_app_{name}")


def _section(enabled: bool, **extra: Any) -> dict[str, Any]:
    return {
        "enabled": enabled,
        "fuels": ["primary"],
        "direction": "both",
        "min_delta": 0,
        "priority": "normal",
        **extra,
    }


def _target(device_id: str, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "devices": [device_id],
        "language": "en",
        "announced": _section(True),
        "effective": _section(False),
        "recommendation": {
            "enabled": False,
            "states": ["refuel_today"],
            "no_change": False,
            "priority": "normal",
        },
        "countdown": {"enabled": False},
        "threshold": {
            "enabled": False,
            "fuels": ["primary"],
            "below": 0,
            "priority": "normal",
        },
        "presence": {"mode": "home", "critical_overrides": True},
    }
    data.update(overrides)
    return data


def _entry(*targets: dict[str, Any]) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="LëtzFuel HA",
        version=1,
        minor_version=4,
        data={
            CONF_PROVIDER: DEFAULT_PROVIDER,
            CONF_TRACKED_FUELS: [f.value for f in FuelType],
            CONF_PRIMARY_FUEL: FuelType.DIESEL.value,
        },
        options={OPT_HISTORY_IMPORT_ENABLED: False},
        subentries_data=[
            ConfigSubentryData(
                data=t,
                subentry_type=SUBENTRY_NOTIFICATION,
                title=f"Target {i}",
                unique_id=None,
            )
            for i, t in enumerate(targets)
        ],
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _sheet(diesel: str) -> dict:
    """Today's prices (matching petrol.lu) plus tomorrow's Diesel."""
    today = dt_util.now().date()
    today_row = {
        FuelType.DIESEL: "1.865",
        FuelType.SP95: "1.792",
        FuelType.SP98: "1.983",
    }
    return sheet_json(
        [
            (today, today_row),
            (today + timedelta(days=1), {**today_row, FuelType.DIESEL: diesel}),
        ]
    )


def _falling(today: str = "1.865") -> list:
    """Diesel fell three times in a row, the last time today."""
    day = dt_util.now().date()
    others = {
        FuelType.SP95: (D("1.792"), D("1.531")),
        FuelType.SP98: (D("1.983"), D("1.695")),
    }
    return [
        (day - timedelta(days=d), {FuelType.DIESEL: (D(p), D(p)), **others})
        for d, p in ((20, "1.950"), (8, "1.900"), (3, "1.880"), (0, today))
    ]


def _tomorrow() -> str:
    return (dt_util.now().date() + timedelta(days=1)).strftime("%d/%m/%Y")


# -- texts and payload --------------------------------------------------------


def test_announced_lines_follow_the_filters() -> None:
    changes = [
        {
            "fuel": "diesel",
            "upcoming_price": 1.905,
            "delta": 0.04,
            "effective_date": "2026-10-02",
        },
        {
            "fuel": "sp95",
            "upcoming_price": 1.78,
            "delta": -0.012,
            "effective_date": "2026-10-02",
        },
    ]
    both = _section(True, fuels=["diesel", "sp95"])
    assert announced_lines(changes, both, FuelType.DIESEL, "en") == [
        "DIESEL: +4.0 ct/L → 1.905 €/L (02/10/2026)",
        "SP95: -1.2 ct/L → 1.780 €/L (02/10/2026)",
    ]
    up_only = _section(True, fuels=["diesel", "sp95"], direction="up")
    assert len(announced_lines(changes, up_only, FuelType.DIESEL, "en")) == 1
    big_only = _section(True, fuels=["diesel", "sp95"], min_delta=0.05)
    assert announced_lines(changes, big_only, FuelType.DIESEL, "de") == []
    assert announced_lines(changes, _section(True), FuelType.SP95, "de") == [
        "SP95: -1,2 ct/L → 1,780 €/L (02/10/2026)"
    ]


def test_effective_and_corrected_lines() -> None:
    changed = [
        {
            "fuel": "sp95",
            "old_price": 1.793,
            "new_price": 1.837,
            "effective_date": "2026-10-02",
        }
    ]
    assert effective_lines(
        changed, _section(True, fuels=["sp95"]), FuelType.DIESEL, "en"
    ) == ["SP95: 1.837 €/L (+4.4 ct/L)"]
    corrected = [
        {
            "fuel": "diesel",
            "effective_date": "2026-09-26",
            "announced_price": 2.055,
            "corrected_price": 2.095,
            "current_price": 2.095,
        }
    ]
    assert corrected_lines(corrected, _section(True), FuelType.DIESEL, "en") == [
        "DIESEL: 2.095 €/L (no change) instead of 2.055 €/L (26/09/2026)"
    ]


def test_payload_priorities() -> None:
    normal = payload("tag", "normal", {"entity_id": "sensor.x"})
    assert normal["group"] == "letzfuel_ha"
    assert normal["push"] == {"thread-id": "letzfuel_ha"}
    assert normal["entity_id"] == "sensor.x"
    critical = payload("tag", "critical", {})
    assert critical["channel"] == "alarm_stream"
    assert critical["push"]["interruption-level"] == "critical"
    assert (
        payload("tag", "elevated", {})["push"]["interruption-level"] == "time-sensitive"
    )


def test_every_recommendation_has_a_text() -> None:
    for language in TEXTS.values():
        assert set(language["rec_states"]) == set(RECOMMENDATION_STATES)


@pytest.mark.parametrize(
    ("ha", "expected"), [("de", "de"), ("fr-CH", "fr"), ("es", "en")]
)
def test_default_language(hass: HomeAssistant, ha: str, expected: str) -> None:
    hass.config.language = ha
    assert default_language(hass) == expected


# -- sending ----------------------------------------------------------------------


async def test_no_target_sends_nothing(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    _, calls = _phone(hass)
    entry = await _setup(hass, _entry())
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert calls == []
    await _unload(hass, entry)


async def test_announcement_is_sent(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id)))
    assert calls == []

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data["title"] == "Price change tomorrow"
    assert calls[0].data["message"] == f"DIESEL: +4.0 ct/L → 1.905 €/L ({_tomorrow()})"
    assert calls[0].data["data"]["tag"] == "letzfuel_announced"
    # tapping an announced price opens tomorrow's price
    assert (
        calls[0].data["data"]["entity_id"] == "sensor.letzfuel_ha_diesel_price_tomorrow"
    )
    await _unload(hass, entry)


async def test_recommendation_and_countdown(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    target = _target(
        device_id,
        announced=_section(False),
        recommendation={
            "enabled": True,
            "states": ["refuel_today"],
            "no_change": False,
            "priority": "elevated",
        },
        countdown={"enabled": True},
    )
    entry = await _setup(hass, _entry(target))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert [c.data["data"]["tag"] for c in calls] == [
        "letzfuel_recommendation",
        "letzfuel_countdown",
    ]
    assert calls[0].data["message"] == "Refuel today"
    assert calls[0].data["data"]["push"]["interruption-level"] == "time-sensitive"
    assert calls[1].data["data"]["live_update"] is True
    assert calls[1].data["data"]["when"] > 0
    # iOS Live Activities only follow `url` when tapped
    assert calls[1].data["data"]["url"] == (
        "/?more-info-entity-id=sensor.letzfuel_ha_refuel_recommendation"
    )

    # once the new price applies (just after midnight) the stale recommendation
    # is removed and the countdown ends
    calls.clear()
    notifier = entry.runtime_data.notifier
    (subentry,) = entry.subentries.values()
    await notifier._recommendation(subentry, "refuel_today", "awaiting_price")
    await hass.async_block_till_done()
    assert [(c.data["message"], c.data["data"]["tag"]) for c in calls] == [
        ("clear_notification", "letzfuel_recommendation"),
        ("clear_notification", "letzfuel_countdown"),
    ]
    await _unload(hass, entry)


async def test_new_price_removes_the_announcement(
    hass: HomeAssistant, mock_petrol_lu
) -> None:
    device_id, calls = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id)))  # effective is off
    change = {
        "fuel": "diesel",
        "old_price": 1.865,
        "new_price": 1.905,
        "effective_date": "2026-10-09",
    }
    await entry.runtime_data.notifier.async_handle_events([], [change], [])
    await hass.async_block_till_done()
    assert [(c.data["message"], c.data["data"]["tag"]) for c in calls] == [
        ("clear_notification", "letzfuel_announced")
    ]
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("tomorrow", "expected"),
    [
        ("1.905", "Refuel today\nA full tank saves about 2.00 €"),
        ("1.825", "Wait\nA full tank tomorrow saves about 2.00 €"),
    ],
)
async def test_recommendation_mentions_the_saving(
    hass: HomeAssistant, mock_petrol_lu, price_entries, tomorrow: str, expected: str
) -> None:
    device_id, calls = _phone(hass)
    target = _target(
        device_id,
        announced=_section(False),
        recommendation={
            "enabled": True,
            "states": ["refuel_today", "wait"],
            "no_change": False,
            "priority": "normal",
        },
    )
    entry = _entry(target)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_TANK_SIZE: 50}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    mock_petrol_lu(price_entries, sheet_payload=_sheet(tomorrow))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    # Diesel 1.865 today, 4 ct/L up or down tomorrow, on 50 L
    assert [c.data["message"] for c in calls] == [expected]
    await _unload(hass, entry)


async def test_restart_does_not_repeat_the_recommendation(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    target = _target(
        device_id,
        announced=_section(False),
        recommendation={
            "enabled": True,
            "states": ["refuel_today"],
            "no_change": False,
            "priority": "normal",
        },
    )
    entry = await _setup(hass, _entry(target))
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(calls) == 1

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(calls) == 1
    await _unload(hass, entry)


async def test_threshold_fires_once_when_crossed(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    target = _target(
        device_id,
        announced=_section(False),
        threshold={
            "enabled": True,
            "fuels": ["primary"],
            "below": 1.85,
            "priority": "normal",
        },
    )
    entry = await _setup(hass, _entry(target))  # Diesel 1.865: above, no alert
    assert calls == []

    day, prices = price_entries[-1]
    cheaper = [
        *price_entries[:-1],
        (day, {**prices, FuelType.DIESEL: (D("1.840"), D("1.573"))}),
    ]
    sheet_today = {
        FuelType.DIESEL: "1.840",
        FuelType.SP95: "1.792",
        FuelType.SP98: "1.983",
    }
    mock_petrol_lu(
        cheaper, sheet_payload=sheet_json([(dt_util.now().date(), sheet_today)])
    )
    coordinator = entry.runtime_data
    coordinator.provider._cache = None  # skip the 5-min page cache
    await coordinator.async_refresh()
    await coordinator.async_refresh()  # still below: no second notification
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data["title"] == "Price below your target"
    assert calls[0].data["message"] == "Diesel is at 1.840 €/L (target: below 1.850)"
    await _unload(hass, entry)


async def test_presence_gate(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "not_home")
    target = _target(
        device_id,
        presence={"entity": PERSON, "mode": "home", "critical_overrides": True},
    )
    entry = await _setup(hass, _entry(target))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert calls == []
    await _unload(hass, entry)


def _person_with_phone(hass: HomeAssistant, state: str) -> list[ServiceCall]:
    """PERSON tracked by the Companion app of a phone; returns its notify calls."""
    device_id, calls = _phone(hass)
    tracker = er.async_get(hass).async_get_or_create(
        "device_tracker", "mobile_app", "phone-tracker", device_id=device_id
    )
    hass.states.async_set(PERSON, state, {"device_trackers": [tracker.entity_id]})
    return calls


async def test_person_brings_its_devices(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    calls = _person_with_phone(hass, "home")
    target = _target("", devices=[], person=PERSON)
    entry = await _setup(hass, _entry(target))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(calls) == 1
    await _unload(hass, entry)


async def test_renamed_device_is_still_notified(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    """The service follows the registered device name, not the entity ID."""
    device_id, calls = _phone(hass)
    er.async_get(hass).async_update_entity(
        "notify.phone", new_entity_id="notify.renamed_phone"
    )
    entry = await _setup(hass, _entry(_target(device_id)))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(calls) == 1
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("app_data", "warning"),
    [
        ({"device_name": "Gone"}, "notify.mobile_app_gone does not exist"),
        ({}, "No device name found for notify.phone"),
    ],
)
async def test_no_service_for_the_device_warns(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
    app_data: dict[str, str],
    warning: str,
) -> None:
    device_id, calls = _phone(hass)
    app = hass.config_entries.async_entries("mobile_app")[0]
    hass.config_entries.async_update_entry(app, data=app_data)
    entry = await _setup(hass, _entry(_target(device_id)))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert not calls
    assert warning in caplog.text
    await _unload(hass, entry)


async def test_diagnostics_hide_the_recipient(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    mock_petrol_lu(price_entries)
    target = _target(
        "device-1",
        person=PERSON,
        tap_dashboard_path="/lovelace/fuel",
        presence={"enabled": True, "entity": "group.family", "mode": "home"},
    )
    entry = await _setup(hass, _entry(target))

    diag = await async_get_config_entry_diagnostics(hass, entry)

    (recipient,) = diag["notification_targets"]
    # the ID the debug log names the recipient by stays
    (subentry,) = entry.subentries.values()
    assert recipient["id"] == subentry.subentry_id
    assert recipient["title"] == "**REDACTED**"
    data = recipient["data"]
    for key in ("person", "devices", "tap_dashboard_path"):
        assert data[key] == "**REDACTED**"
    assert data["presence"]["entity"] == "**REDACTED**"
    assert "Target 0" not in str(diag)
    await _unload(hass, entry)


async def test_presence_gate_uses_the_person(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    calls = _person_with_phone(hass, "not_home")
    target = _target(
        "",
        devices=[],
        person=PERSON,
        presence={"enabled": True, "mode": "home", "critical_overrides": True},
    )
    entry = await _setup(hass, _entry(target))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert calls == []
    await _unload(hass, entry)


async def test_presence_gate_off_ignores_the_person(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    calls = _person_with_phone(hass, "not_home")
    target = _target(
        "",
        devices=[],
        person=PERSON,
        presence={"enabled": False, "mode": "home", "critical_overrides": True},
    )
    entry = await _setup(hass, _entry(target))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert len(calls) == 1
    await _unload(hass, entry)


def _countdown_target(
    device_id: str,
    mode: str = "home",
    priority: str = "normal",
    recommendation: bool = True,
) -> dict[str, Any]:
    """Refuel today and the live countdown, only when PERSON is at ``mode``."""
    return _target(
        device_id,
        announced=_section(False),
        recommendation={
            "enabled": recommendation,
            "states": ["refuel_today"],
            "no_change": False,
            "priority": priority,
        },
        countdown={"enabled": True},
        presence={
            "enabled": True,
            "entity": PERSON,
            "mode": mode,
            "critical_overrides": True,
        },
    )


@pytest.mark.parametrize(
    "recommendation", [True, False], ids=["with_recommendation", "countdown_only"]
)
@pytest.mark.parametrize(
    ("mode", "elsewhere"), [("home", "not_home"), ("away", "home")]
)
async def test_presence_gate_holds_back_the_countdown(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    mode: str,
    elsewhere: str,
    recommendation: bool,
) -> None:
    """Like "Refuel today", the countdown waits for the person (#35)."""
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, elsewhere)
    entry = await _setup(
        hass, _entry(_countdown_target(device_id, mode, recommendation=recommendation))
    )

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert [c.data["data"]["tag"] for c in calls] == []

    # Nothing listens to presence: a countdown held back doesn't come later.
    hass.states.async_set(PERSON, "home" if mode == "home" else "not_home")
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert [c.data["data"]["tag"] for c in calls] == []
    await _unload(hass, entry)


@pytest.mark.parametrize(("mode", "there"), [("home", "home"), ("away", "not_home")])
async def test_presence_gate_sends_the_countdown(
    hass: HomeAssistant, mock_petrol_lu, price_entries, mode: str, there: str
) -> None:
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, there)
    entry = await _setup(hass, _entry(_countdown_target(device_id, mode)))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert [c.data["data"]["tag"] for c in calls] == [
        "letzfuel_recommendation",
        "letzfuel_countdown",
    ]
    await _unload(hass, entry)


@pytest.mark.parametrize(
    "presence",
    [
        {"entity": PERSON, "mode": "home", "critical_overrides": True},
        {"enabled": True, "mode": "home", "critical_overrides": True},
    ],
    ids=["entity_without_enabled", "person"],
)
async def test_presence_gate_holds_back_the_countdown_of_a_person(
    hass: HomeAssistant, mock_petrol_lu, price_entries, presence: dict[str, Any]
) -> None:
    """Also for recipients from before the switch and with no presence entity."""
    calls = _person_with_phone(hass, "not_home")
    target = _target(
        "",
        devices=[],
        person=PERSON,
        announced=_section(False),
        countdown={"enabled": True},
        presence=presence,
    )
    entry = await _setup(hass, _entry(target))

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert [c.data["data"]["tag"] for c in calls] == []
    await _unload(hass, entry)


async def test_critical_override_does_not_bring_the_countdown(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    """The countdown has no priority of its own, so it is never critical."""
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "not_home")
    entry = await _setup(
        hass, _entry(_countdown_target(device_id, priority="critical"))
    )

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert [c.data["data"]["tag"] for c in calls] == ["letzfuel_recommendation"]
    await _unload(hass, entry)


async def test_countdown_ends_while_away(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    """A countdown sent while home is removed even after the person left."""
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "home")
    entry = await _setup(hass, _entry(_countdown_target(device_id)))
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert [c.data["data"]["tag"] for c in calls] == [
        "letzfuel_recommendation",
        "letzfuel_countdown",
    ]

    calls.clear()
    hass.states.async_set(PERSON, "not_home")
    (subentry,) = entry.subentries.values()
    await entry.runtime_data.notifier._recommendation(
        subentry, "refuel_today", "awaiting_price"
    )
    await hass.async_block_till_done()
    assert [(c.data["message"], c.data["data"]["tag"]) for c in calls] == [
        ("clear_notification", "letzfuel_recommendation"),
        ("clear_notification", "letzfuel_countdown"),
    ]
    await _unload(hass, entry)


async def test_countdown_switched_off_while_running_is_ended(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    """Switching the countdown off must not leave a running one on the phone."""
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "home")
    entry = await _setup(hass, _entry(_countdown_target(device_id)))
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert [c.data["data"]["tag"] for c in calls] == [
        "letzfuel_recommendation",
        "letzfuel_countdown",
    ]

    # A recipient change applies without a reload.
    (subentry,) = entry.subentries.values()
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, "countdown": {"enabled": False}}
    )
    await hass.async_block_till_done()
    calls.clear()
    (subentry,) = entry.subentries.values()
    await entry.runtime_data.notifier._recommendation(
        subentry, "refuel_today", "awaiting_price"
    )
    await hass.async_block_till_done()
    assert [(c.data["message"], c.data["data"]["tag"]) for c in calls] == [
        ("clear_notification", "letzfuel_recommendation"),
        ("clear_notification", "letzfuel_countdown"),
    ]
    await _unload(hass, entry)


# -- the send_notification action ----------------------------------------------------


async def _send(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    response = await hass.services.async_call(
        DOMAIN, "send_notification", data, blocking=True, return_response=True
    )
    await hass.async_block_till_done()
    assert response is not None
    return response


async def test_send_notification_action(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "not_home")
    target = _target(
        device_id,
        announced=_section(False, fuels=["diesel", "sp95", "sp98"]),
        presence={"entity": PERSON, "mode": "home", "critical_overrides": True},
    )
    entry = await _setup(hass, _entry(target))
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert calls == []  # switched off and away

    # preview: nothing is sent, the notification comes back
    response = await _send(hass, type="announced", target="target 0", preview=True)
    (result,) = response["results"]
    assert result["target"] == "Target 0"
    assert result["services"] == ["notify.mobile_app_phone"]
    assert result["sent"] is False
    assert result["reason"] == "preview"
    assert result["notification"]["message"] == (
        f"DIESEL: +4.0 ct/L → 1.905 €/L ({_tomorrow()})"
    )
    assert calls == []

    # sent for real, although the type is off and nobody is home
    response = await _send(hass, type="recommendation")
    assert response["results"][0]["sent"] is True
    assert response["results"][0]["reason"] is None
    assert [c.data["message"] for c in calls] == ["Refuel today"]

    calls.clear()
    await _send(hass, type="countdown_end")
    assert [c.data["message"] for c in calls] == ["clear_notification"]

    # no price target set: nothing to send
    calls.clear()
    response = await _send(hass, type="threshold")
    assert response["results"][0] == {
        "target": "Target 0",
        "services": ["notify.mobile_app_phone"],
        "notification": None,
        "sent": False,
        "reason": "no_threshold",
    }
    assert calls == []

    with pytest.raises(ServiceValidationError):
        await _send(hass, type="announced", target="Nobody")
    await _unload(hass, entry)


async def test_send_notification_without_targets(
    hass: HomeAssistant, mock_petrol_lu
) -> None:
    entry = await _setup(hass, _entry())
    with pytest.raises(ServiceValidationError):
        await _send(hass, type="announced")
    await _unload(hass, entry)


async def test_send_notification_countdown_ignores_presence(
    hass: HomeAssistant, mock_petrol_lu
) -> None:
    """The action still sends the countdown to someone who is away."""
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "not_home")
    entry = await _setup(hass, _entry(_countdown_target(device_id)))

    response = await _send(hass, type="countdown")

    assert response["results"][0]["sent"] is True
    assert [c.data["data"]["tag"] for c in calls] == ["letzfuel_countdown"]
    await _unload(hass, entry)


# -- the recipient flow ----------------------------------------------------


def _form(device_id: str | None, name: str = "Phone") -> dict[str, Any]:
    data = _target(device_id or "")
    if device_id is None:
        data["devices"] = []
    data.pop("presence")
    return {
        "name": name,
        **data,
        "presence": {"mode": "home", "critical_overrides": True},
    }


async def test_add_and_edit_a_target(hass: HomeAssistant, mock_petrol_lu) -> None:
    device_id, _ = _phone(hass)
    entry = await _setup(hass, _entry())
    coordinator = entry.runtime_data

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_NOTIFICATION), context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _form(None)
    )
    assert result["errors"] == {"devices": "no_devices"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _form(device_id)
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = entry.subentries.values()
    assert subentry.title == "Phone"
    assert subentry.data["devices"] == [device_id]
    assert subentry.data["recommendation"]["reminder"] is False
    assert subentry.data["recommendation"]["reminder_time"] == "07:30:00"
    # adding a target doesn't reload the integration
    assert entry.runtime_data is coordinator

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_NOTIFICATION),
        context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**_form(device_id, "Alex"), "language": "de"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries[subentry.subentry_id]
    assert subentry.title == "Alex"
    assert subentry.data["language"] == "de"
    await _unload(hass, entry)


async def test_add_a_target_with_only_a_person(
    hass: HomeAssistant, mock_petrol_lu
) -> None:
    entry = await _setup(hass, _entry())
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_NOTIFICATION), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**_form(None, "Alex"), "person": PERSON}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = entry.subentries.values()
    assert subentry.data["person"] == PERSON
    assert subentry.data["devices"] == []
    # the presence gate stays off unless switched on
    assert subentry.data["presence"]["enabled"] is False
    await _unload(hass, entry)


# -- duplicate notifications repair ---------------------------------------------------

_BLUEPRINT = """
blueprint:
  name: Test notifications
  domain: automation
  source_url: https://github.com/dabo53ck/letzfuel-ha-notifications-blueprint/blob/main/blueprints/automation/dabo53ck/letzfuel_ha_notifications.yaml
  input: {}
triggers:
  - trigger: event
    event_type: letzfuel_ha_price_change_announced
actions: []
"""


async def _blueprint_automation(hass: HomeAssistant, tmp_path: Path) -> str:
    folder = tmp_path / "blueprints/automation/test"
    folder.mkdir(parents=True)
    (folder / "notifications.yaml").write_text(_BLUEPRINT, encoding="utf-8")
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "alias": "Fuel notifications",
                "use_blueprint": {"path": "test/notifications.yaml", "input": {}},
            }
        },
    )
    await hass.async_block_till_done()
    return "automation.fuel_notifications"


async def test_duplicate_notifications_repair(
    hass: HomeAssistant, mock_petrol_lu, tmp_path: Path
) -> None:
    automation = await _blueprint_automation(hass, tmp_path)
    device_id, _ = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id)))
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_DUPLICATE_NOTIFICATIONS)
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders == {
        "automations": "Fuel notifications",
        "blueprint_url": "https://github.com/dabo53ck/letzfuel-ha-blueprint",
    }

    flow = await async_create_fix_flow(hass, ISSUE_DUPLICATE_NOTIFICATIONS, issue.data)
    flow.hass = hass
    result = await flow.async_step_init()
    assert result["step_id"] == "confirm"
    result = await flow.async_step_confirm({})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY

    assert hass.states.get(automation).state == "off"
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_DUPLICATE_NOTIFICATIONS)
        is None
    )
    await _unload(hass, entry)


async def test_no_repair_without_a_target(
    hass: HomeAssistant, mock_petrol_lu, tmp_path: Path
) -> None:
    await _blueprint_automation(hass, tmp_path)
    entry = await _setup(hass, _entry())
    await hass.async_block_till_done()

    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_DUPLICATE_NOTIFICATIONS)
        is None
    )
    await _unload(hass, entry)


async def test_reload_after_start_logs_no_error(
    hass: HomeAssistant, mock_petrol_lu, caplog: pytest.LogCaptureFixture
) -> None:
    """The started listener is cancelled cleanly even after it has fired."""
    hass.set_state(CoreState.starting)
    entry = await _setup(hass, _entry())
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    await _unload(hass, entry)


# -- price dropped and the morning reminder ------------------------------------


def _reminder_target(device_id: str, **rec: Any) -> dict[str, Any]:
    return _target(
        device_id,
        announced=_section(False),
        recommendation={
            "enabled": True,
            "states": ["wait"],
            "no_change": False,
            "priority": "normal",
            "reminder": True,
            "reminder_time": "07:30:00",
            **rec,
        },
    )


async def _setup_with_tank(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_TANK_SIZE: 50}
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def reminder_clock(freezer) -> None:
    """10:00:30, half a minute before the next once-a-minute reminder check.

    With the real clock, that check can fire in the middle of a test (when a
    minute starts) and send the reminder of a time that already passed.
    """
    freezer.move_to(dt_util.start_of_local_day().replace(hour=10, second=30))


@pytest.mark.usefixtures("reminder_clock")
async def test_wait_announces_the_reminder_and_the_run(
    hass: HomeAssistant, mock_petrol_lu
) -> None:
    device_id, calls = _phone(hass)
    mock_petrol_lu(_falling())
    entry = _entry(_reminder_target(device_id))
    await _setup_with_tank(hass, entry)
    mock_petrol_lu(_falling(), sheet_payload=_sheet("1.825"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert [c.data["message"] for c in calls] == [
        "Wait\nA full tank tomorrow saves about 2.00 €"
        "\nPrice drops in a row: 4\nReminder tomorrow at 07:30"
    ]
    await _unload(hass, entry)


@pytest.mark.usefixtures("reminder_clock")
async def test_morning_reminder_after_a_drop(
    hass: HomeAssistant, mock_petrol_lu
) -> None:
    device_id, calls = _phone(hass)
    mock_petrol_lu(_falling())
    entry = _entry(_reminder_target(device_id))
    await _setup_with_tank(hass, entry)
    state = hass.states.get("sensor.letzfuel_ha_refuel_recommendation")
    assert state.state == "price_dropped"
    assert state.attributes["today_price"] == 1.865
    assert state.attributes["previous_price"] == 1.88
    assert state.attributes["price_drop"] == 0.015
    assert state.attributes["drops_in_a_row"] == 3
    assert state.attributes["tomorrow_price"] is None
    calls.clear()
    notifier = entry.runtime_data.notifier
    morning = dt_util.now().replace(hour=7, minute=0, second=0, microsecond=0)

    await notifier.async_check_reminders(morning)
    assert calls == []  # not yet

    await notifier.async_check_reminders(morning.replace(minute=31))
    await notifier.async_check_reminders(morning.replace(hour=9))
    assert len(calls) == 1  # once a day
    assert calls[0].data["data"]["tag"] == "letzfuel_recommendation"
    # 1.880 -> 1.865 on 50 L
    assert calls[0].data["message"] == (
        "Price dropped today\nDIESEL: 1.865 €/L (-1.5 ct/L)"
        "\nA full tank saves about 0.75 € compared with the old price"
        "\nPrice drops in a row: 3"
    )

    # still once after a restart
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.notifier.async_check_reminders(morning.replace(hour=10))
    assert len(calls) == 1
    await _unload(hass, entry)


@pytest.mark.usefixtures("reminder_clock")
@pytest.mark.parametrize(
    "rec",
    [{"reminder": False}, {"enabled": False}],
)
async def test_no_reminder_when_off(
    hass: HomeAssistant, mock_petrol_lu, rec: dict[str, Any]
) -> None:
    device_id, calls = _phone(hass)
    mock_petrol_lu(_falling())
    entry = _entry(_reminder_target(device_id, **rec))
    await _setup_with_tank(hass, entry)
    calls.clear()
    morning = dt_util.now().replace(hour=8, minute=0, second=0, microsecond=0)
    await entry.runtime_data.notifier.async_check_reminders(morning)
    assert calls == []
    await _unload(hass, entry)


@pytest.mark.usefixtures("reminder_clock")
async def test_no_reminder_without_a_drop(
    hass: HomeAssistant, mock_petrol_lu, price_entries
) -> None:
    device_id, calls = _phone(hass)
    entry = _entry(_reminder_target(device_id))
    await _setup_with_tank(hass, entry)
    calls.clear()
    morning = dt_util.now().replace(hour=8, minute=0, second=0, microsecond=0)
    await entry.runtime_data.notifier.async_check_reminders(morning)
    assert calls == []
    await _unload(hass, entry)


# -- the debug log of each decision (#37) ----------------------------------------

_LOGGER_NAME = "custom_components.letzfuel_ha.notifications"
_PHONE = "notify.mobile_app_phone"
_NO_MATCH = "no change matches its fuels, direction and minimum change"
_ANNOUNCED = {
    "fuel": "diesel",
    "current_price": 1.865,
    "upcoming_price": 1.905,
    "delta": 0.04,
    "direction": "up",
    "effective_date": "2026-10-09",
}
_CHANGED = {
    "fuel": "diesel",
    "old_price": 1.865,
    "new_price": 1.905,
    "effective_date": "2026-10-09",
}
_CORRECTED = {
    "fuel": "diesel",
    "effective_date": "2026-10-09",
    "announced_price": 1.905,
    "corrected_price": 1.915,
    "current_price": 1.865,
}


def _decisions(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The debug lines of the notifications module, in order."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == _LOGGER_NAME and record.levelno == logging.DEBUG
    ]


def _line(
    entry: MockConfigEntry, kind: str, outcome: str, why: str, title: str = "Target 0"
) -> str:
    """The debug line of a decision about the recipient called ``title``."""
    (subentry_id,) = (
        sub.subentry_id for sub in entry.subentries.values() if sub.title == title
    )
    return f"Notification {kind} for recipient {subentry_id}: {outcome} ({why})"


async def test_debug_log_sent_and_quiet_otherwise(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    target = _target(device_id, person=PERSON, tap_dashboard_path="/lovelace/fuel")
    entry = await _setup(hass, _entry(target))
    # the first update: the recommendation has nothing to compare with yet
    assert _decisions(caplog) == [
        _line(
            entry, "recommendation", "skipped", "first check, nothing to compare with"
        )
    ]

    caplog.clear()
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert _decisions(caplog) == [
        _line(entry, "announced", "sent", _PHONE),
        _line(entry, "recommendation", "skipped", "switched off"),
        _line(entry, "countdown", "skipped", "switched off"),
    ]
    # neither the recipient's name, person, device ID, tap target nor the text
    logged = "\n".join(_decisions(caplog))
    for private in ("Target 0", PERSON, device_id, "/lovelace/fuel", "DIESEL"):
        assert private not in logged

    # a fetch without news and a reload decide nothing, so they log nothing
    caplog.clear()
    await entry.runtime_data.async_refresh()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert _decisions(caplog) == []
    await _unload(hass, entry)


@pytest.mark.parametrize(
    ("mode", "state", "why"),
    [
        ("home", "not_home", "Only when home"),
        ("away", "home", "Only when away"),
        ("home", "unavailable", "Only when home, presence entity unavailable"),
        ("home", "unknown", "Only when home, presence entity unknown"),
        ("home", None, "Only when home, presence entity not found"),
    ],
)
async def test_debug_log_held_back_by_presence(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    state: str | None,
    why: str,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    if state is not None:
        hass.states.async_set(PERSON, state)
    target = {**_countdown_target(device_id, mode), "announced": _section(True)}
    entry = await _setup(hass, _entry(target))
    caplog.clear()

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert calls == []
    assert _decisions(caplog) == [
        _line(entry, kind, "held back", why)
        for kind in ("announced", "recommendation", "countdown")
    ]
    assert not [line for line in _decisions(caplog) if PERSON in line]
    await _unload(hass, entry)


async def test_debug_log_critical_override(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    hass.states.async_set(PERSON, "not_home")
    target = {
        **_countdown_target(device_id, priority="critical"),
        "announced": _section(True, priority="critical"),
    }
    entry = await _setup(hass, _entry(target))
    caplog.clear()

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    # critical notifications go out while away; the countdown has no priority
    assert len(calls) == 2
    assert _decisions(caplog) == [
        _line(entry, "announced", "sent", _PHONE),
        _line(entry, "recommendation", "sent", _PHONE),
        _line(entry, "countdown", "held back", "Only when home"),
    ]
    await _unload(hass, entry)


async def test_debug_log_skipped_and_why(
    hass: HomeAssistant, mock_petrol_lu, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    # announcements only from 5 ct/L on; "new price in effect" is off
    entry = await _setup(
        hass, _entry(_target(device_id, announced=_section(True, min_delta=0.05)))
    )
    caplog.clear()

    await entry.runtime_data.notifier.async_handle_events([_ANNOUNCED], [_CHANGED], [])
    await hass.async_block_till_done()

    assert [c.data["message"] for c in calls] == ["clear_notification"]
    assert _decisions(caplog) == [
        _line(entry, "announced", "clear sent", _PHONE),
        _line(entry, "announced", "skipped", _NO_MATCH),
        _line(entry, "effective", "skipped", "switched off"),
    ]
    await _unload(hass, entry)


async def test_debug_log_correction_of_a_type_that_is_off(
    hass: HomeAssistant, mock_petrol_lu, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id, announced=_section(False))))
    caplog.clear()

    await entry.runtime_data.notifier.async_handle_events([], [], [_CORRECTED])
    await hass.async_block_till_done()

    assert calls == []
    # corrections follow the announced price's settings
    assert _decisions(caplog) == [
        _line(entry, "correction", "skipped", "announced price is switched off")
    ]
    await _unload(hass, entry)


async def test_debug_log_correction_and_new_price(
    hass: HomeAssistant, mock_petrol_lu, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id, effective=_section(True))))
    caplog.clear()
    notifier = entry.runtime_data.notifier

    await notifier.async_handle_events([], [], [_CORRECTED])
    await notifier.async_handle_events([], [_CHANGED], [])
    await hass.async_block_till_done()

    assert [c.data["data"]["tag"] for c in calls] == [
        "letzfuel_announced",
        "letzfuel_announced",
        "letzfuel_effective",
    ]
    assert _decisions(caplog) == [
        _line(entry, "correction", "sent", _PHONE),
        _line(entry, "announced", "clear sent", _PHONE),
        _line(entry, "effective", "sent", _PHONE),
    ]
    await _unload(hass, entry)


async def test_debug_log_type_off_ignores_a_broken_event(
    hass: HomeAssistant, mock_petrol_lu, caplog: pytest.LogCaptureFixture
) -> None:
    """A broken event for a type that is off doesn't fail the update."""
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, _ = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id)))  # effective is off
    caplog.clear()

    broken = {**_CHANGED, "old_price": None}
    await entry.runtime_data.notifier.async_handle_events([], [broken], [])
    await hass.async_block_till_done()

    assert _decisions(caplog) == [
        _line(entry, "announced", "clear sent", _PHONE),
        _line(entry, "effective", "skipped", "switched off"),
    ]
    await _unload(hass, entry)


async def test_debug_log_recommendation_and_countdown(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    target = _target(
        device_id,
        announced=_section(False),
        recommendation={
            "enabled": True,
            "states": ["refuel_today"],
            "no_change": False,
            "priority": "normal",
        },
        countdown={"enabled": True},
    )
    entry = await _setup(hass, _entry(target))
    caplog.clear()

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert [c.data["data"]["tag"] for c in calls] == [
        "letzfuel_recommendation",
        "letzfuel_countdown",
    ]
    assert _decisions(caplog) == [
        _line(entry, "announced", "skipped", "switched off"),
        _line(entry, "recommendation", "sent", _PHONE),
        _line(entry, "countdown", "sent", _PHONE),
    ]

    # just after midnight: a state the recipient didn't pick, and the stale
    # recommendation and the countdown are removed
    caplog.clear()
    (subentry,) = entry.subentries.values()
    await entry.runtime_data.notifier._recommendation(
        subentry, "refuel_today", "awaiting_price"
    )
    await hass.async_block_till_done()
    assert _decisions(caplog) == [
        _line(entry, "recommendation", "skipped", "awaiting_price is not selected"),
        _line(entry, "recommendation", "clear sent", _PHONE),
        _line(entry, "countdown", "clear sent", _PHONE),
    ]
    await _unload(hass, entry)


async def test_debug_log_threshold(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    threshold = {
        "enabled": True,
        "fuels": ["primary"],
        "below": 1.85,
        "priority": "normal",
    }
    target = _target(device_id, announced=_section(False), threshold=threshold)
    entry = await _setup(hass, _entry(target))  # Diesel 1.865: above
    caplog.clear()

    day, prices = price_entries[-1]
    cheaper = [
        *price_entries[:-1],
        (day, {**prices, FuelType.DIESEL: (D("1.840"), D("1.573"))}),
    ]
    sheet_today = {
        FuelType.DIESEL: "1.840",
        FuelType.SP95: "1.792",
        FuelType.SP98: "1.983",
    }
    mock_petrol_lu(
        cheaper, sheet_payload=sheet_json([(dt_util.now().date(), sheet_today)])
    )
    coordinator = entry.runtime_data
    coordinator.provider._cache = None  # skip the 5-min page cache
    await coordinator.async_refresh()
    await coordinator.async_refresh()  # still below: nothing new to decide
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert [line for line in _decisions(caplog) if "threshold" in line] == [
        _line(entry, "threshold diesel", "sent", _PHONE)
    ]

    # a new target the price is already below: nothing until it crosses again
    caplog.clear()
    (subentry,) = entry.subentries.values()
    hass.config_entries.async_update_subentry(
        entry,
        subentry,
        data={**subentry.data, "threshold": {**threshold, "below": 1.9}},
    )
    await hass.async_block_till_done()
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert _decisions(caplog) == [
        _line(
            entry,
            "threshold diesel",
            "skipped",
            "already below the target at the first check",
        )
    ]
    await _unload(hass, entry)


async def test_debug_log_without_a_notify_service(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    hass.states.async_set(PERSON, "home")  # a person without a Companion app
    entry = await _setup(hass, _entry(_target("", devices=[], person=PERSON)))
    caplog.clear()

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert _decisions(caplog)[0] == _line(
        entry, "announced", "skipped", "no notify service"
    )
    await _unload(hass, entry)


async def test_debug_log_one_line_per_device(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    phone, _ = _phone(hass)
    broken, _ = _phone(hass, "broken")
    tablet, _ = _phone(hass, "tablet")

    async def fail(call: ServiceCall) -> None:
        raise HomeAssistantError("push failed")

    hass.services.async_register("notify", "mobile_app_broken", fail)
    entry = await _setup(hass, _entry(_target(phone, devices=[phone, broken, tablet])))
    caplog.clear()

    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    # a device whose call fails only leaves the warning
    assert "Could not send a notification via notify.mobile_app_broken" in caplog.text
    assert [line for line in _decisions(caplog) if "announced" in line] == [
        _line(entry, "announced", "sent", _PHONE),
        _line(entry, "announced", "sent", "notify.mobile_app_tablet"),
    ]
    await _unload(hass, entry)


@pytest.mark.usefixtures("reminder_clock")
async def test_debug_log_morning_reminder(
    hass: HomeAssistant, mock_petrol_lu, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    mock_petrol_lu(_falling())
    entry = _entry(_reminder_target(device_id))
    await _setup_with_tank(hass, entry)
    caplog.clear()
    notifier = entry.runtime_data.notifier
    morning = dt_util.now().replace(hour=7, minute=0, second=0, microsecond=0)

    await notifier.async_check_reminders(morning)  # not yet
    await notifier.async_check_reminders(morning.replace(minute=31))
    await notifier.async_check_reminders(morning.replace(hour=9))  # done today
    assert len(calls) == 1
    # the once-a-minute check only logs the reminder that is due
    assert _decisions(caplog) == [_line(entry, "reminder", "sent", _PHONE)]
    await _unload(hass, entry)


async def test_debug_log_send_notification_action(
    hass: HomeAssistant,
    mock_petrol_lu,
    price_entries,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER_NAME)
    device_id, calls = _phone(hass)
    entry = await _setup(hass, _entry(_target(device_id), _target("", devices=[])))
    mock_petrol_lu(price_entries, sheet_payload=_sheet("1.905"))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    calls.clear()
    caplog.clear()

    await _send(hass, type="announced", target="Target 0", preview=True)
    await _send(hass, type="threshold", target="Target 0")
    await _send(hass, type="recommendation")
    await _send(hass, type="countdown_end", target="Target 0")

    assert [c.data["message"] for c in calls] == ["Refuel today", "clear_notification"]
    # the action's lines are marked and use its reason codes
    assert _decisions(caplog) == [
        _line(entry, "announced (action)", "skipped", "preview"),
        _line(entry, "threshold (action)", "skipped", "no_threshold"),
        _line(entry, "recommendation (action)", "sent", _PHONE),
        _line(entry, "recommendation (action)", "skipped", "no_devices", "Target 1"),
        _line(entry, "countdown_end (action)", "clear sent", _PHONE),
    ]
    await _unload(hass, entry)
